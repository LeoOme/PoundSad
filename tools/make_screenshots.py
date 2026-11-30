#!/usr/bin/env python3
"""Generate the README screenshots offscreen (no audio, no PipeWire, no KDE).

    python3 tools/make_screenshots.py [output_dir]      # default: docs/screenshots/

Uses the fakes from tests/fakes.py (engine, router, hotkeys, editor engine, waveform loader),
a throwaway config directory and a demo library, then saves main-grid.png, main-list.png,
editor.png, editor-effects.png and settings.png at 1400x850. Safe to run while PoundSad itself is running: nothing
here talks to PipeWire, PulseAudio, KDE or the running instance, and the user's config is never
read or written.
"""
from __future__ import annotations

import math
import os
import shutil
import sys
import tempfile

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(PROJECT, "tests")
SIZE = (1400, 850)

# Must be set before Qt and the project modules are imported.
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["SOUNDBOARD_LANG"] = "en"
_TMP = tempfile.mkdtemp(prefix="poundsad-shots-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP, "config")
os.makedirs(os.environ["XDG_CONFIG_HOME"], exist_ok=True)
for p in (PROJECT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)

from PySide6.QtCore import QLocale, QObject, QPointF, QRectF, Qt, Signal  # noqa: E402
from PySide6.QtGui import (QColor, QImage, QLinearGradient, QPainter, QPainterPath,  # noqa: E402
                           QPen, QPolygonF, QRadialGradient)
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication(sys.argv)
# English number formatting (e.g. "0.350 s") whatever the desktop locale is.
QLocale.setDefault(QLocale(QLocale.English, QLocale.UnitedStates))

from _util import make_tone, pump, wait_for  # noqa: E402
from fakes import (FakeEditEngine, FakeHotkeys, FakeRouter, FakeWaveformLoader,  # noqa: E402
                   fake_peaks)
from soundboard.config import Library  # noqa: E402
from soundboard.ui import editor, panels  # noqa: E402
from soundboard.ui.editor import AudioEditorDialog  # noqa: E402
from soundboard.ui.main_window import MainWindow  # noqa: E402


# --- fakes specific to the screenshots ---------------------------------------------------

class _NoDevices(QObject):
    """Replaces QMediaDevices in the UI: the screenshots must not list this machine's devices."""
    audioOutputsChanged = Signal()

    @staticmethod
    def audioOutputs():
        return []


panels.QMediaDevices = _NoDevices


class DemoRouter(FakeRouter):
    def injected_clients(self):
        return ["Discord"] if self.target else []


# --- demo library ------------------------------------------------------------------------

# name, file name, duration (ms), icon style (None = letter tile)
SOUNDS = [
    ("Airhorn", "airhorn.mp3", 2400, "horn"),
    ("Applause", "applause.mp3", 5200, "star"),
    ("Drum roll", "drum-roll.mp3", 3800, None),
    ("Sad trombone", "sad-trombone.mp3", 4100, "drop"),
    ("Bruh", "bruh.mp3", 900, None),
    ("Bell", "bell.mp3", 2100, "bell"),
    ("Gong", "gong.mp3", 6400, "ring"),
    ("Wow", "wow.mp3", 1300, None),
    ("Epic win", "epic-win.mp4", 7600, "bolt"),
    ("Error", "error.mp3", 700, None),
    ("Whistle", "whistle.mp3", 1600, "wave"),
    ("Ding", "ding.mp3", 1100, None),
]
HOTKEYS = {"Airhorn": "Ctrl+Alt+1", "Applause": "Ctrl+Alt+2", "Sad trombone": "Ctrl+Alt+3",
           "Bruh": "Ctrl+Alt+4", "Epic win": "Ctrl+Alt+5"}
PLAYING = "Applause"
EDITED = "Sad trombone"


def _star(cx, cy, r_out, r_in, n=5) -> QPolygonF:
    pts = []
    for i in range(n * 2):
        r = r_out if i % 2 == 0 else r_in
        a = -math.pi / 2 + i * math.pi / n
        pts.append(QPointF(cx + r * math.cos(a), cy + r * math.sin(a)))
    return QPolygonF(pts)


def make_icon(path: str, style: str, c1: str, c2: str) -> str:
    """A 256 px PNG: diagonal gradient plus a simple white shape."""
    img = QImage(256, 256, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, 256, 256)
    g.setColorAt(0, QColor(c1))
    g.setColorAt(1, QColor(c2))
    p.fillRect(img.rect(), g)
    glow = QRadialGradient(QPointF(80, 70), 180)
    glow.setColorAt(0, QColor(255, 255, 255, 70))
    glow.setColorAt(1, QColor(255, 255, 255, 0))
    p.fillRect(img.rect(), glow)
    white = QColor(255, 255, 255, 235)
    p.setPen(Qt.NoPen)
    p.setBrush(white)
    if style == "star":
        p.drawPolygon(_star(128, 134, 82, 34))
    elif style == "horn":
        path_ = QPainterPath()
        path_.moveTo(58, 110)
        path_.lineTo(150, 62)
        path_.lineTo(150, 194)
        path_.lineTo(58, 146)
        path_.closeSubpath()
        p.drawPath(path_)
        p.drawRoundedRect(QRectF(150, 52, 26, 152), 10, 10)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(white, 10, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(QRectF(170, 88, 50, 80), -50 * 16, 100 * 16)
    elif style == "drop":
        path_ = QPainterPath()
        path_.moveTo(128, 46)
        path_.cubicTo(150, 92, 190, 122, 190, 160)
        path_.arcTo(QRectF(66, 98, 124, 124), 0, -180)
        path_.cubicTo(66, 122, 106, 92, 128, 46)
        p.drawPath(path_)
    elif style == "bell":
        path_ = QPainterPath()
        path_.moveTo(64, 176)
        path_.cubicTo(84, 160, 78, 70, 128, 66)
        path_.cubicTo(178, 70, 172, 160, 192, 176)
        path_.closeSubpath()
        p.drawPath(path_)
        p.drawEllipse(QPointF(128, 194), 18, 18)
        p.drawEllipse(QPointF(128, 58), 12, 12)
    elif style == "ring":
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(white, 22))
        p.drawEllipse(QPointF(128, 128), 72, 72)
        p.setPen(Qt.NoPen)
        p.setBrush(white)
        p.drawEllipse(QPointF(128, 128), 24, 24)
    elif style == "bolt":
        p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in
                                 ((146, 36), (72, 142), (122, 142), (104, 220), (186, 106), (134, 106))]))
    elif style == "wave":
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(white, 16, Qt.SolidLine, Qt.RoundCap))
        for i, h in enumerate((40, 90, 140, 90, 120, 60, 30)):
            x = 56 + i * 24
            p.drawLine(QPointF(x, 128 - h / 2), QPointF(x, 128 + h / 2))
    p.end()
    img.save(path, "PNG")
    return path


