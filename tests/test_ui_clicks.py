"""Single click selects (no playback), double click plays; tile hotkey line never plays.
Fake engine/router/hotkeys: no audio, no KDE."""
import os
import sys
import tempfile

from _util import check, pump, summary

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication(sys.argv)
from fakes import FakeEngine, FakeHotkeys, FakeRouter, build_library  # noqa: E402
from soundboard.ui.main_window import MainWindow  # noqa: E402

lib = build_library(tempfile.mkdtemp(), 6)
eng, hk = FakeEngine(lib), FakeHotkeys()
w = MainWindow(lib, eng, FakeRouter(), hotkeys=hk)
w.resize(1400, 850); w.show(); pump(0.2)
ids = [s.id for s in lib.sounds]


def triggers():
    return [c for c in eng.calls if c[0] == "trigger"]


def center(view, row):
    return view.visualRect(w.proxy.index(row, 0)).center()


def real_dclick(vp, pos):
    QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, pos)
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, pos)
    QTest.mouseDClick(vp, Qt.LeftButton, Qt.NoModifier, pos)
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, pos)


for mode in ("grid", "list"):
    w.set_view_mode(mode); pump(0.1)
    v = w.grid if mode == "grid" else w.list
    eng.calls.clear()
    QTest.mouseClick(v.viewport(), Qt.LeftButton, Qt.NoModifier, center(v, 2)); pump(0.4)
    check(f"{mode}: single click does not play", not triggers(), str(eng.calls))
    check(f"{mode}: single click selects", v.current_sound_id() == ids[2])
    QTest.mouseClick(w.detail._mode_buttons["overlap"], Qt.LeftButton); pump(0.05)
    check(f"{mode}: settings changed without playing", lib.get(ids[2]).play_mode == "overlap" and not triggers())
    lib.update_sound(ids[2], play_mode=None)
    real_dclick(v.viewport(), center(v, 3)); pump(0.05)
    check(f"{mode}: double click plays once", triggers() == [("trigger", ids[3])], str(triggers()))
    eng.calls.clear()
    QTest.keyClick(v, Qt.Key_Return); pump(0.05)
    check(f"{mode}: Enter plays selected", triggers() == [("trigger", ids[3])])
    eng.stop_all(); pump(0.05); eng.calls.clear()
    p0 = center(v, 1)
    QTest.mousePress(v.viewport(), Qt.LeftButton, Qt.NoModifier, p0)
    QTest.mouseMove(v.viewport(), p0 + QPoint(60, 0))
    QTest.mouseRelease(v.viewport(), Qt.LeftButton, Qt.NoModifier, p0 + QPoint(60, 0)); pump(0.05)
    check(f"{mode}: press-move-release does not play", not triggers())

# grid tile hotkey line: starts capture, never plays (single or double click)
w.set_view_mode("grid"); pump(0.1)
g = w.grid
idx4 = w.proxy.index(4, 0)
line = g._delegate.hotkey_hit_rect(g.visualRect(idx4), idx4, g.font()).center().toPoint()
check("test point is on the tile's hotkey line", g.hotkey_line_at(line) == ids[4])
eng.calls.clear()
QTest.mouseClick(g.viewport(), Qt.LeftButton, Qt.NoModifier, line); pump(0.3)
edit = w.detail.hotkey_edit("hotkey_play")
check("tile hotkey line starts capture", edit.is_capturing() and g.current_sound_id() == ids[4])
check("tile hotkey line does not play", not triggers())
if edit.is_capturing():
    QTest.keyClick(edit, Qt.Key_Escape); pump(0.1)
eng.calls.clear()
real_dclick(g.viewport(), line); pump(0.3)
check("double click on hotkey line does not play", not triggers(), str(eng.calls))
if edit.is_capturing():
    QTest.keyClick(edit, Qt.Key_Escape); pump(0.1)
check("set_capturing always balanced", hk.capturing_calls.count(True) == hk.capturing_calls.count(False)
      and (not hk.capturing_calls or hk.capturing_calls[-1] is False), str(hk.capturing_calls))

# list row play button
w.set_view_mode("list"); pump(0.1)
L = w.list
eng.calls.clear()
br = L._delegate.button_rect(L.visualRect(w.proxy.index(4, 0))).center().toPoint()
QTest.mouseMove(L.viewport(), br); pump(0.05)
QTest.mouseClick(L.viewport(), Qt.LeftButton, Qt.NoModifier, br); pump(0.05)
check("list play button: single click plays", triggers() == [("trigger", ids[4])])
eng.stop_all(); pump(0.05); eng.calls.clear()
real_dclick(L.viewport(), br); pump(0.05)
acts = [c for c in eng.calls if c[0] in ("trigger", "stop")]
check("list play button: double click = one action", len(acts) == 1, str(acts))
w.close()
sys.exit(summary())
