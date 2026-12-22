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
* Pause (``pause_all`` / ``resume_all`` / ``toggle_pause``): the voices playing at that moment
  have their sinks ``suspend()``-ed (the position and the data queued in the server are kept)
  and ``resume()``-d later; a paused sink has no watchdog deadline, it gets a new one from the
  data left at resume. Voices started while paused play normally; a sound still being decoded
  when pausing starts at resume. Paused voices still count in ``playing_ids`` and play policies
  (restart / stop / stop others) and ``stop_all`` treat them as playing; ``paused_ids`` lists
  the sounds whose every voice is paused. With nothing playing or paused, ``toggle_pause``
  replays the last sound triggered in this session (``last_sound_id``).
* Seek (``seek`` / ``playback_position``): the position of a voice is computed from a clock kept
  by the engine (``_VoiceClock``), not read from the sinks, which live in other threads. A seek
  replaces the sound's newest voice with a new one that starts at the wanted offset, so both
  outputs jump together and none of the old audio queued in the server is heard. Seeking a
  paused voice prepares sinks that are only started by ``resume_all``.
* End of a voice: the sink goes ``IdleState`` *and* its device is at end (an Idle with data left
  is an underrun and is ignored). The sink is stopped/deleted ``DRAIN_MS`` later, because
  stopping right at Idle truncates the last few ms still queued in the server. A watchdog
  cleans up voices that never report Idle.

Volume: the effective gain of a voice on an output is ``sound.volume * output_volume`` mapped
through the cubic curve (``QtAudio.convertVolume(v, CubicVolumeScale, LinearVolumeScale)``), the
same perceptual curve PulseAudio/PipeWire and the Plasma volume applet use for their sliders
(0.8 -> -5.8 dB, 0.5 -> -18 dB). Since the cubic map is multiplicative, this equals
cubic(sound.volume) * cubic(output_volume).

Non-destructive edits (``Sound`` trim / normalize / gain / fades; the file is never modified)
are applied at decode time, so the cached PCM, ``duration_ms`` and both outputs reflect them.
Sounds without edits keep the fast ``QAudioDecoder`` path. Edited sounds are decoded by ffmpeg
(``_EditedDecodeJob``) with the chain, in this order:
``[-ss coarse] atrim,asetpts → [areverse] → [pitch/speed] → aresample=48000
→ [aformat=flt:stereo → effect → alimiter] → aformat=s16:stereo → volume=<normalize·gain>
→ [alimiter] → afade in → afade out``. Pitch and speed use ``rubberband`` (independent, good
quality; in the ffmpeg of every packaged distribution), else ``asetrate``+``atempo``. The effect
(``_effect_filters``) is mixed wet/dry by its amount inside the same ``-af`` graph and limited,
so normalize measures the final sound. Speed changes the length (trimmed / speed): its exact value
is only known after decoding, so fades and normalize then use the two-pass mode. Trimming uses ``atrim`` (sample exact; plain input
``-ss`` was ~5 ms off on AAC); for late trim starts a coarse input ``-ss`` lands
``SEEK_MARGIN_S`` earlier and ``atrim`` cuts relative to it. Fades are linear and clamped to
half the trimmed length each; the fade-out start needs that length.

ffmpeg needs ~150 ms just to start here, so ONE process is used when possible: no normalize
and the trimmed length known in advance (``trim_end_ms`` set, or the file length remembered
from an earlier decode of that file). Otherwise two: (1) trim + ``astats`` → the exact sample
peak (computed in C: a pure-Python scan costs ~20 ns/sample) and length, then (2) the trimmed
PCM is piped back through ``volume/alimiter/afade``. A single pass that assumed a wrong length
(file replaced, ...) is detected and redone in two passes. 30 s mp3: ~180 ms / ~350 ms.

Clipping: ffmpeg's ``volume`` would hard-clip, so boosts get an ``alimiter`` (lookahead 5 ms,
release 50 ms, auto-level off, latency compensated: length and timing unchanged) with its
ceiling at ``LIMITER_CEILING_DB`` (-0.5 dBFS). It is bit-transparent below the ceiling
(measured: identical samples), so it only acts on peaks that would exceed -0.5 dBFS; with a
known peak (two-pass mode) it is added only when that will happen. Normalize sets the trimmed
part's peak to ``NORMALIZE_PEAK_DB`` before ``gain_db``.

