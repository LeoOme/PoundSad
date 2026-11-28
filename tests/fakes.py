"""Fake engine/router/hotkey controller for UI tests (no audio, no PipeWire, no KDE)."""
from __future__ import annotations

import os
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal

from _util import make_tone


class FakeEngine(QObject):
    playing_changed = Signal(str, bool)
    error = Signal(str, str)

    def __init__(self, library, parent=None):
        super().__init__(parent)
        self.library = library
        self.calls: list[tuple[str, str | None]] = []
        self._playing: set[str] = set()
        self.durations: dict[str, int] = {}

    def trigger(self, sid):
        self.calls.append(("trigger", sid))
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

    def is_playing(self, sid):
        return sid in self._playing

    def playing_ids(self):
        return set(self._playing)

    def duration_ms(self, sid):
        return self.durations.get(sid)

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
