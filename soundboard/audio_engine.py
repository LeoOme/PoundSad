"""Low-latency sound playback.

Design
------
* Every sound is decoded once to raw PCM, 48 kHz / stereo / signed 16 bit little endian
  (``QAudioDecoder`` with ``setAudioFormat``; the FFmpeg backend really resamples and remixes
  to the requested format; if a decoded buffer ever arrives in another format, or the decoder
  fails on an existing file, ``ffmpeg -f s16le -ac 2 -ar 48000`` via ``QProcess`` is used).
  PCM is kept in an LRU cache (``QByteArray``, ~300 MB). All library sounds are pre-decoded in
  the background, at most ``MAX_PARALLEL_DECODES`` at a time.
* A *voice* is one ``QAudioSink`` per enabled output (monitor / mic-inject) in pull mode, each
  reading its own ``QBuffer`` over the shared (implicitly shared, not copied) cached bytes.
  PipeWire mixes the streams; there is no Python-side mixing.
* Sinks live in a few dedicated worker ``QThread``s (round robin per sink), not in the GUI
  thread: the backend feeds pull-mode sinks from a timer in the sink's thread, so with sinks on
  the GUI thread any GUI stall longer than the sink buffer produced audible gaps (measured); in a
  worker the feeding is pure C++ (``QBuffer``) and does not even need the GIL. Several workers
  because ``QAudioSink.start()`` is synchronous (~12-30 ms server round trip) and blocks its
  thread: starts of a voice's monitor and mic sinks, and of rapid clicks, run in parallel.
  The engine object (API, bookkeeping, decoding) lives in the GUI thread; ``is_playing`` and
  ``playing_ids`` are answered synchronously from that bookkeeping.
* Looping voices read from ``_LoopDevice`` (a tiny ``QIODevice`` that wraps its read position),
  so a loop never re-creates the sink and has no gap.
* End of a voice: the sink goes ``IdleState`` *and* its device is at end (an Idle with data left
  is an underrun and is ignored). The sink is stopped/deleted ``DRAIN_MS`` later, because
  stopping right at Idle truncates the last few ms still queued in the server. A watchdog
  cleans up voices that never report Idle.

Volume: the effective gain of a voice on an output is ``sound.volume * output_volume`` mapped
through the cubic curve (``QtAudio.convertVolume(v, CubicVolumeScale, LinearVolumeScale)``), the
same perceptual curve PulseAudio/PipeWire and the Plasma volume applet use for their sliders
(0.8 -> -5.8 dB, 0.5 -> -18 dB). Since the cubic map is multiplicative, this equals
cubic(sound.volume) * cubic(output_volume).

Audio backend: Qt 6.12 defaults to its native PipeWire backend, whose streams only carry the
deprecated ``node.target`` property. On this system EasyEffects ("process all outputs") then
moves such streams into ``easyeffects_sink`` regardless of the requested device, so the
mic-inject stream never reaches ``soundboard_inject`` and a chosen monitor device is ignored.
The PulseAudio backend (via pipewire-pulse) sets ``target.object`` and is respected, so this
module selects it with ``QT_AUDIO_BACKEND=pulseaudio`` (unless the user set the variable).
It must happen before QtMultimedia is first used: import this module before anything touches
QMediaDevices/QAudioSink (app.py does). The same applies to the FFmpeg hardware-probing
variables set below.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_AUDIO_BACKEND", "pulseaudio")
# The app never decodes video: skip the FFmpeg plugin's hardware-decoder probing (CUDA/VAAPI),
# which costs ~550 ms of GUI-thread time on the first QtMultimedia call on this machine.
os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", ",")
os.environ.setdefault("QT_FFMPEG_ENCODING_HW_DEVICE_TYPES", ",")

import time  # noqa: E402
import traceback  # noqa: E402
from collections import OrderedDict, deque  # noqa: E402

from .config import SUPPORTED_VIDEO_EXTS  # noqa: E402
from PySide6.QtCore import (QByteArray, QBuffer, QCoreApplication, QEvent, QIODevice,  # noqa: E402
                            QObject, QProcess, QThread, QTimer, QUrl, Signal, Slot)
from PySide6.QtMultimedia import (QAudioDecoder, QAudioDevice, QAudioFormat,  # noqa: E402
                                  QAudioSink, QMediaDevices, QtAudio)

# Same literal as pipewire_router.INJECT_SINK_NAME (kept local: no import dependency).
INJECT_SINK_NAME = "soundboard_inject"

SAMPLE_RATE = 48000
CHANNELS = 2
BYTES_PER_FRAME = CHANNELS * 2
BYTES_PER_SEC = SAMPLE_RATE * BYTES_PER_FRAME

# QAudioSink buffer. Measured on PipeWire/pipewire-pulse: the buffer size does NOT change the
# trigger->sound latency (~20-30 ms, a pull-mode stream starts playing as soon as it is
# connected), volume changes (applied server side, ~25 ms) or stop() (~10 ms), but small buffers
# underrun while other streams are being created: 30 clicks at 15/s gave 27 underruns with 50 ms,
# 2 with 100 ms and 0 with 150 ms.
SINK_BUFFER_MS = 150
DRAIN_MS = SINK_BUFFER_MS + 150
CACHE_LIMIT_BYTES = 300 * 1024 * 1024
PREFETCH_FILL_RATIO = 0.9      # background pre-decoding stops when the cache is this full
MAX_SOUND_BYTES = BYTES_PER_SEC * 60 * 15   # 15 minutes of PCM (~165 MB)
MAX_VOICES = 32
MAX_PARALLEL_DECODES = 2
PLAYBACK_THREADS = 3           # sinks are spread round-robin over this many worker threads
MAX_PENDING_PER_SOUND = 8
DECODE_TIMEOUT_MS = 120_000
WATCHDOG_INTERVAL_MS = 1000

KIND_MONITOR = "monitor"
KIND_MIC = "mic"


def pcm_format() -> QAudioFormat:
    fmt = QAudioFormat()
    fmt.setSampleRate(SAMPLE_RATE)
    fmt.setChannelCount(CHANNELS)
    fmt.setChannelConfig(QAudioFormat.ChannelConfig.ChannelConfigStereo)
    fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    return fmt


def perceptual_gain(value: float) -> float:
    v = min(1.0, max(0.0, float(value)))
    return QtAudio.convertVolume(v, QtAudio.VolumeScale.CubicVolumeScale,
                                 QtAudio.VolumeScale.LinearVolumeScale)


def _device_id(dev: QAudioDevice) -> str:
    try:
        return bytes(dev.id().data()).decode("utf-8", "replace")
    except Exception:
        return ""


# ============================================================================ decoding
class _DecodeJob(QObject):
    """Decodes one file to 48 kHz stereo s16le. Emits ``done`` exactly once."""

    done = Signal(object)   # self

    def __init__(self, sound_id: str, path: str, parent=None):
        super().__init__(parent)
        self.sound_id = sound_id
        self.path = path
        self.data: QByteArray | None = None
        self.error_message: str | None = None
        self.method = ""
        self._chunks = QByteArray()
        self._decoder: QAudioDecoder | None = None
        self._proc: QProcess | None = None
        self._finished = False
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._on_timeout)

    # -- public
    def start(self) -> None:
        self._timeout.start(DECODE_TIMEOUT_MS)
        if not os.path.isfile(self.path):
            self._finish(None, f"File audio non trovato: {self.path}")
            return
        self._start_qt()

    def cancel(self) -> None:
        self._finished = True
        self._timeout.stop()
        self._teardown()

    # -- QAudioDecoder path
    def _start_qt(self) -> None:
        self.method = "QAudioDecoder"
        self._chunks = QByteArray()
        dec = QAudioDecoder(self)
        self._decoder = dec
        dec.setAudioFormat(pcm_format())
        dec.bufferReady.connect(self._on_buffer)
        dec.finished.connect(self._on_qt_finished)
        dec.error.connect(lambda *_: self._on_qt_error())
        dec.setSource(QUrl.fromLocalFile(self.path))
        dec.start()

    def _on_buffer(self) -> None:
        dec = self._decoder
        if dec is None or self._finished:
            return
        try:
            while dec.bufferAvailable():
                buf = dec.read()
                if not buf.isValid():
                    continue
                f = buf.format()
                if (f.sampleRate() != SAMPLE_RATE or f.channelCount() != CHANNELS
                        or f.sampleFormat() != QAudioFormat.SampleFormat.Int16):
                    # Backend ignored setAudioFormat: let ffmpeg do the conversion.
                    self._fallback_ffmpeg()
                    return
                self._chunks.append(bytes(buf.constData()))
                if self._chunks.size() > MAX_SOUND_BYTES:
                    self._finish(None, "Il suono è troppo lungo (massimo 15 minuti)")
                    return
        except Exception as exc:  # never let exceptions escape into Qt
            self._finish(None, f"Errore di decodifica: {exc}")

    def _on_qt_finished(self) -> None:
        if self._finished or self._decoder is None:
            return
        self._on_buffer()
        if self._finished:
            return
        if self._chunks.size() < BYTES_PER_FRAME:
            self._fallback_ffmpeg()
            return
        self._finish(self._chunks, None)

    def _on_qt_error(self) -> None:
        if self._finished or self._decoder is None:
            return
        if not os.path.isfile(self.path):
            self._finish(None, f"File audio non trovato: {self.path}")
            return
        self._fallback_ffmpeg()

    # -- ffmpeg path
    def _fallback_ffmpeg(self) -> None:
        if self._finished:
            return
        self._teardown()
        self.method = "ffmpeg"
        self._chunks = QByteArray()
        proc = QProcess(self)
        self._proc = proc
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        proc.readyReadStandardOutput.connect(self._on_ffmpeg_output)
        proc.finished.connect(lambda *_: self._on_ffmpeg_finished())
        proc.errorOccurred.connect(lambda *_: self._on_ffmpeg_error())
        proc.start("ffmpeg", ["-nostdin", "-v", "error", "-i", self.path, "-vn", "-sn",
                              "-f", "s16le", "-acodec", "pcm_s16le", "-ac", str(CHANNELS),
                              "-ar", str(SAMPLE_RATE), "-"])

    def _on_ffmpeg_output(self) -> None:
        if self._proc is None or self._finished:
            return
        self._chunks.append(self._proc.readAllStandardOutput())
        if self._chunks.size() > MAX_SOUND_BYTES:
            self._finish(None, "Il suono è troppo lungo (massimo 15 minuti)")

    def _on_ffmpeg_finished(self) -> None:
        proc = self._proc
        if proc is None or self._finished:
            return
        self._on_ffmpeg_output()
        if self._finished:
            return
        ok = (proc.exitStatus() == QProcess.ExitStatus.NormalExit and proc.exitCode() == 0)
        if ok and self._chunks.size() >= BYTES_PER_FRAME:
            self._finish(self._chunks, None)
        else:
            name = os.path.basename(self.path)
            if os.path.splitext(name)[1].lower() in SUPPORTED_VIDEO_EXTS:
                self._finish(None, f"Il video non contiene una traccia audio leggibile: {name}")
            else:
                self._finish(None, f"Impossibile decodificare il file audio: {name}")

    def _on_ffmpeg_error(self) -> None:
        if self._proc is None or self._finished:
            return
        if self._proc.error() == QProcess.ProcessError.FailedToStart:
            self._finish(None, "Impossibile decodificare il file audio "
                               f"{os.path.basename(self.path)} (ffmpeg non disponibile)")

    # -- common
    def _on_timeout(self) -> None:
        if not self._finished:
            self._finish(None, f"Decodifica troppo lenta, annullata: {os.path.basename(self.path)}")

    def _teardown(self) -> None:
        if self._decoder is not None:
            dec, self._decoder = self._decoder, None
            try:
                dec.blockSignals(True)
                dec.stop()
            except RuntimeError:
                pass
            dec.deleteLater()
        if self._proc is not None:
            proc, self._proc = self._proc, None
            try:
                proc.blockSignals(True)
                if proc.state() != QProcess.ProcessState.NotRunning:
                    proc.kill()
                    proc.waitForFinished(500)
            except RuntimeError:
                pass
            proc.deleteLater()

    def _finish(self, data: QByteArray | None, error: str | None) -> None:
        if self._finished:
            return
        self._finished = True
        self._timeout.stop()
        if data is not None:
            extra = data.size() % BYTES_PER_FRAME
            if extra:
                data.chop(extra)
        self.data = data
        self.error_message = error
        self._teardown()
        self.done.emit(self)


class _CacheEntry:
    __slots__ = ("path", "data", "size")

    def __init__(self, path: str, data: QByteArray):
        self.path = path
        self.data = data
        self.size = data.size()


# ============================================================================ playback worker
class _LoopDevice(QIODevice):
    """Read-only sequential device over PCM bytes that wraps around while ``looping``.

    Turning ``looping`` off lets the current pass finish and then reports end of data."""

    def __init__(self, data: QByteArray, parent=None):
        super().__init__(parent)
        self._ba = data                 # keeps the shared buffer alive
        self._mv = memoryview(data)     # zero-copy view; slices are copied once into bytes
        self._size = data.size()
        self._pos = 0
        self.looping = True
        self.passes = 0

    def isSequential(self) -> bool:
        return True

    def atEnd(self) -> bool:
        return (not self.looping) and self._pos >= self._size

    def bytesAvailable(self) -> int:
        if self.looping:
            return 1 << 30
        return max(0, self._size - self._pos) + super().bytesAvailable()

    def readData(self, maxlen: int):
        size = self._size
        if size <= 0 or maxlen <= 0:
            return b""
        pos = self._pos
        if pos + maxlen <= size:            # common case: one slice
            self._pos = pos + maxlen
            return bytes(self._mv[pos:pos + maxlen])
        if not self.looping:
            if pos >= size:
                return b""
            self._pos = size
            return bytes(self._mv[pos:size])
        parts = []
        remaining = maxlen
        while remaining > 0:
            take = min(remaining, size - pos)
            parts.append(self._mv[pos:pos + take])
            remaining -= take
            pos += take
            if pos >= size:
                pos = 0
                self.passes += 1
        self._pos = pos
        return b"".join(parts)

    def writeData(self, data) -> int:
        return -1

    def close(self) -> None:
        super().close()
        try:
            self._mv.release()
        except Exception:
            pass


class _SinkEntry:
    """One playing QAudioSink (one output of one voice) inside a worker."""
    __slots__ = ("vid", "kind", "sink", "io", "deadline", "duration_s", "t_request", "looping")

    def __init__(self, vid: int, kind: str, sink: QAudioSink, io: QIODevice, duration_s: float,
                 t_request: float | None, looping: bool):
        self.vid = vid
        self.kind = kind
        self.sink = sink
        self.io = io
        self.duration_s = duration_s
        self.t_request = t_request
        self.looping = looping
        self.deadline = None if looping else self.deadline_from(time.monotonic(), duration_s)

    @staticmethod
    def deadline_from(now: float, remaining_s: float) -> float:
        return now + remaining_s * 1.25 + 3.0 + DRAIN_MS / 1000.0


class _PlaybackWorker(QObject):
    """Owns QAudioSinks. Lives in its own thread and is driven by queued signals.

    ``QAudioSink.start()`` is synchronous with the PulseAudio backend (~12-30 ms, a server round
    trip) and blocks the thread that also feeds that thread's other sinks, so the engine spreads
    sinks over a few workers: starts run in parallel and a start never starves every voice."""

    sink_ended = Signal(int, str)          # voice id, output kind
    sink_error = Signal(int, str)          # voice id, Italian message

    def __init__(self, cancelled: set):
        super().__init__()
        self._entries: dict[tuple[int, str], _SinkEntry] = {}
        self._cancelled = cancelled         # shared with the engine (GIL-atomic set ops)
        self._watchdog: QTimer | None = None
        self._draining: set = set()         # (sink, io) waiting DRAIN_MS before release
        self._format = pcm_format()
        self._buffer_bytes = (int(BYTES_PER_SEC * SINK_BUFFER_MS / 1000) // BYTES_PER_FRAME
                              * BYTES_PER_FRAME)
        # Diagnostics (read by tests; plain ints/lists, updated under the GIL).
        self.live_sinks = 0
        self.live_devices = 0
        self.created_sinks = 0
        self.skipped_starts = 0
        self.underruns = 0
        self.latencies_ms: list[float] = []

    # ----------------------------------------------------------------- slots (worker thread)
    @Slot(int, str, object)
    def start_sink(self, vid: int, kind: str, spec: dict) -> None:
        if vid in self._cancelled:          # killed (e.g. by the voice cap) before we got here
            self.skipped_starts += 1
            return
        try:
            self._start_sink(vid, kind, spec)
        except Exception as exc:
            traceback.print_exc()
            entry = self._entries.pop((vid, kind), None)
            if entry is not None:
                self._dispose(entry.sink, entry.io)
            self.sink_error.emit(vid, f"Errore di riproduzione: {exc}")
            self.sink_ended.emit(vid, kind)

    def _start_sink(self, vid: int, kind: str, spec: dict) -> None:
        if self._watchdog is None:
            self._watchdog = QTimer(self)
            self._watchdog.setInterval(WATCHDOG_INTERVAL_MS)
            self._watchdog.timeout.connect(self._on_watchdog)
            self._watchdog.start()
        data: QByteArray = spec["data"]
        device: QAudioDevice = spec["device"]
        looping = bool(spec.get("loop"))
        if looping:
            io = _LoopDevice(data, self)
        else:
            io = QBuffer(self)
            io.setData(data)                # implicit sharing: no copy
        io.open(QIODevice.OpenModeFlag.ReadOnly)
        self.live_devices += 1
        io.destroyed.connect(self._on_device_destroyed)
        sink = QAudioSink(device, self._format, self)
        self.live_sinks += 1
        self.created_sinks += 1
        sink.destroyed.connect(self._on_sink_destroyed)
        sink.setBufferSize(self._buffer_bytes)
        sink.setVolume(spec["gain"])
        entry = _SinkEntry(vid, kind, sink, io, data.size() / BYTES_PER_SEC,
                           spec.get("t_request"), looping)
        self._entries[(vid, kind)] = entry
        # Zero-argument callback on purpose: PySide6 6.12 cannot convert the QAudio::State
        # argument for plain Python callables ("cannot be converted").
        sink.stateChanged.connect(self._state_callback(entry))
        sink.start(io)
        if self._entries.get((vid, kind)) is not entry:
            return                          # finished synchronously inside start()
        if sink.error() != QtAudio.Error.NoError or sink.state() == QtAudio.State.StoppedState:
            self._finish(entry, drain=False)
            self.sink_error.emit(vid, f"Impossibile aprire l'uscita audio «{device.description()}»")

    @Slot(object)
    def stop_voices(self, vids) -> None:
        vids = set(vids)
        for key in [k for k in self._entries if k[0] in vids]:
            self._kill(key)

    @Slot()
    def stop_everything(self) -> None:
        for key in list(self._entries):
            self._kill(key)

    @Slot(str)
    def stop_kind(self, kind: str) -> None:
        for key in [k for k in self._entries if k[1] == kind]:
            entry = self._entries.pop(key)
            self._detach(entry)
            self._dispose(entry.sink, entry.io)
            self.sink_ended.emit(entry.vid, entry.kind)

    @Slot(object)
    def set_gains(self, gains: dict) -> None:
        for (vid, kind), entry in self._entries.items():
            gain = gains.get(vid, {}).get(kind)
            if gain is not None:
                entry.sink.setVolume(gain)

    @Slot(int, bool)
    def set_loop(self, vid: int, looping: bool) -> None:
        if looping:
            return   # looping cannot be added to a voice that is already playing
        for (v, _), entry in self._entries.items():
            if v != vid or not entry.looping:
                continue
            entry.looping = False
            io = entry.io
            remaining = entry.duration_s
            if isinstance(io, _LoopDevice):
                io.looping = False          # finish the current pass, then end of data
                remaining = max(0.0, (io._size - io._pos) / BYTES_PER_SEC)
            entry.deadline = _SinkEntry.deadline_from(time.monotonic(), remaining)

    @Slot()
    def shutdown(self) -> None:
        try:
            if self._watchdog is not None:
                self._watchdog.stop()
            for key in list(self._entries):
                self._kill(key)
            for sink, io in list(self._draining):
                self._dispose(sink, io)
            self._draining.clear()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        finally:
            QThread.currentThread().quit()

    # ----------------------------------------------------------------- internals
    def _state_callback(self, entry: _SinkEntry):
        return lambda: self._on_state(entry)

    def _on_state(self, entry: _SinkEntry) -> None:
        try:
            if self._entries.get((entry.vid, entry.kind)) is not entry:
                return
            state = entry.sink.state()
            if state == QtAudio.State.ActiveState:
                if entry.t_request is not None:
                    self.latencies_ms.append((time.perf_counter() - entry.t_request) * 1000.0)
                    if len(self.latencies_ms) > 1000:
                        del self.latencies_ms[:500]
                    entry.t_request = None
            elif state == QtAudio.State.IdleState:
                if entry.io.atEnd():
                    self._finish(entry, drain=True)
                else:
                    self.underruns += 1     # data left: transient underrun, the sink resumes
            elif state == QtAudio.State.StoppedState:
                if entry.sink.error() != QtAudio.Error.NoError:   # device vanished, ...
                    self._finish(entry, drain=False)
        except Exception:
            traceback.print_exc()

    @staticmethod
    def _detach(entry: _SinkEntry) -> None:
        try:
            entry.sink.stateChanged.disconnect()
        except (RuntimeError, TypeError):
            pass

    def _finish(self, entry: _SinkEntry, drain: bool) -> None:
        """The sink is done on its own (end of data / error): release it and report."""
        self._entries.pop((entry.vid, entry.kind), None)
        self._detach(entry)
        if drain:
            # Stopping right at Idle truncates the few ms still queued in the server.
            pair = (entry.sink, entry.io)
            self._draining.add(pair)
            QTimer.singleShot(DRAIN_MS, self, lambda p=pair: self._release_drained(p))
        else:
            self._dispose(entry.sink, entry.io)
        self.sink_ended.emit(entry.vid, entry.kind)

    def _kill(self, key) -> None:
        """Stopped on request: the engine already forgot the voice, no report needed."""
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._detach(entry)
            self._dispose(entry.sink, entry.io)

    def _release_drained(self, pair) -> None:
        if pair in self._draining:
            self._draining.discard(pair)
            self._dispose(*pair)

    @staticmethod
    def _dispose(sink: QAudioSink, io: QIODevice) -> None:
        try:
            sink.stop()
            sink.deleteLater()
        except RuntimeError:
            pass
        try:
            io.close()
            io.deleteLater()
        except RuntimeError:
            pass

    def _on_watchdog(self) -> None:
        now = time.monotonic()
        for entry in list(self._entries.values()):
            if entry.deadline is not None and now > entry.deadline:
                self._entries.pop((entry.vid, entry.kind), None)
                self._detach(entry)
                self._dispose(entry.sink, entry.io)
                self.sink_ended.emit(entry.vid, entry.kind)

    def _on_sink_destroyed(self, *_):
        self.live_sinks -= 1

    def _on_device_destroyed(self, *_):
        self.live_devices -= 1


# ============================================================================ engine
class _WorkerLink(QObject):
    """Per-worker command channel (queued into that worker's thread)."""
    start = Signal(int, str, object)


class AudioEngine(QObject):
    playing_changed = Signal(str, bool)   # sound_id, any voice of it playing
    error = Signal(str, str)              # sound_id, Italian message

    # commands to the worker thread (queued connections)
    _cmd_stop = Signal(object)
    _cmd_stop_all = Signal()
    _cmd_stop_kind = Signal(str)
    _cmd_gains = Signal(object)
    _cmd_loop = Signal(int, bool)
    _cmd_shutdown = Signal()

    def __init__(self, library, parent=None):
        super().__init__(parent)
        self._library = library
        self._shut_down = False

        # cache / decoding
        self._cache: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._cache_bytes = 0
        self._durations: dict[str, tuple[str, int]] = {}
        self._failed: dict[str, str] = {}            # sound_id -> path that failed (prefetch)
        self._queue: deque[str] = deque()
        self._urgent: set[str] = set()
        self._jobs: dict[str, _DecodeJob] = {}
        self._pending: dict[str, int] = {}           # sound_id -> number of voices to start

        # voices (GUI-thread bookkeeping; the worker owns the sinks)
        self._voices: OrderedDict[int, str] = OrderedDict()   # voice id -> sound id, oldest first
        self._voice_kinds: dict[int, set[str]] = {}          # outputs still playing
        self._cancelled: set[int] = set()   # killed voice ids, shared with the workers
        self._next_vid = 1
        self._reported: set[str] = set()
        self._known_paths: dict[str, str] = {s.id: s.path for s in library.sounds}
        self._known_loop: dict[str, bool] = {s.id: s.loop for s in library.sounds}
        s = library.settings
        self._last_outputs = (s.monitor_enabled, s.mic_enabled)

        # devices
        self._media_devices = QMediaDevices(self)
        self._outputs: list[QAudioDevice] = []
        self._inject_ready: bool | None = None   # None = unknown, trust QMediaDevices
        self._refresh_devices()
        self._media_devices.audioOutputsChanged.connect(self._refresh_devices)

        # playback worker threads
        self._threads: list[QThread] = []
        self._workers: list[_PlaybackWorker] = []
        self._links: list[_WorkerLink] = []
        self._rr = 0
        for i in range(PLAYBACK_THREADS):
            thread = QThread()
            thread.setObjectName(f"soundboard-audio-{i}")
            worker = _PlaybackWorker(self._cancelled)
            worker.moveToThread(thread)
            link = _WorkerLink(self)
            link.start.connect(worker.start_sink)
            self._cmd_stop.connect(worker.stop_voices)
            self._cmd_stop_all.connect(worker.stop_everything)
            self._cmd_stop_kind.connect(worker.stop_kind)
            self._cmd_gains.connect(worker.set_gains)
            self._cmd_loop.connect(worker.set_loop)
            self._cmd_shutdown.connect(worker.shutdown)
            worker.sink_ended.connect(self._on_sink_ended)
            worker.sink_error.connect(self._on_sink_error)
            thread.start(QThread.Priority.TimeCriticalPriority)
            self._threads.append(thread)
            self._workers.append(worker)
            self._links.append(link)

        library.settings_changed.connect(self._on_settings_changed)
        library.sounds_changed.connect(self._on_sounds_changed)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        QTimer.singleShot(0, self, self._schedule_prefetch)

    # ================================================================ public API
    def trigger(self, sound_id: str) -> None:
        if self._shut_down:
            return
        try:
            self._trigger(sound_id)
        except Exception as exc:
            traceback.print_exc()
            self.error.emit(sound_id, f"Errore interno durante la riproduzione: {exc}")
        finally:
            self._emit_changes()

    def stop(self, sound_id: str) -> None:
        try:
            self._pending.pop(sound_id, None)
            self._kill_voices(sound_id)
        finally:
            self._emit_changes()

    def stop_all(self) -> None:
        try:
            self._pending.clear()
            if self._voices:
                self._cancel(list(self._voices))
                self._voices.clear()
                self._voice_kinds.clear()
                self._cmd_stop_all.emit()
        finally:
            self._emit_changes()

    def is_playing(self, sound_id: str) -> bool:
        return sound_id in self._voices.values()

    def playing_ids(self) -> set[str]:
        return set(self._voices.values())

    def duration_ms(self, sound_id: str) -> int | None:
        sound = self._library.get(sound_id)
        known = self._durations.get(sound_id)
        if sound is None or known is None or known[0] != sound.path:
            return None
        return known[1]

    def set_inject_sink_ready(self, ready: bool) -> None:
        """Tell the engine whether the internal inject sink exists (connect
        ``PipeWireRouter.sink_ready_changed`` here).

        Needed because Qt's PulseAudio backend never drops removed sinks from
        ``QMediaDevices.audioOutputs()``, and a stream opened on a vanished sink silently falls
        back to the default output: the "mic copy" would then play in the user's headphones.
        Without this hook the engine trusts ``QMediaDevices``."""
        try:
            self._inject_ready = bool(ready)
            if ready:
                self._refresh_devices()
            else:
                # Streams of a removed sink get moved to the default output: stop them.
                self._drop_kind(KIND_MIC)
        except Exception:
            traceback.print_exc()
        finally:
            self._emit_changes()

    def shutdown(self) -> None:
        if self._shut_down:
            return
        self._shut_down = True
        try:
            for job in list(self._jobs.values()):
                job.cancel()
                job.deleteLater()
            self._jobs.clear()
            self._queue.clear()
            self._pending.clear()
            self._voices.clear()
            self._voice_kinds.clear()
            self._emit_changes()
            self._cmd_shutdown.emit()
            for thread in self._threads:
                if not thread.wait(3000):
                    thread.quit()
                    thread.wait(1000)
            self._cache.clear()
            self._cache_bytes = 0
        except Exception:
            traceback.print_exc()

    # ================================================================ triggering
    def _trigger(self, sid: str) -> None:
        sound = self._library.get(sid)
        if sound is None:
            return
        mode = self._library.effective_play_mode(sid)
        stop_others = self._library.effective_stop_others(sid)
        active = self.is_playing(sid) or sid in self._pending

        if mode == "stop" and active:
            self._pending.pop(sid, None)
            self._kill_voices(sid)
            return
        if stop_others:
            for other in (self.playing_ids() | set(self._pending)) - {sid}:
                self._pending.pop(other, None)
                self._kill_voices(other)

        entry = self._cache_get(sid, sound.path)
        if entry is None:
            if not os.path.isfile(sound.path):
                self._pending.pop(sid, None)
                self.error.emit(sid, f"File audio non trovato: {sound.path}")
                return
            if mode == "overlap":
                self._pending[sid] = min(self._pending.get(sid, 0) + 1, MAX_PENDING_PER_SOUND)
            else:
                self._pending[sid] = 1
            self._request_decode(sid, urgent=True)
            return

        if mode == "restart":
            self._kill_voices(sid)
        self._start_voice(sound, entry)

    def _start_voice(self, sound, entry: _CacheEntry) -> bool:
        outputs = self._resolve_outputs(sound)
        if not outputs:
            s = self._library.settings
            if not s.monitor_enabled and not s.mic_enabled:
                self.error.emit(sound.id, "Nessuna uscita attiva: abilita l'ascolto o il microfono")
            elif not s.monitor_enabled:
                self.error.emit(sound.id, "Il dispositivo interno per il microfono non è disponibile")
            else:
                self.error.emit(sound.id, "Nessun dispositivo di uscita audio disponibile")
            return False
        while len(self._voices) >= MAX_VOICES:
            old_vid, _ = self._voices.popitem(last=False)
            self._voice_kinds.pop(old_vid, None)
            self._cancel([old_vid])
            self._cmd_stop.emit([old_vid])
        vid = self._next_vid
        self._next_vid += 1
        self._voices[vid] = sound.id
        self._voice_kinds[vid] = {k for k, _, _ in outputs}
        t_request = time.perf_counter()
        for kind, device, gain in outputs:
            link = self._links[self._rr % len(self._links)]
            self._rr += 1
            link.start.emit(vid, kind, {"data": entry.data, "device": device, "gain": gain,
                                        "loop": sound.loop, "t_request": t_request})
        return True

    def _cancel(self, vids) -> None:
        self._cancelled.update(vids)
        if len(self._cancelled) > 4096:     # ids are monotonic: forget very old ones
            floor = self._next_vid - 2048
            self._cancelled.difference_update([v for v in list(self._cancelled) if v < floor])

    def _kill_voices(self, sid: str) -> None:
        vids = [v for v, s in self._voices.items() if s == sid]
        if not vids:
            return
        for v in vids:
            del self._voices[v]
            self._voice_kinds.pop(v, None)
        self._cancel(vids)
        self._cmd_stop.emit(vids)

    def _emit_changes(self) -> None:
        current = set(self._voices.values())
        started = current - self._reported
        ended = self._reported - current
        self._reported = current
        for sid in ended:
            self.playing_changed.emit(sid, False)
        for sid in started:
            self.playing_changed.emit(sid, True)

    def _on_sink_ended(self, vid: int, kind: str) -> None:
        kinds = self._voice_kinds.get(vid)
        if kinds is None:
            return
        kinds.discard(kind)
        if not kinds:
            del self._voice_kinds[vid]
            self._voices.pop(vid, None)
            self._emit_changes()

    def _on_sink_error(self, vid: int, message: str) -> None:
        sid = self._voices.get(vid, "")
        self.error.emit(sid, message)

    # ================================================================ outputs / volume
    def _refresh_devices(self) -> None:
        try:
            self._outputs = list(QMediaDevices.audioOutputs())
        except Exception:
            traceback.print_exc()
            self._outputs = []

    def _monitor_device(self) -> QAudioDevice | None:
        wanted = self._library.settings.monitor_device
        if wanted:
            for dev in self._outputs:
                if _device_id(dev) == wanted:
                    return dev
        dev = QMediaDevices.defaultAudioOutput()
        return None if dev.isNull() else dev

    def _inject_device(self) -> QAudioDevice | None:
        if self._inject_ready is False:
            return None
        for dev in self._outputs:
            if _device_id(dev) == INJECT_SINK_NAME:
                return dev
        for dev in self._outputs:   # fallback: some backends expose the name only in the description
            if INJECT_SINK_NAME in dev.description():
                return dev
        return None

    def _gains(self, sound_volume: float) -> dict[str, float]:
        s = self._library.settings
        return {KIND_MONITOR: perceptual_gain(sound_volume * s.monitor_volume),
                KIND_MIC: perceptual_gain(sound_volume * s.mic_volume)}

    def _resolve_outputs(self, sound) -> list:
        s = self._library.settings
        gains = self._gains(sound.volume)
        outputs = []
        if s.monitor_enabled:
            dev = self._monitor_device()
            if dev is not None:
                outputs.append((KIND_MONITOR, dev, gains[KIND_MONITOR]))
        if s.mic_enabled:
            dev = self._inject_device()
            if dev is not None:
                outputs.append((KIND_MIC, dev, gains[KIND_MIC]))
        return outputs

    def _push_gains(self) -> None:
        if not self._voices:
            return
        per_sound = {}
        gains = {}
        for vid, sid in self._voices.items():
            if sid not in per_sound:
                sound = self._library.get(sid)
                per_sound[sid] = self._gains(sound.volume) if sound is not None else None
            if per_sound[sid] is not None:
                gains[vid] = per_sound[sid]
        self._cmd_gains.emit(gains)

    def _on_settings_changed(self) -> None:
        try:
            s = self._library.settings
            monitor, mic = s.monitor_enabled, s.mic_enabled
            if self._last_outputs[0] and not monitor:
                self._drop_kind(KIND_MONITOR)
            if self._last_outputs[1] and not mic:
                self._drop_kind(KIND_MIC)
            self._last_outputs = (monitor, mic)
            self._push_gains()
        except Exception:
            traceback.print_exc()
        finally:
            self._emit_changes()

    def _drop_kind(self, kind: str) -> None:
        self._cmd_stop_kind.emit(kind)
        for vid in list(self._voice_kinds):
            kinds = self._voice_kinds[vid]
            kinds.discard(kind)
            if not kinds:
                del self._voice_kinds[vid]
                self._voices.pop(vid, None)
                self._cancel([vid])

    def _on_sounds_changed(self) -> None:
        try:
            sounds = {s.id: s for s in self._library.sounds}
            for sid in list(self._known_paths):
                sound = sounds.get(sid)
                if sound is None or sound.path != self._known_paths[sid]:
                    self._invalidate(sid)
                    if sound is None:
                        self._pending.pop(sid, None)
                        self._kill_voices(sid)
            for sid, sound in sounds.items():
                if self._known_loop.get(sid) and not sound.loop:
                    for vid, vsid in self._voices.items():
                        if vsid == sid:
                            self._cmd_loop.emit(vid, False)
            self._known_paths = {sid: s.path for sid, s in sounds.items()}
            self._known_loop = {sid: s.loop for sid, s in sounds.items()}
            self._push_gains()
            self._schedule_prefetch()
        except Exception:
            traceback.print_exc()
        finally:
            self._emit_changes()

    # ================================================================ cache / decoding
    def _cache_get(self, sid: str, path: str) -> _CacheEntry | None:
        entry = self._cache.get(sid)
        if entry is None:
            return None
        if entry.path != path:
            self._invalidate(sid)
            return None
        self._cache.move_to_end(sid)
        return entry

    def _cache_put(self, sid: str, entry: _CacheEntry) -> None:
        old = self._cache.pop(sid, None)
        if old is not None:
            self._cache_bytes -= old.size
        self._cache[sid] = entry
        self._cache_bytes += entry.size
        while self._cache_bytes > CACHE_LIMIT_BYTES and len(self._cache) > 1:
            _, evicted = self._cache.popitem(last=False)
            self._cache_bytes -= evicted.size   # playing voices keep their own reference

    def _invalidate(self, sid: str) -> None:
        entry = self._cache.pop(sid, None)
        if entry is not None:
            self._cache_bytes -= entry.size
        self._durations.pop(sid, None)
        self._failed.pop(sid, None)
        job = self._jobs.pop(sid, None)
        if job is not None:
            job.cancel()
            job.deleteLater()
            if sid in self._pending:
                self._request_decode(sid, urgent=True)

    def _schedule_prefetch(self) -> None:
        if self._shut_down:
            return
        for sound in self._library.sounds:
            if (sound.id in self._cache or sound.id in self._jobs or sound.id in self._queue
                    or self._failed.get(sound.id) == sound.path):
                continue
            self._queue.append(sound.id)
        self._pump()

    def _request_decode(self, sid: str, urgent: bool) -> None:
        if urgent:
            self._urgent.add(sid)
            self._failed.pop(sid, None)
            try:
                self._queue.remove(sid)
            except ValueError:
                pass
            if sid not in self._jobs:
                self._queue.appendleft(sid)
        elif sid not in self._jobs and sid not in self._queue:
            self._queue.append(sid)
        self._pump()

    def _pump(self) -> None:
        if self._shut_down:
            return
        while self._queue and len(self._jobs) < MAX_PARALLEL_DECODES:
            sid = self._queue.popleft()
            sound = self._library.get(sid)
            if sound is None or sid in self._jobs:
                continue
            if sid in self._cache and self._cache[sid].path == sound.path:
                continue
            if sid not in self._urgent:
                if self._failed.get(sid) == sound.path:
                    continue
                if self._cache_bytes >= CACHE_LIMIT_BYTES * PREFETCH_FILL_RATIO:
                    continue   # keep the cache for what is actually played
            job = _DecodeJob(sid, sound.path, self)
            self._jobs[sid] = job
            job.done.connect(self._on_decoded)
            job.start()

    def _on_decoded(self, job: _DecodeJob) -> None:
        try:
            self._handle_decoded(job)
        except Exception:
            traceback.print_exc()
        finally:
            job.deleteLater()
            self._emit_changes()
            QTimer.singleShot(0, self, self._pump)

    def _handle_decoded(self, job: _DecodeJob) -> None:
        sid = job.sound_id
        if self._jobs.get(sid) is not job:
            return   # cancelled / superseded
        del self._jobs[sid]
        urgent = sid in self._urgent
        self._urgent.discard(sid)
        sound = self._library.get(sid)
        if sound is None:
            self._pending.pop(sid, None)
            return
        if sound.path != job.path:      # path changed while decoding
            if sid in self._pending:
                self._request_decode(sid, urgent=True)
            return
        if job.data is None:
            self._failed[sid] = job.path
            count = self._pending.pop(sid, 0)
            if urgent or count:
                self.error.emit(sid, job.error_message or "Impossibile decodificare il file audio")
            return
        entry = _CacheEntry(job.path, job.data)
        self._durations[sid] = (job.path, int(entry.size * 1000 // BYTES_PER_SEC))
        self._cache_put(sid, entry)
        count = self._pending.pop(sid, 0)
        if count:
            if self._library.effective_play_mode(sid) == "restart":
                self._kill_voices(sid)
            for _ in range(count):
                self._start_voice(sound, entry)

    # ================================================================ diagnostics (tests)
    def _debug_stats(self) -> dict:
        ws = self._workers
        return {"voices": len(self._voices),
                "worker_sinks": sum(len(w._entries) for w in ws),
                "draining": sum(len(w._draining) for w in ws),
                "live_sinks": sum(w.live_sinks for w in ws),
                "live_devices": sum(w.live_devices for w in ws),
                "created_sinks": sum(w.created_sinks for w in ws),
                "skipped_starts": sum(w.skipped_starts for w in ws),
                "underruns": sum(w.underruns for w in ws),
                "cache_bytes": self._cache_bytes, "cached": len(self._cache),
                "jobs": len(self._jobs), "pending": dict(self._pending)}

    def _debug_latencies(self) -> list[float]:
        out = []
        for w in self._workers:
            out.extend(w.latencies_ms)
        return out
