"""Microphone output on Windows and macOS: a virtual audio cable instead of PipeWire.

Why this differs from Linux
---------------------------
On Linux, ``pipewire_router`` links the sounds straight into the streams of the recording apps
(Discord, OBS, ...), so nobody has to select a virtual microphone. Windows and macOS offer
nothing like that: an app cannot add audio to another app's microphone stream, and a new
input device can only be created by an audio driver (a kernel driver on Windows, a HAL plug-in
on macOS). PoundSad installs no driver. So:

* the "mic copy" of every sound is played into an OUTPUT device the user already has, normally
  the playback side of a virtual cable (VB-CABLE "CABLE Input", Voicemeeter, BlackHole,
  Loopback, ...); the recording apps then use the cable's recording side ("CABLE Output",
  "BlackHole 2ch") as their microphone;
* ``Settings.mic_source`` holds that output device id; ``None`` picks a known virtual cable
  automatically (``KNOWN_CABLES``, most specific first);
* optionally (``Settings.mic_passthrough``) the real microphone is copied into the same cable
  (``_Passthrough``, in its own thread), so the apps that record from the cable hear the voice
  and the sounds together. Its own recording side is never offered as that microphone (it
  would feed back);
* without any virtual cable, playing into the microphone is simply unavailable (status in the
  UI); OBS can still capture PoundSad's own audio (application audio capture).

The class has the public surface of ``PipeWireRouter`` that the app and the UI use
(``sources_changed``, ``clients_changed``, ``sink_ready_changed``, ``error``, ``start``,
``shutdown``, ``is_sink_ready``, ``list_sources``, ``set_target_source``, ``target_source``,
``injected_clients``) plus ``device_changed(str|None)`` for ``AudioEngine.set_mic_device``.
``kind == "device"`` lets the UI pick its texts.
"""
from __future__ import annotations

import re
import sys
import time
import traceback
from array import array
from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication, QObject, QThread, QTimer, Signal, Slot
from PySide6.QtMultimedia import (QAudioDevice, QAudioFormat, QAudioSink, QAudioSource, QMediaDevices,
                                  QtAudio)

from .i18n import tr

# Substrings (lower case) of the PLAYBACK side of known virtual cables, best first.
KNOWN_CABLES = (
    "cable input",            # VB-Audio Virtual Cable (Windows, macOS: "VB-Cable")
    "vb-cable",
    "blackhole",              # BlackHole (macOS)
    "voicemeeter input",      # Voicemeeter (Windows), its recording side is "Voicemeeter Out ..."
    "voicemeeter aux input",
    "voicemeeter vaio3 input",
    "loopback audio",         # Rogue Amoeba Loopback (macOS)
    "virtual audio cable",    # VAC by E. Muzychenko ("Line 1 (Virtual Audio Cable)")
    "vb-audio",
    "soundflower",
)
# Substrings (lower case) of the RECORDING side of virtual cables: never used as the real
# microphone of the passthrough (the cable would record itself).
CABLE_RECORDING_SIDES = ("cable output", "vb-cable", "blackhole", "voicemeeter out", "voicemeeter",
                         "loopback audio", "virtual audio cable", "vb-audio", "soundflower")

PASSTHROUGH_RATE = 48000
SOURCE_BUFFER_MS = 20      # small capture chunks: the delay added to the voice stays low
SINK_BUFFER_MS = 80        # playback side: enough not to underrun when the GUI is busy;
                           # when the cable doesn't drain, new audio is dropped (no queue)
RECONCILE_DELAY_MS = 150
RETRY_MIN_MS = 2_000       # passthrough failed or died: retry after this long, doubling...
RETRY_MAX_MS = 60_000      # ...up to this
STABLE_S = 30.0            # a run that lasted this long resets the retry delay
STALL_S = 3.0              # no audio from the microphone for this long: the stream is dead
_STREAM_ERRORS = (QtAudio.Error.OpenError, QtAudio.Error.IOError, QtAudio.Error.FatalError)

