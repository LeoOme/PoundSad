"""Waveform peaks for the audio editor.

``WaveformLoader.load(path)`` decodes the ORIGINAL file (no edits) with ffmpeg in a
``QProcess`` to mono s16 at ``WAVEFORM_RATE`` and reduces it to exactly ``WAVEFORM_BUCKETS``
(min, max) pairs in -1..1, emitted with ``ready(peaks, duration_ms)``.

It never blocks the GUI: samples are reduced *while* ffmpeg decodes, at most
``SLICE_BYTES`` per event-loop turn, into fine buckets of ``FINE`` samples (``min``/``max`` over
strided ``array`` slices run in C); at the end the fine buckets are merged into the output
buckets, or for short files the output buckets are computed directly from the samples.
A pure-Python scan costs ~20 ns per sample, so the reduction of a 10-minute file (4.8 M
samples at 8 kHz) is ~0.2 s of CPU, spread over the ~0.4 s ffmpeg needs to decode it.

8 kHz is enough for a display: content above 4 kHz is filtered out by the resampler, so very
bright transients draw slightly smaller than their true peak.
"""

from __future__ import annotations

import os
from array import array

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from .i18n import tr
from .platform_support import ffmpeg_exe

WAVEFORM_BUCKETS = 2000
WAVEFORM_RATE = 8000
FINE = 32                    # samples per fine bucket (4 ms at 8 kHz)
SLICE_BYTES = 64 * 1024      # max bytes reduced per event-loop turn
TIMEOUT_MS = 120_000
MAX_SAMPLES = WAVEFORM_RATE * 60 * 60 * 3   # 3 hours: refuse absurd inputs

_VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".m4v", ".flv", ".wmv", ".3gp", ".ts", ".mts",
               ".m2ts", ".mpg", ".mpeg", ".ogv", ".webm"}