PALETTE = [("#ff6a3d", "#ffb020"), ("#7c5cff", "#22d3ee"), ("#3b82f6", "#1e3a8a"),
           ("#f59e0b", "#ef4444"), ("#10b981", "#065f46"), ("#ec4899", "#8b5cf6"),
           ("#06b6d4", "#3b82f6")]


def build_demo_library():
    media = os.path.join(_TMP, "Sounds")
    os.makedirs(media, exist_ok=True)
    tone = make_tone(os.path.join(_TMP, "tone.wav"), 440, 0.3)
    lib = Library(os.path.join(_TMP, "config", "soundboard"))
    durations, ids = {}, {}
    icon_n = 0
    for name, fname, dur, style in SOUNDS:
        path = os.path.join(media, fname)
        shutil.copyfile(tone, path)   # never decoded: the fake engine does not play anything
        s = lib.add_sound(path, name)
        ids[name] = s.id
        durations[s.id] = dur
        if style:
            c1, c2 = PALETTE[icon_n % len(PALETTE)]
            icon_n += 1
            lib.set_icon(s.id, make_icon(os.path.join(_TMP, f"icon-{icon_n}.png"), style, c1, c2))
    for name, key in HOTKEYS.items():
        lib.update_sound(ids[name], hotkey_play=key)
    lib.update_sound(ids["Airhorn"], hotkey_stop="Ctrl+Alt+Shift+1")
    lib.update_sound(ids["Gong"], loop=True, volume=0.7)
    lib.update_sound(ids["Bruh"], play_mode="restart")
    lib.update_sound(ids[EDITED], trim_start_ms=350, trim_end_ms=3600, fade_in_ms=120,
                     fade_out_ms=700, gain_db=3.0, normalize=True)
    lib.update_settings(mic_enabled=True, mic_source="easyeffects_source", mic_volume=0.85,
                        monitor_volume=0.6, hotkey_stop_all="Ctrl+Alt+0",
                        download_dir="/home/user/Music/PoundSad", view_mode="grid")
    return lib, ids, durations


def save(widget, out_dir: str, name: str) -> None:
    pump(0.3)
    pm = widget.grab()
    path = os.path.join(out_dir, name)
    if not pm.save(path, "PNG"):
        raise SystemExit(f"cannot write {path}")
    print(f"wrote {path} ({pm.width()}x{pm.height()})")


def main() -> int:
    out_dir = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(PROJECT, "docs", "screenshots")
    os.makedirs(out_dir, exist_ok=True)

    lib, ids, durations = build_demo_library()
    eng = FakeEditEngine(lib)
    eng.durations.update(durations)
    router = DemoRouter()
    router.set_target_source("easyeffects_source")
    w = MainWindow(lib, eng, router, hotkeys=FakeHotkeys())
    w.settings_page.startup.set_tray_available(True)
    w.resize(*SIZE)
    w.show()
    pump(0.3)
    router.clients_changed.emit()

    # one sound playing (no auto-stop: the fake engine's timer is bypassed)
    eng._playing.add(ids[PLAYING])
    eng.playing_changed.emit(ids[PLAYING], True)

    w.set_view_mode("grid")
    w.select_sound(ids[EDITED])
    save(w, out_dir, "main-grid.png")

    w.set_view_mode("list")
    w.select_sound(ids["Airhorn"])
    save(w, out_dir, "main-list.png")
    w.set_view_mode("grid")

    w.show_page(1)
    save(w, out_dir, "settings.png")
    w.show_page(0)

    editor.make_waveform_loader = lambda parent=None: FakeWaveformLoader(parent)
    FakeWaveformLoader.result = ("ready", fake_peaks(2000), durations[ids[EDITED]])
    editor.clear_waveform_cache()
    d = AudioEditorDialog(lib, eng, ids[EDITED])
    d.resize(*SIZE)
    d.show()
    wait_for(lambda: d.wave.state() == "ready", 3)
    save(d, out_dir, "editor.png")
    d._apply(fx={"pitch_semitones": 3.0, "speed": 1.25, "effect": "echo", "effect_amount": 40})
    d.show_tab("fx")
    pump(0.1)
    save(d, out_dir, "editor-effects.png")
    d.confirm_discard = lambda: True
    d.reject()

    eng.stop_all()
    w.close()
    pump(0.1)
    lib.flush()
    shutil.rmtree(_TMP, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