Preview (editor): ``preview(path, edits, start_ms)`` decodes with unsaved edits and plays on
the *monitor device only* (never the mic), even when the monitor is disabled in Settings,
because the user explicitly asked to hear it. Volume = monitor volume (``sound.volume`` is not
applied). Not counted in ``playing_ids``, ignores play policies; ``stop_all`` stops it too.
Rapid calls are throttled (first runs at once, the latest one wins after
``PREVIEW_THROTTLE_MS``), stale decodes are killed, and decoded PCM is reused when only
``start_ms`` changes (or when the edits equal a library sound's cached ones). Errors go to
``preview_failed`` (then ``preview_stopped``), not to ``error``. ``export_edited`` encodes the
same edited PCM (48 kHz stereo) with ffmpeg, audio only.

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

from .platform_support import IS_LINUX, ffmpeg_exe, no_window_kwargs  # noqa: E402  (no Qt import)

if IS_LINUX:   # Windows/macOS: Qt's native backend (WASAPI / CoreAudio) is the right one
    os.environ.setdefault("QT_AUDIO_BACKEND", "pulseaudio")
# The app never decodes video: skip the FFmpeg plugin's hardware-decoder probing (CUDA/VAAPI),
# which costs ~550 ms of GUI-thread time on the first QtMultimedia call on this machine.
os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", ",")
os.environ.setdefault("QT_FFMPEG_ENCODING_HW_DEVICE_TYPES", ",")

import re  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
from array import array  # noqa: E402
from collections import OrderedDict, deque  # noqa: E402

from .i18n import tr  # noqa: E402
from .config import (ECHO_DELAYS_MS, EDIT_DEFAULTS, EDIT_FIELDS, NORMALIZE_PEAK_DB,  # noqa: E402
                     SUPPORTED_VIDEO_EXTS, _edit_value, effective_edits)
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
KIND_PREVIEW = "preview"

# Edits
SEEK_MARGIN_S = 2.0            # coarse input seek lands this much before trim_start
LIMITER_CEILING_DB = -0.5      # alimiter ceiling, used only when gain would clip
SEEK_END_MARGIN_MS = 20        # seek() to the very end still plays this much, then ends
PREVIEW_THROTTLE_MS = 60       # preview(): leading call runs now, then latest-wins every 60 ms
PREVIEW_POSITION_MS = 33       # preview_position rate (~30 Hz)
PREVIEW_PCM_KEEP_MS = 60_000   # the last preview PCM is released after this long unused
EXPORT_TIMEOUT_MS = 300_000
# (QThread, worker) pairs that did not stop at shutdown: Qt aborts the process if a running
# QThread is destroyed, so they stay referenced here (and the thread gets a Qt parent) until the
# process exits.
_STUCK_THREADS: list = []

# Export: extension -> (codec args, muxer). The muxer is explicit because ffmpeg writes to
# "<dest>.part" and cannot guess the format from that name.
EXPORT_FORMATS = {
    ".mp3": (["-c:a", "libmp3lame", "-q:a", "2"], "mp3"),
    ".ogg": (["-c:a", "libvorbis", "-q:a", "5"], "ogg"),
    ".opus": (["-c:a", "libopus", "-b:a", "128k"], "opus"),
    ".wav": (["-c:a", "pcm_s16le"], "wav"),
    ".flac": (["-c:a", "flac"], "flac"),
    ".m4a": (["-c:a", "aac", "-b:a", "192k"], "ipod"),
}

_EDIT_DEFAULTS = EDIT_DEFAULTS


def normalize_edits(edits) -> dict:
    """Validated copy of an edits dict (EDIT_FIELDS; missing keys = no edit). Raises ValueError
    (translated message) for bad values, like ``Library.update_sound`` does."""
    out = dict(_EDIT_DEFAULTS)
    if edits:
        for key, value in dict(edits).items():
            if key not in _EDIT_DEFAULTS:
                continue                     # tolerate extra keys
            try:
                out[key] = _edit_value(key, value, _EDIT_DEFAULTS[key])
            except OverflowError:            # +-inf: int(round(value)) overflows
                raise ValueError(tr("Invalid value for {field}: {value}", field=key,
                                    value=repr(value))) from None
    if out["trim_end_ms"] is not None and out["trim_end_ms"] - out["trim_start_ms"] < 50:
        raise ValueError(tr("The part to keep must be at least 50 ms long"))
    return effective_edits(out)


def sound_edits(sound) -> dict:
    return effective_edits({k: getattr(sound, k) for k in EDIT_FIELDS})


def edit_key(edits: dict) -> tuple | None:
    """Hashable identity of a (normalized) edits dict; None when it changes nothing."""
    if all(edits.get(k) == v for k, v in _EDIT_DEFAULTS.items()):
        return None
    return tuple(edits.get(k) for k in EDIT_FIELDS)


def _source_key(path: str, edits: dict) -> tuple:
    return (path, edit_key(edits))


def _fmt_s(seconds: float) -> str:
    return f"{max(0.0, seconds):.6f}"


def _ms_frames(ms: int) -> int:
    return int(round(ms * SAMPLE_RATE / 1000))


def _decode_args(path: str, edits: dict, post: list[str] | None = None,
                 stats: bool = True) -> list[str]:
    """ffmpeg args: trimmed 48 kHz stereo s16 PCM on stdout, then the ``post`` filters; with
    ``stats`` the astats sample peak is logged on stderr (two-pass mode)."""
    start = edits["trim_start_ms"] / 1000.0
    end = edits["trim_end_ms"] / 1000.0 if edits["trim_end_ms"] is not None else None
    args = ["-nostdin", "-hide_banner", "-nostats", "-v", "info" if stats else "error"]
    pre = 0.0
    if start > SEEK_MARGIN_S + 1.0:
        pre = start - SEEK_MARGIN_S
        args += ["-ss", _fmt_s(pre)]
    args += ["-i", path, "-vn", "-sn", "-dn"]
    filters = []
    trim = []
    if start - pre > 0:
        trim.append(f"start={_fmt_s(start - pre)}")
    if end is not None:
        trim.append(f"end={_fmt_s(end - pre)}")
    if trim:
        filters += ["atrim=" + ":".join(trim), "asetpts=PTS-STARTPTS"]
    if edits["reverse"]:
        filters.append("areverse")
    stretch = _pitch_speed_filters(edits)
    if stretch:
        filters += [f"aresample={SAMPLE_RATE}", *stretch]
    filters.append(f"aresample={SAMPLE_RATE}")
    filters += _effect_filters(edits)
    filters.append("aformat=sample_fmts=s16:channel_layouts=stereo")
    if stats:
        filters.append("astats=measure_perchannel=none:measure_overall=Min_level+Max_level")
    filters += post or []
    return args + ["-af", ",".join(filters), "-f", "s16le", "-ar", str(SAMPLE_RATE),
                   "-ac", str(CHANNELS), "-"]


_FILTERS: set[str] | None = None
_FILTERS_LOCK = threading.Lock()


def _ffmpeg_filters() -> set[str]:
    """Names of the filters of the app's ffmpeg (``ffmpeg_exe()``: the bundled copy in the
    Windows/macOS installers, else PATH), asked once per process; empty on failure.
    The engine warms this up in a background thread, so the GUI thread rarely waits for it."""
    global _FILTERS
    with _FILTERS_LOCK:
        if _FILTERS is not None:
            return _FILTERS
        try:
            out = subprocess.run([ffmpeg_exe(), "-hide_banner", "-filters"], capture_output=True,
                                 text=True, timeout=10, stdin=subprocess.DEVNULL,
                                 **no_window_kwargs()).stdout
            _FILTERS = {parts[1] for parts in (ln.split() for ln in out.splitlines())
                        if len(parts) >= 3 and "->" in parts[2]}
        except (OSError, subprocess.SubprocessError):
            _FILTERS = set()
        return _FILTERS


def _use_rubberband() -> bool:
    """rubberband for pitch/speed, unless missing (or SOUNDBOARD_NO_RUBBERBAND=1, for tests)."""
    if os.environ.get("SOUNDBOARD_NO_RUBBERBAND", "") == "1":
        return False
    return "rubberband" in _ffmpeg_filters()


def _time_stretched(edits: dict) -> bool:
    """Pitch or speed changed: the output length is only known after decoding."""
    return edits["speed"] != 1.0 or edits["pitch_semitones"] != 0.0


def _effect_tail_frames(edits: dict) -> int:
    """Frames an effect adds after the end (the echo rings out for its longest delay)."""
    if edits["effect"] == "echo" and edits["effect_amount"] > 0:
        return _ms_frames(max(ECHO_DELAYS_MS))
    return 0


def _pitch_speed_filters(edits: dict) -> list[str]:
    """Pitch (semitones, length kept) and speed (pitch kept), on 48 kHz input."""
    st, speed = float(edits["pitch_semitones"]), float(edits["speed"])
    if st == 0.0 and speed == 1.0:
        return []
    ratio = 2.0 ** (st / 12.0)
    if _use_rubberband():
        return [f"rubberband=tempo={speed:.6f}:pitch={ratio:.6f}:pitchq=quality:channels=together"]
    out = []
    if st != 0.0:   # resampling shifts pitch and speed together; atempo then fixes the speed
        out += [f"asetrate={int(round(SAMPLE_RATE * ratio))}", f"aresample={SAMPLE_RATE}"]
    tempo = speed / ratio
    while tempo < 0.5:
        out.append("atempo=0.5")
        tempo /= 0.5
    while tempo > 2.0:
        out.append("atempo=2.0")
        tempo /= 2.0
    if abs(tempo - 1.0) > 1e-9:
        out.append(f"atempo={tempo:.6f}")
    return out


def _wet_dry(wet: str, amount: float) -> str:
    """``wet`` mixed with the untouched signal: amount 0..1 of wet (one -af graph, no new I/O)."""
    return (f"asplit=2[fxdry][fxwet];[fxwet]{wet}[fxout];[fxdry][fxout]"
            f"amix=inputs=2:weights='{1.0 - amount:.4f} {amount:.4f}':normalize=0")


def _effect_filters(edits: dict) -> list[str]:
    """The effect at its amount (1..100 %), on 48 kHz float stereo; [] for none. A limiter
    follows, so loud results are not clipped when converted back to 16 bit."""
    name, amount = edits["effect"], int(edits["effect_amount"])
    if not name or amount <= 0:
        return []
    a = amount / 100.0
    if name == "echo":
        fx = (f"aecho=in_gain=1:out_gain=1:delays={'|'.join(map(str, ECHO_DELAYS_MS))}"
              f":decays={0.6 * a:.4f}|{0.4 * a:.4f}|{0.25 * a:.4f}")
    elif name == "bass":
        fx = f"bass=gain={18.0 * a:.2f}:frequency=110:width_type=o:width=0.8"
    elif name == "telephone":
        fx = _wet_dry("highpass=f=350,highpass=f=350,lowpass=f=3200,lowpass=f=3200,"
                      "acrusher=bits=10:mode=log:aa=1:mix=0.4", a)
    elif name == "robot":
        fx = _wet_dry("afftfilt=real='hypot(re,im)':imag='0':win_size=1024:overlap=0.75", a)
    elif name == "distortion":
        fx = (f"acrusher=level_in=1:level_out=1:bits={16.0 - 12.0 * a:.2f}:mode=log:aa=0.5"
              f":samples={1.0 + 3.0 * a:.2f}:mix={a:.3f}")
    else:
        return []
    ceiling = 10 ** (LIMITER_CEILING_DB / 20.0)
    return ["aformat=sample_fmts=flt:channel_layouts=stereo", fx,
            f"alimiter=limit={ceiling:.6f}:attack=5:release=50:level=0:latency=1"]


def _expected_frames(edits: dict, source_frames: int | None) -> int | None:
    """Length of the result in 48 kHz frames, if it can be known before decoding. rubberband
    almost always gives exactly round(trimmed / speed) (measured; with pitch and speed < 1 it can
    be a few ms short: the single pass then sees the wrong length and redoes it in two passes).
    The atempo fallback is not exact (None)."""
    if _time_stretched(edits) and not _use_rubberband():
        return None
    start = _ms_frames(edits["trim_start_ms"])
    end = _ms_frames(edits["trim_end_ms"]) if edits["trim_end_ms"] is not None else None
    if source_frames is not None:
        end = source_frames if end is None else min(end, source_frames)
    if end is None:
        return None
    return int(round(max(0, end - start) / float(edits["speed"]))) + _effect_tail_frames(edits)


def _post_filters(edits: dict, frames: int | None, peak: float | None) -> tuple[list[str], dict]:
    """Filters applied after the trim (empty = nothing to do) and what they do.

    ``frames``: trimmed length (None = unknown: only allowed without fade-out; the fade-in is
    then checked against the real length afterwards). ``peak``: trimmed sample peak, 0..1 of
    full scale (None = unknown: only allowed without normalize)."""
    info = {"gain": 1.0, "limiter": False, "fade_in_s": 0.0, "fade_out_s": 0.0}
    gain = 1.0
    if edits["normalize"] and peak:
        gain = 10 ** (NORMALIZE_PEAK_DB / 20.0) / peak
    gain *= 10 ** (float(edits["gain_db"]) / 20.0)
    filters = []
    ceiling = 10 ** (LIMITER_CEILING_DB / 20.0)
    if abs(gain - 1.0) > 1e-6:
        filters.append(f"volume={gain:.6f}:precision=float")
        info["gain"] = gain
        # The limiter is bit-transparent below its ceiling (measured), so with an unknown peak
        # it is simply added whenever the sound is boosted; with a known peak only if needed.
        if gain > 1.0 and (peak is None or peak * gain > ceiling):
            filters.append(f"alimiter=limit={ceiling:.6f}:attack=5:release=50:level=0:latency=1")
            info["limiter"] = True
    half = frames / SAMPLE_RATE / 2 if frames is not None else None
    fi = edits["fade_in_ms"] / 1000.0
    fo = edits["fade_out_ms"] / 1000.0
    if half is not None:
        fi, fo = min(fi, half), min(fo, half)
    if fi > 0:
        filters.append(f"afade=t=in:st=0:d={_fmt_s(fi)}")
        info["fade_in_s"] = fi
    if fo > 0 and frames is not None:
        filters.append(f"afade=t=out:st={_fmt_s(frames / SAMPLE_RATE - fo)}:d={_fmt_s(fo)}")
        info["fade_out_s"] = fo
    return filters, info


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
            self._finish(None, tr("Audio file not found: {path}", path=self.path))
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
                    self._finish(None, tr("The sound is too long (max 15 minutes)"))
                    return
        except Exception as exc:  # never let exceptions escape into Qt
            self._finish(None, tr("Decoding error: {error}", error=exc))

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
            self._finish(None, tr("Audio file not found: {path}", path=self.path))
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
        proc.start(ffmpeg_exe(), ["-nostdin", "-v", "error", "-i", self.path, "-vn", "-sn",
                              "-f", "s16le", "-acodec", "pcm_s16le", "-ac", str(CHANNELS),
                              "-ar", str(SAMPLE_RATE), "-"])

    def _on_ffmpeg_output(self) -> None:
        if self._proc is None or self._finished:
            return
        self._chunks.append(self._proc.readAllStandardOutput())
        if self._chunks.size() > MAX_SOUND_BYTES:
            self._finish(None, tr("The sound is too long (max 15 minutes)"))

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
                self._finish(None, tr("The video has no readable audio track: {name}", name=name))
            else:
                self._finish(None, tr("Couldn't decode the audio file: {name}", name=name))

    def _on_ffmpeg_error(self) -> None:
        if self._proc is None or self._finished:
            return
        if self._proc.error() == QProcess.ProcessError.FailedToStart:
            self._finish(None, tr("Couldn't decode the audio file {name} (ffmpeg not available)",
                                  name=os.path.basename(self.path)))

    # -- common
    def _on_timeout(self) -> None:
        if not self._finished:
            self._finish(None, tr("Decoding too slow, canceled: {name}",
                                  name=os.path.basename(self.path)))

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


class _FFmpegRun(QObject):
    """One ffmpeg process: optional stdin bytes, stdout collected (or not), stderr tail kept.
    Emits ``finished(self)`` exactly once (unless cancelled)."""

    finished = Signal(object)
    STDERR_TAIL = 256 * 1024

    def __init__(self, args: list[str], stdin: QByteArray | None = None, collect: bool = True,
                 max_bytes: int = MAX_SOUND_BYTES, parent=None):
        super().__init__(parent)
        self.args = args
        self.out = QByteArray()
        self.err = bytearray()
        self.ok = False
        self.failed_to_start = False
        self.too_long = False
        self._stdin = stdin
        self._collect = collect
        self._max = max_bytes
        self._proc: QProcess | None = None
        self._done = False

    def start(self) -> None:
        proc = QProcess(self)
        self._proc = proc
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        proc.readyReadStandardOutput.connect(self._on_out)
        proc.readyReadStandardError.connect(self._on_err)
        proc.finished.connect(lambda *_: self._on_finished())
        proc.errorOccurred.connect(lambda *_: self._on_error())
        if self._stdin is not None:
            proc.started.connect(self._feed)
        proc.start(ffmpeg_exe(), self.args)

    def _feed(self) -> None:
        proc = self._proc
        if proc is None or self._done:
            return
        proc.write(self._stdin)
        self._stdin = None
        proc.closeWriteChannel()        # after the buffered data has been written

    def cancel(self) -> None:
        self._done = True
        self._stdin = None              # never written after this (_feed checks _done)
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.blockSignals(True)
            if proc.state() != QProcess.ProcessState.NotRunning:
                proc.kill()
                proc.waitForFinished(500)
        except RuntimeError:
            pass
        proc.deleteLater()

    def stderr_text(self) -> str:
        return self.err.decode("utf-8", "replace")

    def last_error_line(self) -> str:
        lines = [ln.strip() for ln in self.stderr_text().splitlines() if ln.strip()]
        return lines[-1] if lines else ""

    def _on_out(self) -> None:
        if self._proc is None or self._done:
            return
        chunk = self._proc.readAllStandardOutput()
        if not self._collect:
            return
        self.out.append(chunk)
        if self.out.size() > self._max:
            self.too_long = True
            self._finish(False)

    def _on_err(self) -> None:
        if self._proc is None or self._done:
            return
        self.err += bytes(self._proc.readAllStandardError().data())
        if len(self.err) > self.STDERR_TAIL:
            del self.err[:len(self.err) - self.STDERR_TAIL]

    def _on_finished(self) -> None:
        proc = self._proc
        if proc is None or self._done:
            return
        self._on_out()
        self._on_err()
        if self._done:
            return
        self._finish(proc.exitStatus() == QProcess.ExitStatus.NormalExit and proc.exitCode() == 0)

    def _on_error(self) -> None:
        if self._proc is None or self._done:
            return
        if self._proc.error() == QProcess.ProcessError.FailedToStart:
            self.failed_to_start = True
            self._finish(False)
        # other errors (write to a process that exited, crash) are followed by finished()

    def _finish(self, ok: bool) -> None:
        if self._done:
            return
        self.ok = ok
        self.cancel()                   # sets _done, kills if still running
        self.finished.emit(self)


_ASTATS_MIN = re.compile(r"Min level:\s*(-?[0-9.]+)")
_ASTATS_MAX = re.compile(r"Max level:\s*(-?[0-9.]+)")


def _astats_peak(stderr: str) -> float | None:
    """Sample peak (0..1 of s16 full scale) from astats' Overall Min/Max level, or None."""
    mins, maxs = _ASTATS_MIN.findall(stderr), _ASTATS_MAX.findall(stderr)
    if not mins or not maxs:
        return None
    try:
        return max(abs(float(mins[-1])), abs(float(maxs[-1]))) / 32768.0
    except ValueError:
        return None


def _pcm_peak(data: QByteArray) -> float:
    """Fallback only (astats output missing): Python scan, ~20 ns per sample."""
    a = array("h")
    a.frombytes(bytes(data.data()))
    if not a:
        return 0.0
    return max(abs(min(a)), abs(max(a))) / 32768.0


def _same_file(a: str, b: str) -> bool:
    if os.path.realpath(a) == os.path.realpath(b):
        return True
    try:
        return os.path.exists(b) and os.path.samefile(a, b)
    except OSError:
        return False


def _undecodable_message(path: str) -> str:
    name = os.path.basename(path)
    if os.path.splitext(name)[1].lower() in SUPPORTED_VIDEO_EXTS:
        return tr("The video has no readable audio track: {name}", name=name)
    return tr("Couldn't decode the audio file: {name}", name=name)


class _EditedDecodeJob(QObject):
    """Decodes ``path`` with ``edits`` applied to 48 kHz stereo s16le. Same interface as
    ``_DecodeJob``; emits ``done`` exactly once.

    ffmpeg costs ~150 ms just to start on this system (384 shared libraries), so one process
    is used whenever possible: without normalize, and when the trimmed length is known in
    advance (``trim_end_ms`` set, or ``source_frames`` = the file's length at 48 kHz, which
    the engine remembers from earlier decodes). The fade-out position needs that length.
    Otherwise (normalize: needs the peak; fade-out with unknown length) two passes run: the
    trim + astats peak, then the trimmed PCM piped through the gain/limiter/fade filters. If a
    single pass turns out to have assumed a wrong length, the job redoes it in two passes."""

    done = Signal(object)   # self

    def __init__(self, sound_id: str, path: str, edits: dict, parent=None,
                 source_frames: int | None = None):
        super().__init__(parent)
        self.sound_id = sound_id
        self.path = path
        self.edits = edits
        self.key = _source_key(path, edits)
        self.data: QByteArray | None = None
        self.error_message: str | None = None
        self.method = "ffmpeg-edit"
        self.passes: list[str] = []        # "single" / "trim" / "post" (diagnostics)
        self.peak: float | None = None
        self.info: dict = {}
        self.timings: dict = {}
        self.source_frames: int | None = None   # learned file length (48 kHz frames), if any
        self._hint = source_frames
        self._expected: int | None = None
        self._run: _FFmpegRun | None = None
        self._finished = False
        self._t0 = 0.0
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._on_timeout)

    def start(self) -> None:
        self._t0 = time.perf_counter()
        self._timeout.start(DECODE_TIMEOUT_MS)
        if not os.path.isfile(self.path):
            self._finish(None, tr("Audio file not found: {path}", path=self.path))
            return
        self._expected = _expected_frames(self.edits, self._hint)
        if not self.edits["normalize"] and (self._expected is not None
                                            or self.edits["fade_out_ms"] == 0):
            post, self.info = _post_filters(self.edits, self._expected, None)
            self.passes.append("single")
            self._launch(_decode_args(self.path, self.edits, post, stats=False), None,
                         self._on_single)
        else:
            self._start_two_pass()

    def _start_two_pass(self) -> None:
        self.passes.append("trim")
        self._launch(_decode_args(self.path, self.edits), None, self._on_pass1)

    def cancel(self) -> None:
        self._finished = True
        self._timeout.stop()
        self._teardown()

    def _launch(self, args, stdin, slot, reserve: int = 0) -> None:
        self._teardown()
        run = _FFmpegRun(args, stdin=stdin, parent=self)
        if reserve:
            run.out.reserve(reserve)
        self._run = run
        run.finished.connect(slot)
        run.start()

    def _common_failure(self, run: _FFmpegRun) -> bool:
        if run.failed_to_start:
            self._finish(None, tr("Couldn't decode the audio file {name} (ffmpeg not available)",
                                  name=os.path.basename(self.path)))
            return True
        if run.too_long:
            self._finish(None, tr("The sound is too long (max 15 minutes)"))
            return True
        return False

    def _decoded_pcm(self, run: _FFmpegRun) -> QByteArray | None:
        """Frame-aligned output of a trim decode, or None after reporting the error."""
        if self._common_failure(run):
            return None
        data = run.out
        extra = data.size() % BYTES_PER_FRAME
        if extra:
            data.chop(extra)
        tail = _effect_tail_frames(self.edits)    # an echo rings out even after no input
        if not run.ok or data.size() < BYTES_PER_FRAME * (tail + 1):
            if run.ok and self.edits["trim_start_ms"] > 0:
                self._finish(None, tr("The selected part is past the end of the file"))
            else:
                self._finish(None, _undecodable_message(self.path))
            return None
        frames = data.size() // BYTES_PER_FRAME
        end = self.edits["trim_end_ms"]
        if _time_stretched(self.edits) or _effect_tail_frames(self.edits):
            pass                            # the output length says nothing about the file's
        elif end is None or frames < _ms_frames(end - self.edits["trim_start_ms"]) - 96:
            # the clip runs to the end of the file: now its length is known
            self.source_frames = frames + _ms_frames(self.edits["trim_start_ms"])
        return data

    def _on_single(self, run: _FFmpegRun) -> None:
        if run is not self._run or self._finished:
            return
        try:
            self.timings["pass1_ms"] = (time.perf_counter() - self._t0) * 1000.0
            data = self._decoded_pcm(run)
            if data is None:
                return
            frames = data.size() // BYTES_PER_FRAME
            fi = self.edits["fade_in_ms"] / 1000.0
            wrong_length = self._expected is not None and abs(frames - self._expected) > 96
            fade_too_long = self._expected is None and fi > frames / SAMPLE_RATE / 2
            if (wrong_length and (self.edits["fade_out_ms"] or fi)) or fade_too_long:
                self._hint = None
                run.out = QByteArray()      # discarded: don't keep it during the redo
                del data
                self._start_two_pass()      # the fades assumed a wrong length: redo exactly
                return
            self._finish(data, None)
        except Exception as exc:
            traceback.print_exc()
            self._finish(None, tr("Decoding error: {error}", error=exc))

    def _on_pass1(self, run: _FFmpegRun) -> None:
        if run is not self._run or self._finished:
            return
        try:
            self.timings["pass1_ms"] = (time.perf_counter() - self._t0) * 1000.0
            data = self._decoded_pcm(run)
            if data is None:
                return
            peak = _astats_peak(run.stderr_text())
            if peak is None:
                peak = _pcm_peak(data)
            self.peak = peak
            filters, self.info = _post_filters(self.edits, data.size() // BYTES_PER_FRAME, peak)
            if not filters:
                self._finish(data, None)
                return
            self.passes.append("post")
            # Pass 1's PCM is only the stdin of pass 2 from here on (QProcess shares the buffer
            # until it is written): the finished run must not keep its own reference (it is
            # only deleted later), nor this frame. The filters keep the length, so pass 2's
            # output is reserved once instead of growing by reallocation (old + new copy).
            run.out = QByteArray()
            self._launch(["-nostdin", "-v", "error", "-f", "s16le", "-ar", str(SAMPLE_RATE),
                          "-ac", str(CHANNELS), "-i", "pipe:0", "-af", ",".join(filters),
                          "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "pipe:1"],
                         data, self._on_pass2, reserve=data.size())
            del data
        except Exception as exc:
            traceback.print_exc()
            self._finish(None, tr("Decoding error: {error}", error=exc))

    def _on_pass2(self, run: _FFmpegRun) -> None:
        if run is not self._run or self._finished:
            return
        self.timings["total_ms"] = (time.perf_counter() - self._t0) * 1000.0
        if self._common_failure(run):
            return
        data = run.out
        if not run.ok or data.size() < BYTES_PER_FRAME:
            err = run.last_error_line()
            self._finish(None, tr("Couldn't apply the audio edits: {error}", error=err) if err
                         else tr("Couldn't apply the audio edits"))
            return
        self._finish(data, None)

    def _on_timeout(self) -> None:
        if not self._finished:
            self._finish(None, tr("Decoding too slow, canceled: {name}",
                                  name=os.path.basename(self.path)))

    def _teardown(self) -> None:
        run, self._run = self._run, None
        if run is not None:
            run.cancel()
            run.deleteLater()

    def _finish(self, data: QByteArray | None, error: str | None) -> None:
        if self._finished:
            return
        self._finished = True
        self._timeout.stop()
        self.timings.setdefault("total_ms", (time.perf_counter() - self._t0) * 1000.0)
        if data is not None:
            extra = data.size() % BYTES_PER_FRAME
            if extra:
                data.chop(extra)
        self.data = data
        self.error_message = error
        self._teardown()
        self.done.emit(self)


class _ExportJob(QObject):
    """Edited PCM (given, or decoded with ``_EditedDecodeJob``) -> ffmpeg encoder -> ``part``
    -> ``os.replace(part, dest)``. Emits ``done(self)`` once; ``error`` is "" on success."""

    done = Signal(object)

    def __init__(self, path: str, edits: dict, dest: str, part: str, pcm: QByteArray | None,
                 parent=None, source_frames: int | None = None):
        super().__init__(parent)
        self.source_frames = source_frames
        self.path = path
        self.edits = edits
        self.dest = dest
        self.part = part
        self.error = ""
        self._pcm = pcm
        self._decode: _EditedDecodeJob | None = None
        self._run: _FFmpegRun | None = None
        self._finished = False
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(lambda: self._finish(tr("Export too slow, canceled")))

    def start(self) -> None:
        self._timeout.start(EXPORT_TIMEOUT_MS)
        if self._pcm is not None:
            self._encode(self._pcm)
            return
        job = _EditedDecodeJob("", self.path, self.edits, self, source_frames=self.source_frames)
        self._decode = job
        job.done.connect(self._on_decoded)
        job.start()

    def cancel(self) -> None:
        if not self._finished:
            self._finished = True
            self._teardown()
            self._remove_part()

    def _on_decoded(self, job: _EditedDecodeJob) -> None:
        if job is not self._decode or self._finished:
            return
        self._decode = None
        job.deleteLater()
        if job.data is None:
            self._finish(job.error_message or tr("Couldn't decode the audio file"))
            return
        self._encode(job.data)

    def _encode(self, pcm: QByteArray) -> None:
        self._pcm = None
        codec, muxer = EXPORT_FORMATS[os.path.splitext(self.dest)[1].lower()]
        args = ["-nostdin", "-v", "error", "-f", "s16le", "-ar", str(SAMPLE_RATE),
                "-ac", str(CHANNELS), "-i", "pipe:0", *codec, "-f", muxer, "-n", self.part]
        run = _FFmpegRun(args, stdin=pcm, collect=False, parent=self)
        self._run = run
        run.finished.connect(self._on_encoded)
        run.start()

    def _on_encoded(self, run: _FFmpegRun) -> None:
        if run is not self._run or self._finished:
            return
        self._run = None
        run.deleteLater()
        if run.failed_to_start:
            self._finish(tr("ffmpeg not available"))
            return
        if not run.ok or not os.path.isfile(self.part) or os.path.getsize(self.part) == 0:
            err = run.last_error_line()
            self._finish(tr("Export failed: {error}", error=err) if err else tr("Export failed"))
            return
        try:
            os.replace(self.part, self.dest)
        except OSError as exc:
            self._finish(tr("Couldn't save the exported file: {error}", error=exc.strerror or exc))
            return
        self._finish("")

    def _teardown(self) -> None:
        self._timeout.stop()
        if self._decode is not None:
            job, self._decode = self._decode, None
            job.cancel()
            job.deleteLater()
        if self._run is not None:
            run, self._run = self._run, None
            run.cancel()
            run.deleteLater()

    def _remove_part(self) -> None:
        try:
            if os.path.exists(self.part):
                os.remove(self.part)
        except OSError:
            pass

    def _finish(self, error: str) -> None:
        if self._finished:
            return
        self._finished = True
        self._teardown()
        if error:
            self._remove_part()
        self.error = error
        self.done.emit(self)


class _CacheEntry:
    __slots__ = ("key", "data", "size")

    def __init__(self, key: tuple, data: QByteArray):
        self.key = key              # (path, edit_key) the PCM was decoded from
        self.data = data
        self.size = data.size()


# ============================================================================ playback worker
class _LoopDevice(QIODevice):
    """Read-only sequential device over PCM bytes that wraps around while ``looping``.

    Turning ``looping`` off lets the current pass finish and then reports end of data."""

    def __init__(self, data: QByteArray, parent=None, pos: int = 0):
        super().__init__(parent)
        # Only const reads (mid) of the shared buffer: a memoryview would call the non-const
        # data(), detaching a QByteArray shared with a QBuffer/editor/QProcess and leaving
        # an earlier device's view on a block the other holder then frees.
        self._ba = data                 # keeps the shared buffer alive
        self._size = data.size()
        self._pos = pos if 0 <= pos < self._size else 0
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
            return bytes(self._ba.mid(pos, maxlen))
        if not self.looping:
            if pos >= size:
                return b""
            self._pos = size
            return bytes(self._ba.mid(pos, size - pos))
        parts = []
        remaining = maxlen
        while remaining > 0:
            take = min(remaining, size - pos)
            parts.append(bytes(self._ba.mid(pos, take)))
            remaining -= take
            pos += take
            if pos >= size:
                pos = 0
                self.passes += 1
        self._pos = pos
        return b"".join(parts)

    def writeData(self, data) -> int:
        return -1


class _SinkEntry:
    """One playing QAudioSink (one output of one voice) inside a worker."""
    __slots__ = ("vid", "kind", "sink", "io", "deadline", "duration_s", "t_request", "looping",
                 "paused", "started", "device_name")

    def __init__(self, vid: int, kind: str, sink: QAudioSink, io: QIODevice, duration_s: float,
                 t_request: float | None, looping: bool):
        self.vid = vid
        self.kind = kind
        self.sink = sink
        self.io = io
        self.duration_s = duration_s
        self.t_request = t_request
        self.looping = looping
        self.paused = False                 # suspended by pause_all: no deadline until resumed
        self.started = False                # False while paused = sink.start() not called yet
        self.device_name = ""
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
    sink_error = Signal(int, str)          # voice id, translated message
    sink_active = Signal(int, str, float)  # preview sinks only: voice id, kind, monotonic time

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
            self._start_failed(vid, kind, exc)

    def _start_failed(self, vid: int, kind: str, exc: Exception) -> None:
        """Call from an ``except`` block."""
        traceback.print_exc()
        entry = self._entries.pop((vid, kind), None)
        if entry is not None:
            self._dispose(entry.sink, entry.io)
        self.sink_error.emit(vid, tr("Playback error: {error}", error=exc))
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
        offset = int(spec.get("offset") or 0)
        if looping:
            io = _LoopDevice(data, self, offset)
        else:
            io = QBuffer(self)
            io.setData(data)                # implicit sharing: no copy
        io.open(QIODevice.OpenModeFlag.ReadOnly)
        if offset and not looping:
            io.seek(min(offset, data.size()))
        self.live_devices += 1
        io.destroyed.connect(self._on_device_destroyed)
        sink = QAudioSink(device, self._format, self)
        self.live_sinks += 1
        self.created_sinks += 1
        sink.destroyed.connect(self._on_sink_destroyed)
        sink.setBufferSize(self._buffer_bytes)
        sink.setVolume(spec["gain"])
        entry = _SinkEntry(vid, kind, sink, io, max(0, data.size() - offset) / BYTES_PER_SEC,
                           spec.get("t_request"), looping)
        self._entries[(vid, kind)] = entry
        # Zero-argument callback on purpose: PySide6 6.12 cannot convert the QAudio::State
        # argument for plain Python callables ("cannot be converted").
        sink.stateChanged.connect(self._state_callback(entry))
        entry.device_name = device.description()
        if spec.get("paused"):              # a paused voice was seeked: resume_voices starts it
            entry.paused = True
            entry.deadline = None
            return
        self._launch(entry)

    def _launch(self, entry: _SinkEntry) -> None:
        vid, kind, sink = entry.vid, entry.kind, entry.sink
        entry.started = True
        sink.start(entry.io)
        if self._entries.get((vid, kind)) is not entry:
            return                          # finished synchronously inside start()
        if sink.error() != QtAudio.Error.NoError or sink.state() == QtAudio.State.StoppedState:
            # Error first (like start_sink's except): the engine still knows the voice / preview.
            self.sink_error.emit(vid, tr("Couldn't open the audio output «{device}»",
                                         device=entry.device_name))
            self._finish(entry, drain=False)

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
    def suspend_voices(self, vids) -> None:
        """Pause: the sinks keep their position (and the data already queued in the server)."""
        vids = set(vids)
        for (vid, _), entry in self._entries.items():
            if vid in vids and not entry.paused:
                entry.paused = True
                entry.deadline = None       # a paused voice can last forever
                entry.sink.suspend()

    @Slot(object)
    def resume_voices(self, vids) -> None:
        vids = set(vids)
        now = time.monotonic()
        for (vid, _), entry in list(self._entries.items()):   # a failed start drops its entry
            if vid not in vids or not entry.paused:
                continue
            entry.paused = False
            if not entry.looping:
                entry.deadline = _SinkEntry.deadline_from(now, self._remaining_s(entry))
            if entry.started:
                entry.sink.resume()
                continue
            try:
                self._launch(entry)
            except Exception as exc:
                self._start_failed(entry.vid, entry.kind, exc)

    @Slot(object)
    def set_gains(self, gains: dict) -> None:
        for (vid, kind), entry in self._entries.items():
            gain = gains.get(vid, {}).get(kind)
            if gain is not None:
                entry.sink.setVolume(gain)

    @Slot(int, bool)
    def set_loop(self, vid: int, looping: bool) -> None:
        if looping:
            # Looping cannot be added to a voice that started without it (QBuffer), but a loop
            # turned off and on again before its last pass ended goes on looping.
            for (v, _), entry in self._entries.items():
                if v == vid and not entry.looping and isinstance(entry.io, _LoopDevice):
                    entry.io.looping = True
                    entry.looping = True
                    entry.deadline = None
            return
        for (v, _), entry in self._entries.items():
            if v != vid or not entry.looping:
                continue
            entry.looping = False
            if isinstance(entry.io, _LoopDevice):
                entry.io.looping = False    # finish the current pass, then end of data
            if not entry.paused:            # paused: resume_voices sets the deadline
                entry.deadline = _SinkEntry.deadline_from(time.monotonic(),
                                                          self._remaining_s(entry))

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
    @staticmethod
    def _remaining_s(entry: _SinkEntry) -> float:
        """Seconds of data the sink has not read yet (an upper bound for the watchdog)."""
        io = entry.io
        try:
            if isinstance(io, _LoopDevice):
                return max(0.0, (io._size - io._pos) / BYTES_PER_SEC)
            return max(0.0, io.bytesAvailable() / BYTES_PER_SEC)
        except RuntimeError:
            return entry.duration_s

    def _state_callback(self, entry: _SinkEntry):
        return lambda: self._on_state(entry)

    def _on_state(self, entry: _SinkEntry) -> None:
        try:
            if self._entries.get((entry.vid, entry.kind)) is not entry:
                return
            state = entry.sink.state()
            if state == QtAudio.State.ActiveState:
                if entry.kind == KIND_PREVIEW:
                    if entry.t_request is not None:
                        entry.t_request = None
                        self.sink_active.emit(entry.vid, entry.kind, time.monotonic())
                elif entry.t_request is not None:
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
            if entry.deadline is not None and not entry.paused and now > entry.deadline:
                self._entries.pop((entry.vid, entry.kind), None)
                self._detach(entry)
                self._dispose(entry.sink, entry.io)
                self.sink_ended.emit(entry.vid, entry.kind)

    def _on_sink_destroyed(self, *_):
        self.live_sinks -= 1

    def _on_device_destroyed(self, *_):
        self.live_devices -= 1


# ============================================================================ engine
class _VoiceClock:
    """Where a voice is, computed from the time elapsed since it started (GUI thread only).

    It runs a little ahead of what is heard (the sink's start-up and buffer, < 0.2 s)."""
    __slots__ = ("data", "size_ms", "can_loop", "looping", "_base_ms", "_t0", "_started")

    def __init__(self, data: QByteArray, offset_ms: int, looping: bool, paused: bool):
        self.data = data                    # what this voice plays (the sound may be edited since)
        self.size_ms = data.size() * 1000 // BYTES_PER_SEC
        self.can_loop = looping             # like _LoopDevice: looping can't be added later
        self.looping = looping
        self._base_ms = float(offset_ms)
        self._t0 = None if paused else time.monotonic()     # None = paused
        self._started = not paused          # False = its sinks have not read anything yet

    def position_ms(self) -> int:
        pos = self._base_ms
        if self._t0 is not None:
            pos += (time.monotonic() - self._t0) * 1000.0
        if self.looping and self.size_ms > 0:
            return int(pos % self.size_ms)
        return int(min(pos, self.size_ms))

    def pause(self) -> None:
        self._base_ms, self._t0 = float(self.position_ms()), None

    def resume(self) -> None:
        if self._t0 is None:
            self._t0 = time.monotonic()
        self._started = True

    def set_looping(self, on: bool) -> None:
        if self.can_loop and on != self.looping:
            pos = self.position_ms()        # passes already played don't count
            if not on and self._started and pos > self.size_ms - SINK_BUFFER_MS:
                pos = 0     # the sink reads ahead: it has already begun one more pass
            self._base_ms = float(pos)
            if self._t0 is not None:
                self._t0 = time.monotonic()
            self.looping = on


class _WorkerLink(QObject):
    """Per-worker command channel (queued into that worker's thread)."""
    start = Signal(int, str, object)


class AudioEngine(QObject):
    playing_changed = Signal(str, bool)   # sound_id, any voice of it playing
    paused_changed = Signal(bool)         # is_paused() changed
    pause_state_changed = Signal()        # paused_ids(), last_sound_id() or can_pause() changed
    error = Signal(str, str)              # sound_id, translated message
    # Editor preview (monitor device only, never the mic)
    preview_position = Signal(int)        # trim start + ms into the edited result, ~30 Hz while playing
    preview_stopped = Signal()            # preview ended (end of clip, stop_preview, error)
    preview_failed = Signal(str)          # translated message (followed by preview_stopped)
    export_finished = Signal(str, str)    # dest_path, error ("" = success)

    # commands to the worker thread (queued connections)
    _cmd_stop = Signal(object)
    _cmd_stop_all = Signal()
    _cmd_stop_kind = Signal(str)
    _cmd_gains = Signal(object)
    _cmd_loop = Signal(int, bool)
    _cmd_pause = Signal(object)
    _cmd_resume = Signal(object)
    _cmd_shutdown = Signal()

    def __init__(self, library, parent=None):
        super().__init__(parent)
        threading.Thread(target=_ffmpeg_filters, name="ffmpeg-filters", daemon=True).start()
        self._library = library
        self._shut_down = False

        # cache / decoding
        self._cache: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._cache_bytes = 0
        self._durations: dict[str, tuple[tuple, int]] = {}   # sound_id -> (source key, ms)
        self._failed: dict[str, tuple] = {}          # sound_id -> source key that failed (prefetch)
        self._decode_methods: dict[str, str] = {}    # sound_id -> how it was last decoded (tests)
        self._decode_passes: dict[str, list] = {}    # sound_id -> ffmpeg passes used (tests)
        # path -> ((mtime_ns, size), length in 48 kHz frames): lets edited decodes run in one
        # ffmpeg pass (the fade-out position needs the clip length up front)
        self._source_frames: dict[str, tuple[tuple, int]] = {}
        self._queue: deque[str] = deque()
        self._urgent: set[str] = set()
        self._jobs: dict[str, _DecodeJob] = {}
        self._pending: dict[str, int] = {}           # sound_id -> number of voices to start

        # voices (GUI-thread bookkeeping; the worker owns the sinks)
        self._voices: OrderedDict[int, str] = OrderedDict()   # voice id -> sound id, oldest first
        self._voice_kinds: dict[int, set[str]] = {}          # outputs still playing
        self._clocks: dict[int, _VoiceClock] = {}            # pruned by _emit_changes
        self._cancelled: set[int] = set()   # killed voice ids, shared with the workers
        self._next_vid = 1
        self._reported: set[str] = set()
        # pause_all: voices suspended where they are, and starts that were still decoding
        # (sound_id -> count, started by resume_all); voices started later play normally
        self._paused: set[int] = set()
        self._paused_pending: dict[str, int] = {}
        self._reported_paused = False
        self._reported_paused_ids: set[str] = set()
        self._last_sid: str | None = None   # last sound triggered (toggle_pause replays it)
        self._reported_last: str | None = None
        self._reported_can_pause = False
        self._known_keys: dict[str, tuple] = {s.id: self._key_of(s) for s in library.sounds}
        self._known_loop: dict[str, bool] = {s.id: s.loop for s in library.sounds}
        s = library.settings
        self._last_outputs = (s.monitor_enabled, s.mic_enabled)

        # devices
        self._media_devices = QMediaDevices(self)
        self._outputs: list[QAudioDevice] = []
        self._inject_ready: bool | None = None   # None = unknown, trust QMediaDevices
        # Output device of the "mic copy": the internal PipeWire sink on Linux; on Windows/macOS
        # the virtual cable chosen by device_router (set_mic_device).
        self._mic_device_id = INJECT_SINK_NAME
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
            self._cmd_pause.connect(worker.suspend_voices)
            self._cmd_resume.connect(worker.resume_voices)
            self._cmd_shutdown.connect(worker.shutdown)
            worker.sink_ended.connect(self._on_sink_ended)
            worker.sink_error.connect(self._on_sink_error)
            thread.start(QThread.Priority.TimeCriticalPriority)
            self._threads.append(thread)
            self._workers.append(worker)
            self._links.append(link)

        # preview / export
        self._pv_request: tuple | None = None      # (path, edits, start_ms), latest wins
        self._pv_waiting = False                   # a request arrived during the throttle window
        self._pv_job: _EditedDecodeJob | None = None
        self._pv_pcm: tuple | None = None          # (source key, QByteArray): last decoded preview
        self._pv_vid: int | None = None            # playing preview sink
        self._pv_base_ms = 0                       # original-timeline ms where playback started
        self._pv_end_ms = 0                        # original-timeline ms of the clip end
        self._pv_t0: float | None = None           # monotonic time the sink went active
        self._pv_ending_deadline: float | None = None
        self._pv_last_pos = -1
        self._pv_t_request = 0.0
        self.preview_latencies_ms: list[float] = []   # preview() -> sink active (diagnostics)
        self._pv_throttle = QTimer(self)
        self._pv_throttle.setSingleShot(True)
        self._pv_throttle.setInterval(PREVIEW_THROTTLE_MS)
        self._pv_throttle.timeout.connect(self._on_pv_throttle)
        self._pv_release = QTimer(self)
        self._pv_release.setSingleShot(True)
        self._pv_release.setInterval(PREVIEW_PCM_KEEP_MS)
        self._pv_release.timeout.connect(self._on_pv_release)
        self._pv_timer = QTimer(self)
        self._pv_timer.setInterval(PREVIEW_POSITION_MS)
        self._pv_timer.timeout.connect(self._on_pv_tick)
        self._exports: dict[str, _ExportJob] = {}  # dest -> job
        for worker in self._workers:
            worker.sink_active.connect(self._on_sink_active)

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
            if self._library.get(sound_id) is not None:
                self._last_sid = sound_id
            self._trigger(sound_id)
        except Exception as exc:
            traceback.print_exc()
            self.error.emit(sound_id, tr("Internal error during playback: {error}", error=exc))
        finally:
            self._emit_changes()

    def stop(self, sound_id: str) -> None:
        try:
            self._drop_pending(sound_id)
            self._kill_voices(sound_id)
        finally:
            self._emit_changes()

    def stop_all(self) -> None:
        try:
            self.stop_preview()
            self._pending.clear()
            self._paused_pending.clear()
            if self._voices:
                self._cancel(list(self._voices))
                self._voices.clear()
                self._voice_kinds.clear()
                self._cmd_stop_all.emit()
        finally:
            self._emit_changes()

    def pause_all(self) -> None:
        """Suspend every playing sound where it is (the editor preview is not affected).
        Sounds still being decoded start only at resume_all; sounds triggered while paused
        play normally. Nothing playing: no-op (is_paused stays False)."""
        try:
            vids = [v for v in self._voices if v not in self._paused]
            if vids:
                self._paused.update(vids)
                for v in vids:
                    self._clocks[v].pause()
                self._cmd_pause.emit(vids)
            for sid, count in self._pending.items():
                self._paused_pending[sid] = min(self._paused_pending.get(sid, 0) + count,
                                                MAX_PENDING_PER_SOUND)
            self._pending.clear()
        finally:
            self._emit_changes()

    def resume_all(self) -> None:
        try:
            vids = [v for v in self._paused if v in self._voices]
            self._paused.clear()
            if vids:
                for v in vids:
                    self._clocks[v].resume()
                self._cmd_resume.emit(vids)
            waiting, self._paused_pending = self._paused_pending, {}
            for sid, count in waiting.items():
                sound = self._library.get(sid)
                if sound is None:
                    continue
                key = self._key_of(sound)
                if self._failed.get(sid) == key:
                    continue                # decode failed while paused (already reported)
                entry = self._cache_get(sid, key)
                if entry is None:           # still decoding (or invalidated): start when done
                    self._pending[sid] = min(self._pending.get(sid, 0) + count,
                                             MAX_PENDING_PER_SOUND)
                    self._request_decode(sid, urgent=True)
                    continue
                if self._library.effective_play_mode(sid) == "restart":
                    self._kill_voices(sid)
                for _ in range(count):
                    self._start_voice(sound, entry.data)
        except Exception:
            traceback.print_exc()
        finally:
            self._emit_changes()

    def toggle_pause(self) -> None:
        """Resume if paused, else pause what plays; with nothing playing, replay the last sound
        (the toolbar button, the tray entry and the global shortcut all call this)."""
        if self.is_paused():
            self.resume_all()
        elif self.can_pause():
            self.pause_all()
        else:
            last = self.last_sound_id()
            if last is not None:
                self.trigger(last)

    def _newest_voice(self, sound_id: str) -> int | None:
        return next((v for v in reversed(self._voices) if self._voices[v] == sound_id), None)

    def playback_position(self, sound_id: str) -> tuple[int, int] | None:
        """(position, length) in ms of the sound's newest voice, also while it is paused; None
        when the sound isn't playing. The length is the one of the audio being played, which
        differs from ``duration_ms`` if the sound was edited meanwhile."""
        vid = self._newest_voice(sound_id)
        if vid is None:
            return None
        clock = self._clocks[vid]
        return clock.position_ms(), clock.size_ms

    def seek(self, sound_id: str, position_ms: int) -> None:
        """Move the sound's newest voice to ``position_ms``, on every output. Other sounds, and
        older overlapping voices of this one, are untouched; a paused voice stays paused.
        No-op when the sound isn't playing."""
        if self._shut_down:
            return
        try:
            vid = self._newest_voice(sound_id)
            sound = self._library.get(sound_id)
            if vid is None or sound is None:
                return
            clock = self._clocks[vid]
            pos = max(0, min(int(position_ms), clock.size_ms - SEEK_END_MARGIN_MS))
            if not self._resolve_outputs(sound):
                return                      # the device just vanished: leave the voice alone
            # A new voice, not a new position for the old one: see the module docstring.
            self._kill_vids([vid])
            self._start_voice(sound, clock.data, offset_ms=pos, looping=clock.looping,
                              paused=vid in self._paused)
        except Exception:
            traceback.print_exc()
        finally:
            self._emit_changes()

    def is_paused(self) -> bool:
        return bool(self._paused or self._paused_pending)

    def can_pause(self) -> bool:
        """Something plays or is about to (decoding): toggle_pause would pause, not replay."""
        return bool(self._voices or self._pending)

    def paused_ids(self) -> set[str]:
        """Sounds whose every voice is paused (a sound with a voice started after the pause
        counts as playing)."""
        paused, playing = set(), set()
        for vid, sid in self._voices.items():
            (paused if vid in self._paused else playing).add(sid)
        return paused - playing

    def last_sound_id(self) -> str | None:
        """The last sound triggered in this session, if it still exists."""
        sid = self._last_sid
        return sid if sid is not None and self._library.get(sid) is not None else None

    def is_playing(self, sound_id: str) -> bool:
        return sound_id in self._voices.values()

    def playing_ids(self) -> set[str]:
        return set(self._voices.values())

    def duration_ms(self, sound_id: str) -> int | None:
        sound = self._library.get(sound_id)
        known = self._durations.get(sound_id)
        if sound is None or known is None or known[0] != self._key_of(sound):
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

    def set_mic_device(self, device_id: str | None) -> None:
        """Windows/macOS (connect ``DeviceRouter.device_changed`` here): the output device the
        "mic copy" of every voice is played into, i.e. the virtual cable; None = there is
        none, so no mic copy is played (never the default output: that would be the user's
        headphones or speakers)."""
        try:
            changed = device_id != self._mic_device_id or self._inject_ready is not bool(device_id)
            if device_id:
                if changed:
                    self._drop_kind(KIND_MIC)   # running mic copies stay on the old device otherwise
                self._mic_device_id = device_id
                self._inject_ready = True
                self._refresh_devices()
            else:
                self._inject_ready = False
                self._drop_kind(KIND_MIC)
        except Exception:
            traceback.print_exc()
        finally:
            self._emit_changes()

    # ================================================================ editor: preview / export
    def preview(self, path: str, edits: dict, start_ms: int = 0) -> None:
        """Play ``path`` with the (unsaved) ``edits`` on the monitor device, from ``start_ms`` of
        the EDITED timeline. Replaces any running preview. Never goes to the mic; plays even
        when the monitor is disabled; volume = monitor volume. Calls in quick succession
        (dragging a handle) are throttled: the first runs at once, then only the latest one."""
        if self._shut_down:
            return
        try:
            if not isinstance(path, str) or not path:
                raise ValueError(tr("Invalid audio file path"))
            req = (os.path.abspath(os.path.expanduser(path)), normalize_edits(edits),
                   max(0, int(start_ms or 0)))
        except (ValueError, TypeError, OverflowError) as exc:
            self._pv_fail(str(exc))
            return
        try:
            self._pv_kill_sink()             # the new request replaces what is playing
            self._pv_request = req
            self._pv_t_request = time.perf_counter()
            if self._pv_throttle.isActive():
                self._pv_waiting = True      # latest wins, runs when the burst pauses
                self._pv_throttle.start()
            else:
                self._pv_waiting = False
                self._pv_throttle.start()
                self._pv_execute()
        except Exception as exc:
            traceback.print_exc()
            self._pv_fail(tr("Internal error during the preview: {error}", error=exc))

    def stop_preview(self) -> None:
        active = (self._pv_request is not None or self._pv_vid is not None
                  or self._pv_job is not None)
        self._pv_request = None
        self._pv_waiting = False
        self._pv_throttle.stop()
        self._pv_cancel_job()
        self._pv_kill_sink()
        if active:
            self.preview_stopped.emit()

    def is_previewing(self) -> bool:
        """A preview is decoding or playing."""
        return self._pv_request is not None

    def export_edited(self, path: str, edits: dict, dest_path: str) -> None:
        """Encode ``path`` with ``edits`` to ``dest_path`` (format from its extension, audio
        only). Async: ``export_finished(dest_path, error)`` is always emitted later. Writes
        ``dest.part`` then renames it over ``dest_path`` (overwrite = the caller already
        confirmed it); refuses to write over the source file."""
        reported = dest_path if isinstance(dest_path, str) else str(dest_path)

        def fail(message: str) -> None:
            QTimer.singleShot(0, self, lambda: self.export_finished.emit(reported, message))

        try:
            if self._shut_down:
                fail(tr("The app is closing"))
                return
            ed = normalize_edits(edits)
            if not isinstance(path, str) or not path or not reported:
                raise ValueError(tr("Invalid path"))
            src = os.path.abspath(os.path.expanduser(path))
            dest = os.path.abspath(os.path.expanduser(reported))
            ext = os.path.splitext(dest)[1].lower()
            if ext not in EXPORT_FORMATS:
                raise ValueError(tr("Unsupported export format: {ext} (use mp3, ogg, opus, wav, flac or m4a)",
                                    ext=ext or tr("(no extension)")))
            if not os.path.isfile(src):
                raise ValueError(tr("Audio file not found: {path}", path=src))
            if _same_file(src, dest):
                raise ValueError(tr("You can't export over the original file: choose another name"))
            if os.path.isdir(dest):
                raise ValueError(tr("The destination is a folder: {path}", path=dest))
            if not os.path.isdir(os.path.dirname(dest)):
                raise ValueError(tr("The destination folder doesn't exist: {path}",
                                    path=os.path.dirname(dest)))
            if dest in self._exports:
                raise ValueError(tr("An export to this file is already in progress"))
            part = self._part_path(dest)
        except (ValueError, TypeError) as exc:     # TypeError: edits is not a dict
            fail(str(exc))
            return
        try:
            pcm = self._pcm_for_key(_source_key(src, ed))
            job = _ExportJob(src, ed, dest, part, pcm, self,
                             source_frames=self._known_source_frames(src))
            job.reported_dest = reported
            self._exports[dest] = job
            job.done.connect(self._on_export_done)
            job.start()
        except Exception as exc:
            traceback.print_exc()
            self._exports.pop(dest, None)
            fail(tr("Internal error during export: {error}", error=exc))

    def shutdown(self) -> None:
        if self._shut_down:
            return
        self._shut_down = True
        try:
            self._pv_throttle.stop()
            self._pv_timer.stop()
            self._pv_release.stop()
            self._pv_request = None
            if self._pv_job is not None:
                self._pv_job.cancel()
                self._pv_job.deleteLater()
                self._pv_job = None
            self._pv_vid = None
            self._pv_pcm = None
            for job in list(self._exports.values()):
                job.cancel()            # removes its .part file
                job.deleteLater()
            self._exports.clear()
            for job in list(self._jobs.values()):
                job.cancel()
                job.deleteLater()
            self._jobs.clear()
            self._queue.clear()
            self._pending.clear()
            self._paused_pending.clear()
            self._voices.clear()
            self._voice_kinds.clear()
            self._emit_changes()
            self._cmd_shutdown.emit()
            for thread, worker in zip(self._threads, self._workers):
                if not thread.wait(3000):
                    thread.quit()
                    if not thread.wait(1000):
                        # Destroying a running QThread aborts the process: keep it (and the
                        # worker living in it) alive until the process exits. A Qt parent too:
                        # at exit PySide deletes every QObject still owned by Python.
                        _STUCK_THREADS.append((thread, worker))
                        thread.setParent(thread.thread())
                        print(f"soundboard: audio thread {thread.objectName()} did not stop; "
                              "left running until exit", file=sys.stderr)
            self._cache.clear()
            self._cache_bytes = 0
        except Exception:
            traceback.print_exc()

    # ================================================================ preview internals
    def _preview_gain(self) -> float:
        return perceptual_gain(self._library.settings.monitor_volume)

    def _pcm_for_key(self, key: tuple) -> QByteArray | None:
        """Already decoded PCM for (path, edits): last preview, or a library sound's cache."""
        if self._pv_pcm is not None and self._pv_pcm[0] == key:
            return self._pv_pcm[1]
        for entry in self._cache.values():
            if entry.key == key:
                return entry.data
        return None

    def _on_pv_throttle(self) -> None:
        if self._pv_waiting:
            self._pv_waiting = False
            try:
                self._pv_execute()
            except Exception as exc:
                traceback.print_exc()
                self._pv_fail(tr("Internal error during the preview: {error}", error=exc))

    def _on_pv_release(self) -> None:
        if self._pv_request is None:
            self._pv_pcm = None

    def _pv_execute(self) -> None:
        req = self._pv_request
        if req is None or self._shut_down:
            return
        self._pv_release.start()           # keep the preview PCM while the editor is in use
        path, ed, start = req
        key = _source_key(path, ed)
        data = self._pcm_for_key(key)
        if data is not None:
            self._pv_cancel_job()
            self._pv_play(data, ed, start)
            return
        if self._pv_job is not None and self._pv_job.key == key:
            return                           # already decoding this: it plays the latest start
        self._pv_cancel_job()                # stale decode
        if not os.path.isfile(path):
            self._pv_fail(tr("Audio file not found: {path}", path=path))
            return
        job = _EditedDecodeJob("", path, ed, self, source_frames=self._known_source_frames(path))
        self._pv_job = job
        job.done.connect(self._on_pv_decoded)
        job.start()

    def _pv_cancel_job(self) -> None:
        job, self._pv_job = self._pv_job, None
        if job is not None:
            job.cancel()
            job.deleteLater()

    def _on_pv_decoded(self, job: _EditedDecodeJob) -> None:
        job.deleteLater()
        if job is not self._pv_job:
            return
        self._pv_job = None
        self._learn_source_frames(job)
        try:
            if job.data is None:
                self._pv_fail(job.error_message or tr("Couldn't decode the audio file"))
                return
            self._pv_pcm = (job.key, job.data)
            req = self._pv_request
            if req is None:
                return
            if _source_key(req[0], req[1]) != job.key:
                self._pv_execute()
                return
            self._pv_play(job.data, req[1], req[2])
        except Exception as exc:
            traceback.print_exc()
            self._pv_fail(tr("Internal error during the preview: {error}", error=exc))

    def _pv_play(self, data: QByteArray, ed: dict, start_ms: int) -> None:
        frames = data.size() // BYTES_PER_FRAME
        trim0 = ed["trim_start_ms"]
        end_ms = trim0 + frames * 1000 // SAMPLE_RATE
        start_frame = min(frames, int(round(start_ms * SAMPLE_RATE / 1000)))
        self._pv_kill_sink()
        if frames - start_frame < SAMPLE_RATE // 100:      # < 10 ms left: nothing to play
            self._pv_request = None
            self._pv_last_pos = -1
            self._emit_pv_position(end_ms)
            self.preview_stopped.emit()
            return
        device = self._monitor_device()     # even if monitor_enabled is False (explicit request)
        if device is None:
            self._pv_fail(tr("No audio output device available"))
            return
        vid = self._next_vid
        self._next_vid += 1
        self._pv_vid = vid
        self._pv_base_ms = trim0 + start_frame * 1000 // SAMPLE_RATE
        self._pv_end_ms = end_ms
        self._pv_t0 = None
        self._pv_ending_deadline = None
        self._pv_last_pos = -1
        link = self._links[self._rr % len(self._links)]
        self._rr += 1
        link.start.emit(vid, KIND_PREVIEW, {"data": data, "device": device,
                                            "gain": self._preview_gain(), "loop": False,
                                            "offset": start_frame * BYTES_PER_FRAME,
                                            "t_request": time.perf_counter()})
        self._emit_pv_position(self._pv_base_ms)
        self._pv_timer.start()

    def _pv_kill_sink(self) -> None:
        """Stop the playing preview sink without reporting (replace / stop)."""
        vid, self._pv_vid = self._pv_vid, None
        self._pv_timer.stop()
        self._pv_t0 = None
        self._pv_ending_deadline = None
        if vid is not None:
            self._cancel([vid])
            self._cmd_stop.emit([vid])

    def _on_sink_active(self, vid: int, kind: str, t: float) -> None:
        if vid != self._pv_vid or self._pv_t0 is not None:
            return
        self._pv_t0 = t
        self.preview_latencies_ms.append((time.perf_counter() - self._pv_t_request) * 1000.0)
        del self.preview_latencies_ms[:-100]

    def _pv_position_now(self, now: float) -> int:
        if self._pv_t0 is None:
            return self._pv_base_ms
        return min(self._pv_end_ms, self._pv_base_ms + int((now - self._pv_t0) * 1000.0))

    def _emit_pv_position(self, pos: int) -> None:
        pos = max(int(pos), self._pv_last_pos)    # never goes backwards within one playback
        self._pv_last_pos = pos
        self.preview_position.emit(pos)

    def _on_pv_tick(self) -> None:
        try:
            if self._pv_vid is None and self._pv_ending_deadline is None:
                self._pv_timer.stop()
                return
            now = time.monotonic()
            pos = self._pv_position_now(now)
            self._emit_pv_position(pos)
            if self._pv_ending_deadline is not None and (pos >= self._pv_end_ms
                                                         or now >= self._pv_ending_deadline):
                self._pv_finish_natural()
        except Exception:
            traceback.print_exc()

    def _pv_natural_end(self) -> None:
        """The sink consumed all data; the audible end follows by the output latency, so the
        playhead keeps moving until the clip end (bounded) before preview_stopped."""
        self._pv_vid = None
        if self._pv_t0 is None:
            self._pv_finish_natural()
            return
        self._pv_ending_deadline = time.monotonic() + (DRAIN_MS + 200) / 1000.0
        if not self._pv_timer.isActive():
            self._pv_timer.start()

    def _pv_finish_natural(self) -> None:
        self._pv_timer.stop()
        self._pv_ending_deadline = None
        self._pv_t0 = None
        self._emit_pv_position(self._pv_end_ms)
        self._pv_request = None
        self.preview_stopped.emit()

    def _pv_fail(self, message: str) -> None:
        self._pv_request = None
        self._pv_waiting = False
        self._pv_throttle.stop()
        self._pv_cancel_job()
        self._pv_kill_sink()
        self.preview_failed.emit(message)      # the editor shows it (not engine.error: no toast)
        self.preview_stopped.emit()

    # ================================================================ export internals
    def _part_path(self, dest: str) -> str:
        taken = {job.part for job in self._exports.values()}
        cand = dest + ".part"
        n = 1
        while os.path.lexists(cand) or cand in taken:
            cand = f"{dest}.{n}.part"
            n += 1
        return cand

    def _on_export_done(self, job: _ExportJob) -> None:
        job.deleteLater()
        if self._exports.get(job.dest) is job:
            del self._exports[job.dest]
        self.export_finished.emit(getattr(job, "reported_dest", job.dest), job.error)

    # ================================================================ triggering
    def _trigger(self, sid: str) -> None:
        sound = self._library.get(sid)
        if sound is None:
            return
        mode = self._library.effective_play_mode(sid)
        stop_others = self._library.effective_stop_others(sid)
        active = self.is_playing(sid) or sid in self._pending or sid in self._paused_pending

        if mode == "stop" and active:
            self._drop_pending(sid)
            self._kill_voices(sid)
            return
        if stop_others:
            for other in (self.playing_ids() | set(self._pending)
                          | set(self._paused_pending)) - {sid}:
                self._drop_pending(other)
                self._kill_voices(other)
        if mode == "restart":
            self._paused_pending.pop(sid, None)   # the new start replaces it

        entry = self._cache_get(sid, self._key_of(sound))
        if entry is None:
            if not os.path.isfile(sound.path):
                self._pending.pop(sid, None)
                self.error.emit(sid, tr("Audio file not found: {path}", path=sound.path))
                return
            if mode == "overlap":
                self._pending[sid] = min(self._pending.get(sid, 0) + 1, MAX_PENDING_PER_SOUND)
            else:
                self._pending[sid] = 1
            self._request_decode(sid, urgent=True)
            return

        if mode == "restart":
            self._kill_voices(sid)
        self._start_voice(sound, entry.data)

    def _start_voice(self, sound, data: QByteArray, offset_ms: int = 0,
                     looping: bool | None = None, paused: bool = False) -> bool:
        looping = sound.loop if looping is None else looping
        outputs = self._resolve_outputs(sound)
        if not outputs:
            s = self._library.settings
            if not s.monitor_enabled and not s.mic_enabled:
                self.error.emit(sound.id, tr("No active output: turn on listening or the microphone"))
            elif not s.monitor_enabled:
                self.error.emit(sound.id, tr("The internal microphone device isn't available"))
            else:
                self.error.emit(sound.id, tr("No audio output device available"))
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
        self._clocks[vid] = _VoiceClock(data, offset_ms, looping, paused)
        if paused:
            self._paused.add(vid)
        offset = _ms_frames(offset_ms) * BYTES_PER_FRAME
        t_request = time.perf_counter()
        for kind, device, gain in outputs:
            link = self._links[self._rr % len(self._links)]
            self._rr += 1
            link.start.emit(vid, kind, {"data": data, "device": device, "gain": gain,
                                        "loop": looping, "offset": offset, "paused": paused,
                                        "t_request": t_request})
        return True

    def _cancel(self, vids) -> None:
        self._cancelled.update(vids)
        if len(self._cancelled) > 4096:     # ids are monotonic: forget very old ones
            floor = self._next_vid - 2048
            self._cancelled.difference_update([v for v in list(self._cancelled) if v < floor])

    def _drop_pending(self, sid: str) -> None:
        self._pending.pop(sid, None)
        self._paused_pending.pop(sid, None)

    def _kill_voices(self, sid: str) -> None:
        self._kill_vids([v for v, s in self._voices.items() if s == sid])

    def _kill_vids(self, vids: list[int]) -> None:
        if not vids:
            return
        for v in vids:
            del self._voices[v]
            self._voice_kinds.pop(v, None)
        self._cancel(vids)
        self._cmd_stop.emit(vids)

    def _emit_changes(self) -> None:
        self._paused.intersection_update(self._voices)   # paused voices that ended / were killed
        for vid in [v for v in self._clocks if v not in self._voices]:
            del self._clocks[vid]
        current = set(self._voices.values())
        started = current - self._reported
        ended = self._reported - current
        self._reported = current
        for sid in ended:
            self.playing_changed.emit(sid, False)
        for sid in started:
            self.playing_changed.emit(sid, True)
        paused = self.is_paused()
        if paused != self._reported_paused:
            self._reported_paused = paused
            self.paused_changed.emit(paused)
        paused_ids, last, can_pause = self.paused_ids(), self.last_sound_id(), self.can_pause()
        if (paused_ids, last, can_pause) != (self._reported_paused_ids, self._reported_last,
                                             self._reported_can_pause):
            self._reported_paused_ids, self._reported_last = paused_ids, last
            self._reported_can_pause = can_pause
            self.pause_state_changed.emit()

    def _on_sink_ended(self, vid: int, kind: str) -> None:
        if kind == KIND_PREVIEW:
            if vid == self._pv_vid:
                self._pv_natural_end()
            return
        kinds = self._voice_kinds.get(vid)
        if kinds is None:
            return
        kinds.discard(kind)
        if not kinds:
            del self._voice_kinds[vid]
            self._voices.pop(vid, None)
            self._emit_changes()

    def _on_sink_error(self, vid: int, message: str) -> None:
        if vid == self._pv_vid:
            self._pv_fail(message)
            return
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
        wanted = self._mic_device_id
        for dev in self._outputs:
            if _device_id(dev) == wanted:
                return dev
        if wanted == INJECT_SINK_NAME:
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
        gains = {}
        if self._pv_vid is not None:
            gains[self._pv_vid] = {KIND_PREVIEW: self._preview_gain()}
        if not self._voices and not gains:
            return
        per_sound = {}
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
            for sid in list(self._known_keys):
                sound = sounds.get(sid)
                # path or any edit field changed: drop the PCM and re-decode (running voices
                # keep their own reference to the old audio and finish with it)
                if sound is None or self._key_of(sound) != self._known_keys[sid]:
                    self._invalidate(sid)
                    if sound is None:
                        self._drop_pending(sid)
                        self._kill_voices(sid)
            for sid, sound in sounds.items():
                if sid in self._known_loop and self._known_loop[sid] != sound.loop:
                    # off: the voice ends after its current pass; on again before that pass
                    # ended: it keeps looping (voices started without loop are left alone)
                    for vid, vsid in self._voices.items():
                        if vsid == sid:
                            self._clocks[vid].set_looping(sound.loop)
                            self._cmd_loop.emit(vid, sound.loop)
            self._known_keys = {sid: self._key_of(s) for sid, s in sounds.items()}
            self._known_loop = {sid: s.loop for sid, s in sounds.items()}
            self._push_gains()
            self._schedule_prefetch()
        except Exception:
            traceback.print_exc()
        finally:
            self._emit_changes()

    # ================================================================ cache / decoding
    @staticmethod
    def _file_sig(path: str) -> tuple | None:
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _known_source_frames(self, path: str) -> int | None:
        known = self._source_frames.get(path)
        if known is None or known[0] != self._file_sig(path):
            return None
        return known[1]

    def _learn_source_frames(self, job) -> None:
        if job.data is None:
            return
        if isinstance(job, _DecodeJob):
            frames = job.data.size() // BYTES_PER_FRAME
        else:
            frames = getattr(job, "source_frames", None)
        sig = self._file_sig(job.path)
        if frames and sig is not None:
            self._source_frames[job.path] = (sig, frames)
            if len(self._source_frames) > 2000:
                self._source_frames.pop(next(iter(self._source_frames)))

    @staticmethod
    def _key_of(sound) -> tuple:
        return _source_key(sound.path, sound_edits(sound))

    def _cache_get(self, sid: str, key: tuple) -> _CacheEntry | None:
        entry = self._cache.get(sid)
        if entry is None:
            return None
        if entry.key != key:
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
                    or self._failed.get(sound.id) == self._key_of(sound)):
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
            key = self._key_of(sound)
            if sid in self._cache and self._cache[sid].key == key:
                continue
            if sid not in self._urgent:
                if self._failed.get(sid) == key:
                    continue
                if self._cache_bytes >= CACHE_LIMIT_BYTES * PREFETCH_FILL_RATIO:
                    continue   # keep the cache for what is actually played
            if key[1] is None:
                job = _DecodeJob(sid, sound.path, self)       # fast path, no edits
            else:
                job = _EditedDecodeJob(sid, sound.path, sound_edits(sound), self,
                                       source_frames=self._known_source_frames(sound.path))
            job.key = key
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
            self._drop_pending(sid)
            return
        if self._key_of(sound) != job.key:      # path/edits changed while decoding
            if sid in self._pending:
                self._request_decode(sid, urgent=True)
            return
        self._decode_methods[sid] = job.method
        self._decode_passes[sid] = list(getattr(job, "passes", ["QAudioDecoder"]))
        self._learn_source_frames(job)
        if job.data is None:
            self._failed[sid] = job.key
            count = self._pending.pop(sid, 0) + self._paused_pending.pop(sid, 0)
            if urgent or count:
                self.error.emit(sid, job.error_message or tr("Couldn't decode the audio file"))
            return
        entry = _CacheEntry(job.key, job.data)
        self._durations[sid] = (job.key, int(entry.size * 1000 // BYTES_PER_SEC))
        self._cache_put(sid, entry)
        count = self._pending.pop(sid, 0)
        if count:
            if self._library.effective_play_mode(sid) == "restart":
                self._kill_voices(sid)
            for _ in range(count):
                self._start_voice(sound, entry.data)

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
                "jobs": len(self._jobs), "pending": dict(self._pending),
                "decode_methods": dict(self._decode_methods),
                "decode_passes": dict(self._decode_passes),
                "preview_sinks": sum(1 for w in ws for k in w._entries if k[1] == KIND_PREVIEW),
                "preview_job": self._pv_job is not None, "exports": len(self._exports)}

    def _debug_latencies(self) -> list[float]:
        out = []
        for w in self._workers:
            out.extend(w.latencies_ms)
        return out
