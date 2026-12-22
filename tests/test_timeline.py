"""Playback timeline above the board: follows the selected sound only, seeks on release.
Fake engine/router/hotkeys: no audio, no KDE."""
import os
import sys
import tempfile

from _util import check, pump, summary

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

app = QApplication(sys.argv)
from fakes import FakeEngine, FakeHotkeys, FakeRouter, build_library  # noqa: E402
from soundboard.ui.main_window import MainWindow  # noqa: E402

lib = build_library(tempfile.mkdtemp(), 4)
eng = FakeEngine(lib)
w = MainWindow(lib, eng, FakeRouter(), hotkeys=FakeHotkeys())
w.resize(1400, 850); w.show(); pump(0.2)
a, b, c, d = [s.id for s in lib.sounds]
eng.durations.update({a: 12_000, b: 65_000, c: 3_000})
tl = w.timeline
bar = tl.bar


def seeks():
    return [x for x in eng.calls if x[0] == "seek"]


def at(fraction: float) -> QPoint:
    return QPoint(int(7 + fraction * (bar.width() - 14)), bar.height() // 2)


check("no selection: visible, off", tl.isVisible() and not bar.isEnabled()
      and tl.name.text() == "Nessun suono selezionato", tl.name.text())
w.select_sound(a); pump(0.05)
check("selected but stopped: name and length, off", tl.name.text() == lib.get(a).name
      and tl.length.text() == "0:12" and tl.position.text() == "0:00" and not bar.isEnabled(),
      f"{tl.name.text()} {tl.length.text()}")
QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, at(0.5)); pump(0.05)
check("click while stopped does nothing", not eng.calls, str(eng.calls))

# --- two sounds at once: only the selected one is shown
eng.positions.update({a: 3_400, b: 61_000})
eng.trigger(a); eng.trigger(b); pump(0.1)
check("playing: on, at its position", bar.isEnabled() and bar.maximum() == 12_000
      and bar.value() == 3_400 and tl.position.text() == "0:03", f"{bar.value()} {tl.position.text()}")
eng.positions[a] = 5_200; pump(0.15)
check("the bar advances by itself", bar.value() == 5_200 and tl.position.text() == "0:05")
w.select_sound(b); pump(0.05)
check("selecting the other sound switches to it", bar.value() == 61_000
      and tl.position.text() == "1:01" and tl.length.text() == "1:05", tl.position.text())
w.select_sound(c); pump(0.05)
check("selecting a stopped sound: off", not bar.isEnabled() and tl.length.text() == "0:03"
      and not tl._timer.isActive())
w.select_sound(a); pump(0.05)

# --- seeking
eng.calls.clear()
QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, at(0.5)); pump(0.05)
got = seeks()
check("click seeks the selected sound there", len(got) == 1 and got[0][1] == a
      and abs(got[0][2] - 6_000) < 100, str(eng.calls))
eng.calls.clear()
QTest.mousePress(bar, Qt.LeftButton, Qt.NoModifier, at(0.5)); pump(0.02)
QTest.mouseMove(bar, at(0.25)); pump(0.15)
check("while dragging: time follows the pointer, no seek yet", not seeks()
      and tl.position.text() in ("0:02", "0:03") and abs(bar.value() - 3_000) < 100,
      f"{tl.position.text()} {bar.value()} {eng.calls}")
QTest.mouseRelease(bar, Qt.LeftButton, Qt.NoModifier, at(0.25)); pump(0.05)
check("release seeks once", len(seeks()) == 1 and abs(seeks()[0][2] - 3_000) < 100, str(seeks()))

# --- things that must not seek
eng.calls.clear()
QTest.mousePress(bar, Qt.LeftButton, Qt.NoModifier, at(0.5)); pump(0.02)
eng.stop(a, record=False); pump(0.02)
check("sound ends during a drag: off", not bar.isEnabled() and not bar.isSliderDown()
      and tl.position.text() == "0:00")
QTest.mouseRelease(bar, Qt.LeftButton, Qt.NoModifier, at(0.5)); pump(0.02)
check("…and the release does not seek", not seeks(), str(eng.calls))
eng.trigger(a); pump(0.05)
QTest.mousePress(bar, Qt.LeftButton, Qt.NoModifier, at(0.5)); pump(0.02)
eng.trigger(b); w.select_sound(b); pump(0.02)
QTest.mouseRelease(bar, Qt.LeftButton, Qt.NoModifier, at(0.5)); pump(0.02)
check("selection changes during a drag: neither sound is moved", not seeks(), str(seeks()))
v0 = bar.value()
app.sendEvent(bar, QWheelEvent(QPointF(20, 5), bar.mapToGlobal(QPointF(20, 5)), QPoint(0, 120),
                               QPoint(0, 120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
check("mouse wheel does not move the sound", bar.value() == v0 and not seeks()
      and bar.focusPolicy() == Qt.NoFocus)

dlg = QDialog(w)
dlg.setModal(True)
QTest.mousePress(bar, Qt.LeftButton, Qt.NoModifier, at(0.5)); pump(0.02)
dlg.open(); pump(0.15)
dlg.close(); pump(0.1)
eng.positions[b] = 7_000; pump(0.15)
check("a dialog opened during a drag cancels it (its release is lost)", not seeks()
      and not bar.isSliderDown() and bar.value() == 7_000, f"{seeks()} {bar.value()}")
QTest.mousePress(bar, Qt.LeftButton, Qt.NoModifier, at(0.5)); pump(0.02)
w.hide(); w.show(); pump(0.1)
check("window hidden during a drag cancels it", not seeks() and not bar.isSliderDown())
old_name = lib.get(b).name
lib.update_sound(b, name="a <b>b</b>"); pump(0.05)
check("names are shown as plain text", tl.name.text() == "a <b>b</b>"
      and tl.name.textFormat() == Qt.PlainText)
lib.update_sound(b, name=old_name); pump(0.05)

# --- paused, hidden, removed
eng.stop_all(); pump(1.6)       # let FakeEngine's 1.5 s auto-stop timers expire first
eng.trigger(b); pump(0.05)
eng.toggle_pause(); pump(0.05)
check("paused: still on", bar.isEnabled())
QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, at(0.1)); pump(0.05)
check("paused: seeks too", len(seeks()) == 1 and seeks()[0][1] == b)
w.hide(); pump(0.05)
check("hidden window: no refresh", not tl._timer.isActive())
w.show(); pump(0.05)
check("shown again: refreshes", tl._timer.isActive() == eng.is_playing(b))
eng.stop_all(); pump(0.05)
check("all stopped: off, no refresh", not bar.isEnabled() and not tl._timer.isActive())
lib.remove_sound(b); pump(0.05)
check("selected sound removed: off, no error", not bar.isEnabled())
for sid in (a, c, d):
    lib.remove_sound(sid)
pump(0.05)
check("empty library: hidden", not tl.isVisible())
w.close()
sys.exit(summary())