def _buckets_from_samples(a: array, count: int) -> list[tuple[float, float]]:
    n = len(a)
    out = []
    if n == 0:
        return out
    if n < count:                       # very short: one sample per bucket, repeated
        for i in range(count):
            v = a[i * n // count] / 32768.0
            out.append((v, v))
        return out
    for i in range(count):
        seg = a[i * n // count:(i + 1) * n // count]
        out.append((min(seg) / 32768.0, max(seg) / 32768.0))
    return out


def _merge_fine(mins: array, maxs: array, count: int) -> list[tuple[float, float]]:
    f = len(mins)
    out = []
    for i in range(count):
        lo = i * f // count
        hi = max(lo + 1, (i + 1) * f // count)
        out.append((min(mins[lo:hi]) / 32768.0, max(maxs[lo:hi]) / 32768.0))
    return out


class WaveformLoader(QObject):
    """Async waveform peaks of one file at a time. ``load()`` replaces a running load;
    ``cancel()`` stops it. After ``cancel()`` (or a newer ``load()``) no signal of the old
    load is emitted."""

    ready = Signal(object, int)     # peaks: list[(min, max)] in -1..1, duration_ms
    failed = Signal(str)            # translated message

    def __init__(self, parent=None, buckets: int = WAVEFORM_BUCKETS):
        super().__init__(parent)
        self._buckets = max(1, int(buckets))
        self._proc: QProcess | None = None
        self._path = ""
        self._pending = bytearray()     # bytes received, not yet reduced
        self._samples = array("h")      # samples, kept only while the file looks short
        self._n = 0                     # total samples received
        self._carry = array("h")        # tail shorter than FINE, waiting for more samples
        self._mins = array("h")
        self._maxs = array("h")
        self._stderr = bytearray()
        self._proc_done = False
        self._exit_ok = False
        self._active = False
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._on_timeout)
        self._step = QTimer(self)
        self._step.setSingleShot(True)
        self._step.setInterval(0)
        self._step.timeout.connect(self._reduce_some)

    # ------------------------------------------------------------------ API
    def load(self, path: str) -> None:
        self.cancel()
        self._path = path if isinstance(path, str) else ""
        self._active = True
        self._timeout.start(TIMEOUT_MS)
        if not self._path or not os.path.isfile(self._path):
            QTimer.singleShot(0, self, lambda p=self._path: self._fail_if_current(
                p, tr("Audio file not found: {path}", path=p)))
            return
        proc = QProcess(self)
        self._proc = proc
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        proc.readyReadStandardOutput.connect(self._on_output)
        proc.readyReadStandardError.connect(self._on_stderr)
        proc.finished.connect(lambda *_: self._on_finished())
        proc.errorOccurred.connect(lambda *_: self._on_error())
        proc.start(ffmpeg_exe(), ["-nostdin", "-v", "error", "-i", self._path, "-vn", "-sn", "-dn",
                              "-ac", "1", "-ar", str(WAVEFORM_RATE), "-f", "s16le",
                              "-acodec", "pcm_s16le", "-"])

    def cancel(self) -> None:
        self._active = False
        self._timeout.stop()
        self._step.stop()
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.blockSignals(True)
                if proc.state() != QProcess.ProcessState.NotRunning:
                    proc.kill()
                    proc.waitForFinished(300)
            except RuntimeError:
                pass
            proc.deleteLater()
        self._pending = bytearray()
        self._samples = array("h")
        self._n = 0
        self._carry = array("h")
        self._mins = array("h")
        self._maxs = array("h")
        self._stderr = bytearray()
        self._proc_done = False
        self._exit_ok = False

    def is_loading(self) -> bool:
        return self._active

    # ------------------------------------------------------------------ process
    def _on_output(self) -> None:
        if self._proc is None or not self._active:
            return
        self._pending += bytes(self._proc.readAllStandardOutput().data())
        if not self._step.isActive():
            self._step.start()

    def _on_stderr(self) -> None:
        if self._proc is None or not self._active:
            return
        self._stderr += bytes(self._proc.readAllStandardError().data())
        del self._stderr[:-16384]

    def _on_finished(self) -> None:
        proc = self._proc
        if proc is None or not self._active:
            return
        self._on_output()
        self._on_stderr()
        self._exit_ok = (proc.exitStatus() == QProcess.ExitStatus.NormalExit
                         and proc.exitCode() == 0)
        self._proc_done = True
        self._proc = None
        proc.deleteLater()
        if not self._step.isActive():
            self._step.start()

    def _on_error(self) -> None:
        if self._proc is None or not self._active:
            return
        if self._proc.error() == QProcess.ProcessError.FailedToStart:
            self._fail(tr("Couldn't read the waveform: ffmpeg not available"))

    def _on_timeout(self) -> None:
        if self._active:
            self._fail(tr("Reading the waveform is too slow, canceled"))

    # ------------------------------------------------------------------ reduction
    def _reduce_some(self) -> None:
        if not self._active:
            return
        try:
            take = min(len(self._pending), SLICE_BYTES) & ~1
            if take:
                chunk = array("h")
                chunk.frombytes(bytes(self._pending[:take]))
                del self._pending[:take]
                self._n += len(chunk)
                if len(self._mins) < self._buckets * 4:
                    self._samples.extend(chunk)     # only needed for the short-file path
                elif self._samples:
                    self._samples = array("h")
                if self._n > MAX_SAMPLES:
                    self._fail(tr("The file is too long for the waveform"))
                    return
                if self._carry:
                    chunk = self._carry + chunk
                usable = len(chunk) // FINE * FINE
                if usable:
                    cols = [chunk[j:usable:FINE] for j in range(FINE)]
                    self._mins.extend(map(min, *cols))
                    self._maxs.extend(map(max, *cols))
                self._carry = chunk[usable:]
            if len(self._pending) >= 2:
                self._step.start()            # more to do: yield to the event loop first
                return
            if self._proc_done:
                self._complete()
        except Exception as exc:  # never let exceptions escape into Qt
            self._fail(tr("Error reading the waveform: {error}", error=exc))

    def _complete(self) -> None:
        n = self._n
        if not self._exit_ok or n == 0:
            name = os.path.basename(self._path)
            if self._exit_ok or os.path.splitext(name)[1].lower() in _VIDEO_EXTS:
                msg = tr("The file has no readable audio track: {name}", name=name)
            else:
                msg = tr("Couldn't read the waveform of {name}", name=name)
            self._fail(msg)
            return
        if self._carry:
            self._mins.append(min(self._carry))
            self._maxs.append(max(self._carry))
        if len(self._mins) >= self._buckets * 4:
            peaks = _merge_fine(self._mins, self._maxs, self._buckets)
        else:
            peaks = _buckets_from_samples(self._samples, self._buckets)
        duration_ms = int(round(n * 1000 / WAVEFORM_RATE))
        self.cancel()
        self.ready.emit(peaks, duration_ms)

    def _fail(self, message: str) -> None:
        self.cancel()
        self.failed.emit(message)

    def _fail_if_current(self, path: str, message: str) -> None:
        if self._active and self._path == path and self._proc is None:
            self._fail(message)