# (QThread, worker) pairs that did not stop at shutdown: Qt aborts the process if a running
# QThread is destroyed, so they stay referenced here until the process exits (as in audio_engine).
_STUCK_THREADS: list = []


@dataclass
class MicSource:
    """Same fields as pipewire_router.MicSource (the UI uses .name/.description/.is_virtual)."""
    name: str          # QAudioDevice id (decoded)
    description: str   # human readable
    is_virtual: bool


def device_id(dev) -> str:
    try:
        return bytes(dev.id().data()).decode("utf-8", "replace")
    except Exception:
        return ""


def cable_rank(description: str) -> int | None:
    """Index in KNOWN_CABLES of a playback device description (lower = better), else None."""
    d = (description or "").lower()
    for i, pattern in enumerate(KNOWN_CABLES):
        if pattern in d:
            return i
    return None


def is_cable_recording_side(description: str) -> bool:
    d = (description or "").lower()
    return any(p in d for p in CABLE_RECORDING_SIDES)


def recording_side_name(description: str) -> str:
    """What the user selects as the microphone in Discord/OBS for this cable output."""
    d = (description or "").lower()
    if "voicemeeter" in d:
        return "Voicemeeter Out B1"
    if "cable" in d or "vb-audio" in d:
        # VB-Audio names both sides alike: "CABLE Input" / "CABLE Output", "CABLE-A Input",
        # "Hi-Fi Cable Input" (any case). The first word "input" becomes "output", same case.
        def flip(m: re.Match) -> str:
            w = m.group(0)
            return "OUTPUT" if w.isupper() else "Output" if w[0].isupper() else "output"
        return re.sub(r"\binput\b", flip, description, count=1, flags=re.IGNORECASE)
    return description   # BlackHole, Loopback, VB-Cable (macOS): same name on both sides


def pick_cable(outputs: list[MicSource]) -> MicSource | None:
    best, rank = None, None
    for src in outputs:
        r = cable_rank(src.description)
        if r is not None and (rank is None or r < rank):
            best, rank = src, r
    return best


class _QtDevices:
    """Device enumeration (a test hook replaces it): lists of MicSource + QAudioDevice lookup."""

    def __init__(self, parent: QObject):
        self.media = QMediaDevices(parent)

    def outputs(self) -> list[MicSource]:
        out = []
        for dev in QMediaDevices.audioOutputs():
            desc = dev.description()
            out.append(MicSource(device_id(dev), desc, cable_rank(desc) is not None))
        return out

    def inputs(self) -> list[MicSource]:
        out = []
        for dev in QMediaDevices.audioInputs():
            desc = dev.description()
            out.append(MicSource(device_id(dev), desc, is_cable_recording_side(desc)))
        return out

    def default_input(self) -> str | None:
        dev = QMediaDevices.defaultAudioInput()
        return None if dev.isNull() else device_id(dev)

    def qt_output(self, dev_id: str):
        return next((d for d in QMediaDevices.audioOutputs() if device_id(d) == dev_id), None)

    def qt_input(self, dev_id: str):
        return next((d for d in QMediaDevices.audioInputs() if device_id(d) == dev_id), None)

    def connect_changes(self, slot) -> None:
        self.media.audioOutputsChanged.connect(slot)
        self.media.audioInputsChanged.connect(slot)


# ============================================================================ passthrough
def _format(channels: int, sample_format) -> QAudioFormat:
    fmt = QAudioFormat()
    fmt.setSampleRate(PASSTHROUGH_RATE)
    fmt.setChannelCount(channels)
    fmt.setSampleFormat(sample_format)
    return fmt


def _choose_formats(inp: QAudioDevice, out: QAudioDevice):
    """(input format, output format) with the same rate and sample format; channels may differ
    (1 <-> 2 is converted). None if the devices share no usable format."""
    sf = QAudioFormat.SampleFormat
    for sample_format in (sf.Int16, sf.Float, sf.Int32):
        outs = [c for c in (2, 1) if out.isFormatSupported(_format(c, sample_format))]
        ins = [c for c in (2, 1) if inp.isFormatSupported(_format(c, sample_format))]
        if outs and ins:
            return _format(ins[0], sample_format), _format(outs[0], sample_format)
    return None


