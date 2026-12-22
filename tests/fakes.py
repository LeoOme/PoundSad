"""Fake engine/router/hotkey controller for UI tests (no audio, no PipeWire, no KDE)."""
from __future__ import annotations

import os
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal

from _util import make_tone


class FakeEngine(QObject):
    playing_changed = Signal(str, bool)
    paused_changed = Signal(bool)
    pause_state_changed = Signal()
    error = Signal(str, str)

    def __init__(self, library, parent=None):
        super().__init__(parent)
        self.library = library
        self.calls: list[tuple[str, str | None]] = []
        self._playing: set[str] = set()
        self.durations: dict[str, int] = {}
        self.positions: dict[str, int] = {}     # playback_position of the playing sounds
        self._paused = False
        self._last = None

    def trigger(self, sid):
        self.calls.append(("trigger", sid))
        if self._last != sid:
            self._last = sid
            self.pause_state_changed.emit()
        self._playing.add(sid)
        self.playing_changed.emit(sid, True)
        QTimer.singleShot(1500, lambda: self.stop(sid, record=False))

    def stop(self, sid, record=True):
        if record:
            self.calls.append(("stop", sid))
        if sid in self._playing:
            self._playing.discard(sid)
            self.playing_changed.emit(sid, False)

    def stop_all(self):
        self.calls.append(("stop_all", None))
        for sid in list(self._playing):
            self.stop(sid, record=False)
        self._set_paused(False)

    def toggle_pause(self):
        self.calls.append(("toggle_pause", None))
        if not self._paused and not self._playing and self.last_sound_id():
            self.trigger(self._last)
            return
        self._set_paused(not self._paused and bool(self._playing))

    def paused_ids(self):
        return set(self._playing) if self._paused else set()

    def last_sound_id(self):
        return self._last if self._last and self.library.get(self._last) else None

    def is_paused(self):
        return self._paused

    def can_pause(self):
        return bool(self._playing)

    def _set_paused(self, paused):
        if paused != self._paused:
            self._paused = paused
            self.paused_changed.emit(paused)
            self.pause_state_changed.emit()

    def is_playing(self, sid):
        return sid in self._playing

    def playing_ids(self):
        return set(self._playing)

    def duration_ms(self, sid):
        return self.durations.get(sid)

    def playback_position(self, sid):
        if sid not in self._playing:
            return None
        return self.positions.get(sid, 0), self.durations.get(sid, 1000)

    def seek(self, sid, ms):
        self.calls.append(("seek", sid, ms))
        self.positions[sid] = ms

    def shutdown(self):
        pass


@dataclass
class MicSource:
    name: str
    description: str
    is_virtual: bool = False


class FakeRouter(QObject):
    sources_changed = Signal()
    clients_changed = Signal()
    sink_ready_changed = Signal(bool)
    error = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.target = None

    def start(self): pass
    def shutdown(self): pass
    def is_sink_ready(self): return True
    def list_sources(self): return [MicSource("easyeffects_source", "Easy Effects Source", True)]
    def set_target_source(self, name): self.target = name
    def target_source(self): return self.target
    def injected_clients(self): return []


class FakeHotkeys(QObject):
    status_changed = Signal()
    error = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.available = True
        self.conflicts: dict[str, str] = {}
        self.failed: dict[str, str] = {}
        self.capturing_calls: list[bool] = []

    def is_available(self): return self.available
    def system_conflict(self, hk): return self.conflicts.get(hk)
    def failed_bindings(self): return dict(self.failed)
    def set_capturing(self, on): self.capturing_calls.append(bool(on))
    def shutdown(self): pass


NAMES = ["Applauso", "Risata finta", "Tamburo rullante", "Airhorn", "Bruh", "Campanella",
         "Errore", "Fischio", "Gong", "Wow", "Vittoria epica", "Ding"]


def build_library(tmpdir: str, n: int = 6):
    from soundboard.config import Library
    lib = Library(os.path.join(tmpdir, "cfg"))
    wav = make_tone(os.path.join(tmpdir, "tone.wav"), 440, 0.3)
    for name in NAMES[:n]:
        lib.add_sound(wav, name)
    return lib


# --- Audio editor (step 3): preview/export API and waveform loader -----------------------

class FakeEditEngine(FakeEngine):
    """FakeEngine + the engine's preview/export API (docs/ARCHITECTURE.md). Records every call; never plays."""

    preview_position = Signal(int)
    preview_stopped = Signal()
    preview_failed = Signal(str)
    export_finished = Signal(str, str)

    def __init__(self, library, parent=None):
        super().__init__(library, parent)
        self.preview_calls: list[tuple[str, dict, int]] = []   # (path, edits, start_ms)
        self.stop_preview_calls = 0
        self.previewing = False
        self.export_calls: list[tuple[str, dict, str]] = []    # (path, edits, dest_path)
        self.export_error = ""        # error reported by the next exports ("" = success)
        self.export_delay_ms = 30

    def preview(self, path, edits, start_ms=0):
        self.preview_calls.append((path, dict(edits), int(start_ms)))
        self.previewing = True        # replaces a running preview without emitting preview_stopped

    def stop_preview(self):
        self.stop_preview_calls += 1
        if self.previewing:
            self.previewing = False
            self.preview_stopped.emit()

    def finish_preview(self):
        """Simulate the preview reaching its end."""
        if self.previewing:
            self.previewing = False
            self.preview_stopped.emit()

    def fail_preview(self, message):
        """Simulate a preview error (as the real engine: preview_failed, then preview_stopped)."""
        self.previewing = False
        self.preview_failed.emit(message)
        self.preview_stopped.emit()

    def export_edited(self, path, edits, dest_path):
        self.export_calls.append((path, dict(edits), dest_path))
        error = self.export_error

        def done():
            if not error:
                import shutil
                shutil.copyfile(path, dest_path)
            self.export_finished.emit(dest_path, error)
        QTimer.singleShot(self.export_delay_ms, done)


def fake_peaks(n: int = 2000) -> list[tuple[float, float]]:
    """Deterministic speech-like (min, max) peaks: a few syllable bursts with silences."""
    import math
    peaks = []
    for i in range(n):
        t = i / n
        env = max(0.0, math.sin(t * math.pi * 7.3)) ** 1.6 * (0.35 + 0.65 * math.sin(t * math.pi) ** 0.5)
        ripple = 0.55 + 0.45 * abs(math.sin(i * 0.37) * math.cos(i * 0.113))
        a = min(0.98, 0.015 + env * ripple * 0.85)
        peaks.append((-a * (0.9 + 0.1 * math.sin(i)), a))
    return peaks


class FakeWaveformLoader(QObject):
    """Stand-in for soundboard.waveform.WaveformLoader. `result` (class attribute, or per
    instance) is emitted right after load(): ("ready", peaks, duration_ms) | ("failed", msg) | None
    (stay loading until finish()/fail())."""

    ready = Signal(object, int)
    failed = Signal(str)
    result = None
    instances: list = []

    def __init__(self, parent=None):
        super().__init__(parent)
        self.loaded: list[str] = []
        self.cancelled = False
        FakeWaveformLoader.instances.append(self)

    def load(self, path):
        self.loaded.append(path)
        res = self.result
        if res is not None:
            if res[0] == "ready":
                QTimer.singleShot(0, lambda: self.ready.emit(res[1], res[2]))
            else:
                QTimer.singleShot(0, lambda: self.failed.emit(res[1]))

    def cancel(self):
        self.cancelled = True

    def finish(self, peaks, duration_ms):
        self.ready.emit(peaks, duration_ms)

    def fail(self, message):
        self.failed.emit(message)