_TYPECODES = {QAudioFormat.SampleFormat.Int16: "h", QAudioFormat.SampleFormat.Int32: "i",
              QAudioFormat.SampleFormat.Float: "f"}


def convert_channels(data: bytes, typecode: str, in_ch: int, out_ch: int) -> bytes:
    """Interleaved PCM, mono <-> stereo (C-speed slicing, no per-sample Python loop)."""
    if in_ch == out_ch:
        return data
    a = array(typecode)
    usable = len(data) - len(data) % (a.itemsize * in_ch)
    a.frombytes(data[:usable])
    if in_ch == 1 and out_ch == 2:
        out = array(typecode, bytes(a.itemsize * len(a) * 2))
        out[0::2] = a
        out[1::2] = a
        return out.tobytes()
    if in_ch == 2 and out_ch == 1:
        return a[0::2].tobytes()   # left channel: an average would need a Python loop
    return b""


class _Passthrough(QObject):
    """Lives in its own QThread: copies a microphone (QAudioSource, push mode) into the cable
    (QAudioSink, push mode). A stalled GUI thread can't make the voice stutter."""

    # Both carry the generation of the start() they belong to: the router ignores reports of a
    # run it has already replaced or stopped.
    failed = Signal(int, str)
    running = Signal(int, bool)

    def __init__(self):
        super().__init__()
        self._src: QAudioSource | None = None
        self._sink: QAudioSink | None = None
        self._in_io = None
        self._out_io = None
        self._conv = None
        self._gen = 0
        self._last_data = 0.0
        self._watchdog: QTimer | None = None

    @Slot(int, object, object)
    def start(self, gen: int, inp, out) -> None:
        self.stop()
        self._gen = gen
        try:
            formats = _choose_formats(inp, out)
            if formats is None:
                self.failed.emit(gen, tr("The microphone and the virtual cable have no audio format "
                                         "in common ({rate} Hz)", rate=PASSTHROUGH_RATE))
                return
            in_fmt, out_fmt = formats
            self._conv = (_TYPECODES[in_fmt.sampleFormat()], in_fmt.channelCount(), out_fmt.channelCount())
            self._sink = QAudioSink(out, out_fmt, self)
            self._sink.setBufferSize(out_fmt.bytesForDuration(SINK_BUFFER_MS * 1000))
            self._out_io = self._sink.start()
            self._src = QAudioSource(inp, in_fmt, self)
            self._src.setBufferSize(in_fmt.bytesForDuration(SOURCE_BUFFER_MS * 1000))
            self._in_io = self._src.start()
            if self._out_io is None or self._in_io is None:
                raise RuntimeError("audio device could not be opened")
            self._in_io.readyRead.connect(self._pump)
            # A stream can die without the device list changing (driver or audio service reset,
            # sleep/resume, format changed in the system settings, exclusive mode taken): watch
            # the streams' errors, and that the microphone keeps delivering audio.
            self._sink.stateChanged.connect(self._check_streams)
            self._src.stateChanged.connect(self._check_streams)
            self._last_data = time.monotonic()
            if self._watchdog is None:
                self._watchdog = QTimer(self)
                self._watchdog.setInterval(1000)
                self._watchdog.timeout.connect(self._check_stall)
            self._watchdog.start()
            self.running.emit(gen, True)
        except Exception as exc:
            traceback.print_exc()
            self.stop()
            self.failed.emit(gen, tr("Couldn't open the microphone for the virtual cable: {error}",
                                     error=exc))

    def _fail(self, why: str) -> None:
        gen = self._gen
        print(f"soundboard: passthrough stopped: {why}", file=sys.stderr)
        self.stop()
        self.failed.emit(gen, tr("The microphone or the virtual cable stopped working"))

    def _check_streams(self, *_args) -> None:
        for obj, name in ((self._src, "microphone"), (self._sink, "virtual cable")):
            if obj is None:
                return   # stopped by us
            err = obj.error()
            if err in _STREAM_ERRORS or obj.state() == QtAudio.State.StoppedState:
                self._fail(f"{name}: {obj.state().name}, {err.name}")
                return

    def _check_stall(self) -> None:
        if self._src is not None and time.monotonic() - self._last_data > STALL_S:
            self._fail(f"no audio from the microphone for {STALL_S:g} s")

    def _pump(self) -> None:
        if self._in_io is None or self._out_io is None or self._sink is None:
            return
        data = bytes(self._in_io.readAll())
        if not data:
            return
        self._last_data = time.monotonic()
        typecode, in_ch, out_ch = self._conv
        data = convert_channels(data, typecode, in_ch, out_ch)
        free = self._sink.bytesFree()
        if free <= 0:
            return   # cable not draining (device asleep): drop, never queue unbounded latency
        if len(data) > free:
            data = data[len(data) - free:]   # keep the newest audio
            frame = self._sink.format().bytesPerFrame() or 1
            data = data[len(data) % frame:]
        self._out_io.write(data)

    @Slot()
    def stop(self) -> None:
        if self._watchdog is not None:
            self._watchdog.stop()
        src, sink = self._src, self._sink
        # cleared first: the stateChanged that obj.stop() emits must not look like a failure
        self._src = self._sink = self._in_io = self._out_io = None
        for obj in (src, sink):
            if obj is not None:
                try:
                    obj.stop()
                    obj.deleteLater()
                except Exception:
                    pass
        if src is not None or sink is not None:
            self.running.emit(self._gen, False)

    @Slot()
    def shutdown(self) -> None:
        """Last command: stop, then end the thread from inside (after the queued commands)."""
        try:
            self.stop()
        finally:
            QThread.currentThread().quit()


# ============================================================================ router
class DeviceRouter(QObject):
    kind = "device"

    sources_changed = Signal()         # available output devices (cables) / microphones changed
    clients_changed = Signal()         # API parity with PipeWireRouter (never emitted)
    sink_ready_changed = Signal(bool)  # a virtual cable is selected and present
    device_changed = Signal(object)    # str | None: output device id for the mic copy
    passthrough_changed = Signal()     # passthrough running / failed state changed
    error = Signal(str)                # translated
    _cmd_start = Signal(int, object, object)
    _cmd_stop = Signal()
    _cmd_shutdown = Signal()

    def __init__(self, library, parent=None, *, devices=None, start_thread: bool = True):
        """``devices``/``start_thread``: test hooks (fake enumeration, no passthrough thread)."""
        super().__init__(parent)
        self._library = library
        self._devices = devices if devices is not None else _QtDevices(self)
        self._started = False
        self._shut = False
        self._target: str | None = None          # last set_target_source() (API parity)
        self._device: str | None = None          # resolved cable output id
        self._outputs: list[MicSource] = []
        self._inputs: list[MicSource] = []
        self._pt_wanted: tuple[str, str] | None = None   # (input id, output id) being played
        self._pt_running = False
        self._pt_error: str | None = None
        self._pt_gen = 0                 # generation of the current start (stale reports ignored)
        self._pt_failures = 0            # consecutive failures: the retry delay doubles
        self._pt_started_at = 0.0        # monotonic time the current run started
        self._pt_last_target: tuple[str, str] | None = None   # last target started
        self._pt_notified = False        # the failure toast was shown for this target
        self._permission_asked = False

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(RECONCILE_DELAY_MS)
        self._timer.timeout.connect(self._reconcile)
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._retry_passthrough)

        self._thread: QThread | None = None
        self._worker: _Passthrough | None = None
        if start_thread:
            self._thread = QThread()
            self._thread.setObjectName("soundboard-passthrough")
            self._worker = _Passthrough()
            self._worker.moveToThread(self._thread)
            self._cmd_start.connect(self._worker.start)
            self._cmd_stop.connect(self._worker.stop)
            self._cmd_shutdown.connect(self._worker.shutdown)
            self._worker.failed.connect(self._on_pt_failed)
            self._worker.running.connect(self._on_pt_running)
            self._thread.start(QThread.Priority.TimeCriticalPriority)

        try:
            self._devices.connect_changes(self._schedule)
        except Exception:
            traceback.print_exc()
        library.settings_changed.connect(self._schedule)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        self._refresh_lists()
        self._device = self._resolve()

    # ------------------------------------------------------------------ API (PipeWireRouter)
    def start(self) -> None:
        if self._started or self._shut:
            return
        self._started = True
        self._reconcile()

    def shutdown(self) -> None:
        if self._shut:
            return
        self._shut = True
        self._timer.stop()
        self._retry.stop()
        self._stop_passthrough()
        thread, self._thread = self._thread, None
        if thread is not None:
            self._cmd_shutdown.emit()            # queued after the stop: the worker quits itself
            if not thread.wait(2000):
                thread.quit()
                if not thread.wait(1000):
                    # Destroying a running QThread aborts the process: keep it (and its worker)
                    # alive until exit, with a Qt parent (PySide deletes parentless ones at exit).
                    _STUCK_THREADS.append((thread, self._worker))
                    thread.setParent(thread.thread())
                    print("soundboard: passthrough thread did not stop; left running until exit",
                          file=sys.stderr)

    def is_sink_ready(self) -> bool:
        return self._device is not None

    def list_sources(self) -> list[MicSource]:
        """Output devices the mic copy can go to: virtual cables first."""
        return sorted(self._outputs, key=lambda s: (cable_rank(s.description) is None,
                                                     cable_rank(s.description) or 0))

    def set_target_source(self, name: str | None) -> None:
        self._target = name
        self._schedule()

    def target_source(self) -> str | None:
        return self._target

    def injected_clients(self) -> list[str]:
        return []   # unknowable: any app may record from the cable

    # ------------------------------------------------------------------ API (device specific)
    def device_id(self) -> str | None:
        return self._device

    def device_label(self) -> str | None:
        src = next((s for s in self._outputs if s.name == self._device), None)
        return src.description if src else None

    def recording_side(self) -> str | None:
        label = self.device_label()
        return recording_side_name(label) if label else None

    def list_inputs(self) -> list[MicSource]:
        """Real microphones for the passthrough (the cables' recording sides left out)."""
        return [s for s in self._inputs if not s.is_virtual]

    def passthrough_state(self) -> tuple[bool, str | None]:
        """(running, last error)."""
        return self._pt_running, self._pt_error

    # ------------------------------------------------------------------ internals
    def _schedule(self, *_args) -> None:
        if not self._shut:
            self._timer.start()

    def _refresh_lists(self) -> bool:
        try:
            outputs, inputs = self._devices.outputs(), self._devices.inputs()
        except Exception:
            traceback.print_exc()
            outputs, inputs = [], []
        changed = (outputs != self._outputs) or (inputs != self._inputs)
        self._outputs, self._inputs = outputs, inputs
        return changed

    def _resolve(self) -> str | None:
        wanted = self._library.settings.mic_source
        if wanted:
            return wanted if any(s.name == wanted for s in self._outputs) else None
        pick = pick_cable(self._outputs)
        return pick.name if pick else None

    def _reconcile(self) -> None:
        if self._shut:
            return
        try:
            if self._refresh_lists():
                self.sources_changed.emit()
            device = self._resolve()
            if device != self._device:
                self._device = device
                self._pt_error = None
                self._pt_failures = 0
                self._pt_notified = False
                self.device_changed.emit(device)
                self.sink_ready_changed.emit(device is not None)
            self._sync_passthrough()
        except Exception:
            traceback.print_exc()

    def _passthrough_target(self) -> tuple[str, str] | None:
        s = self._library.settings
        if not (self._started and s.mic_enabled and self._device and s.mic_passthrough):
            return None
        if not any(i.name == s.mic_passthrough and not i.is_virtual for i in self._inputs):
            return None
        return s.mic_passthrough, self._device

    def _sync_passthrough(self) -> None:
        target = self._passthrough_target()
        if self._retry.isActive():
            if target == self._pt_last_target:
                return                           # it failed: the retry timer restarts it (backoff)
            self._retry.stop()                   # the user chose something else, or off: act now
        if target is None:
            self._pt_last_target = None          # off ends the episode
        if target == self._pt_wanted:
            return
        self._stop_passthrough()
        if target is None:
            return
        if not self._microphone_allowed():
            return
        self._start_passthrough(target)

    def _start_passthrough(self, target: tuple[str, str]) -> None:
        if target != self._pt_last_target:       # a new choice: fresh backoff, a new toast
            self._pt_last_target = target
            self._pt_failures = 0
            self._pt_notified = False
        if self._worker is None:
            self._pt_gen += 1
            self._pt_wanted = target   # test mode: record the intent only
            self.passthrough_changed.emit()
            return
        inp = self._devices.qt_input(target[0])
        out = self._devices.qt_output(target[1])
        if inp is None or out is None:
            return
        self._pt_gen += 1
        self._pt_wanted = target
        self._cmd_start.emit(self._pt_gen, inp, out)

    def _stop_passthrough(self) -> None:
        if self._pt_wanted is None:
            return
        self._pt_wanted = None
        self._pt_gen += 1                        # what the stopped run still reports is stale
        self._pt_running = False
        if self._worker is not None:
            self._cmd_stop.emit()
        self.passthrough_changed.emit()

    def _microphone_allowed(self) -> bool:
        """macOS asks the user once (Info.plist NSMicrophoneUsageDescription); a refusal is
        reported instead of recording silence. Other systems: Qt reports granted."""
        app = QCoreApplication.instance()
        try:
            from PySide6.QtCore import QMicrophonePermission
        except ImportError:
            return True
        if app is None or not hasattr(app, "checkPermission"):
            return True
        try:
            perm = QMicrophonePermission()
            status = app.checkPermission(perm)
            st = type(status)
            if status == st.Granted:
                return True
            if status == st.Undetermined and not self._permission_asked:
                self._permission_asked = True
                app.requestPermission(perm, self, lambda *_: self._schedule())
                return False
            if status == st.Denied:
                self._set_pt_error(self._denied_text())
                return False
        except Exception:
            traceback.print_exc()
            return True
        return False

    @staticmethod
    def _denied_text() -> str:
        if sys.platform == "darwin":
            return tr("Microphone access was denied: allow it in System Settings → Privacy & "
                      "Security → Microphone")
        return tr("Microphone access was denied: allow it in Settings → Privacy & security → "
                  "Microphone")

    def _set_pt_error(self, message: str | None) -> None:
        if message != self._pt_error:
            first = message is not None and self._pt_error is None
            self._pt_error = message
            self.passthrough_changed.emit()
            if first:
                self.error.emit(message)

    def _on_pt_failed(self, gen: int, message: str) -> None:
        if gen != self._pt_gen or self._shut:
            return                               # a run already replaced or stopped
        self._pt_wanted = None                   # the retry timer starts it again
        self._pt_running = False
        # Retry every time (a device just plugged in may need a moment; a stream that died on
        # sleep/resume or a driver reset comes back), waiting longer after each failure in a row.
        # The toast is shown once per episode: again only after a stable run or a new choice.
        if self._pt_started_at and time.monotonic() - self._pt_started_at >= STABLE_S:
            self._pt_failures = 0
            self._pt_notified = False
        self._pt_started_at = 0.0
        self._pt_error = message
        self.passthrough_changed.emit()
        if not self._pt_notified:
            self._pt_notified = True
            self.error.emit(message)
        self._retry.start(min(RETRY_MIN_MS * 2 ** self._pt_failures, RETRY_MAX_MS))
        self._pt_failures = min(self._pt_failures + 1, 10)

    def _retry_passthrough(self) -> None:
        if not self._shut:
            self._sync_passthrough()

    def _on_pt_running(self, gen: int, on: bool) -> None:
        if gen != self._pt_gen:
            return
        self._pt_running = bool(on)
        if on:
            self._pt_error = None
            self._pt_started_at = time.monotonic()
        self.passthrough_changed.emit()
