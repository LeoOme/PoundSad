"""Single click selects (no playback), double click plays; tile hotkey line never plays.
Fake engine/router/hotkeys: no audio, no KDE."""
import os
import sys
import tempfile

from _util import check, make_tone, pump, summary

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QKeySequence  # noqa: E402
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

# --- Pause/Resume button (toolbar) and its global shortcut row (Settings)
pb = w.pause_btn
check("pause button: Pausa, disabled with nothing playing", pb.text() == "Pausa" and not pb.isEnabled())
eng.trigger(ids[0]); pump(0.05)
check("pause button enabled while a sound plays", pb.isEnabled())
QTest.mouseClick(pb, Qt.LeftButton); pump(0.05)
check("click pauses, button reads Riprendi", eng.is_paused() and pb.text() == "Riprendi"
      and pb.isEnabled() and ("toggle_pause", None) in eng.calls)
from soundboard.ui.sound_views import PausedRole  # noqa: E402
row0 = w.model.index(w.model.row_of(ids[0]))
check("paused sound: tile shows the pause mark (PausedRole)", row0.data(PausedRole) is True)
check("other tiles not paused", w.model.index(w.model.row_of(ids[1])).data(PausedRole) is False)
check("all paused: the equalizer animation stops", not w.grid._anim.isActive()
      and not w.list._anim.isActive())
QTest.mouseClick(pb, Qt.LeftButton); pump(0.05)
check("click again resumes, button reads Pausa", not eng.is_paused() and pb.text() == "Pausa"
      and row0.data(PausedRole) is False)
check("resumed: the animation runs again", w._current_view()._anim.isActive()
      if hasattr(w, "_current_view") else (w.grid._anim.isActive() or w.list._anim.isActive()))
QTest.mouseClick(pb, Qt.LeftButton); pump(0.05)
eng.stop_all(); pump(0.05)
name0 = lib.get(ids[0]).name
check("nothing playing: button offers the last sound (Riproduci)", not eng.is_paused()
      and pb.text() == "Riproduci" and pb.isEnabled() and name0 in pb.toolTip(), pb.toolTip())
eng.calls.clear()
QTest.mouseClick(pb, Qt.LeftButton); pump(0.05)
check("click replays the last sound", ("trigger", ids[0]) in eng.calls and eng.is_playing(ids[0])
      and pb.text() == "Pausa", str(eng.calls))
eng.stop_all(); pump(0.05)
eng.calls.clear()
row = w.settings_page.hk_pause
check("settings: Pausa/Riprendi row", row.caption.text().startswith("Pausa/Riprendi"), row.caption.text())
row.edit.hotkeyChanged.emit("Alt+F6"); pump(0.05)
check("settings: pause key saved", lib.settings.hotkey_pause == "Alt+F6")
lib.update_settings(hotkey_stop_all="Alt+F5")
w.settings_page.hk_stop_all.edit.hotkeyChanged.emit("Alt+F6"); pump(0.05)
check("settings: stop-all key clashing with pause refused", lib.settings.hotkey_stop_all == "Alt+F5")
row.edit.hotkeyChanged.emit(None); pump(0.05)
lib.update_settings(hotkey_stop_all=None)
check("settings: pause key cleared", lib.settings.hotkey_pause is None)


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

# keyboard-only capture: unmodified Enter/Tab/Space (navigation keys) are refused, not registered;
# keypad Enter is a numpad key like the others and stays allowed
w.select_sound(ids[0]); pump(0.1)
edit = w.detail.hotkey_edit("hotkey_play")
feedback = []
edit.feedback.connect(lambda text, level: feedback.append(level))
for key, mods in ((Qt.Key_Return, Qt.NoModifier),
                  (Qt.Key_Tab, Qt.NoModifier), (Qt.Key_Backtab, Qt.ShiftModifier),
                  (Qt.Key_Space, Qt.NoModifier), (Qt.Key_Escape, Qt.ShiftModifier)):
    edit.setFocus(); pump(0.02)
    QTest.keyClick(edit, Qt.Key_Return); pump(0.02)   # Enter on the focused field starts capture
    started = edit.is_capturing()
    feedback.clear()
    QTest.keyClick(edit, key, mods); pump(0.02)
    check(f"capture refuses lone {QKeySequence(int(key)).toString()} (mods {int(mods.value):#x})",
          started and edit.is_capturing() and lib.get(ids[0]).hotkey_play is None
          and feedback == ["error"], f"{lib.get(ids[0]).hotkey_play} {feedback}")
    QTest.keyClick(edit, Qt.Key_Escape); pump(0.02)
for key, mods, want, level in ((Qt.Key_Return, Qt.ControlModifier, "Ctrl+Return", []),
                               (Qt.Key_F7, Qt.NoModifier, "F7", []),
                               (Qt.Key_Enter, Qt.KeypadModifier, "Num+Enter", []),
                               (Qt.Key_A, Qt.NoModifier, "A", ["warn"])):
    edit.setFocus(); QTest.keyClick(edit, Qt.Key_Return); pump(0.02)
    feedback.clear()
    QTest.keyClick(edit, key, mods); pump(0.05)
    check(f"capture accepts {want}", lib.get(ids[0]).hotkey_play == want and not edit.is_capturing()
          and feedback == level, f"{lib.get(ids[0]).hotkey_play} {feedback}")
    lib.update_sound(ids[0], hotkey_play=None); pump(0.02)
check("set_capturing balanced after keyboard capture",
      hk.capturing_calls.count(True) == hk.capturing_calls.count(False))

# edit dialog: a failing icon must not leave the sound renamed (Cancel can't undo that)
from soundboard.ui.dialogs import EditSoundDialog  # noqa: E402
old_name = lib.get(ids[1]).name
dlg = EditSoundDialog(lib, eng, ids[1], w)
dlg._name.setText("Rinominato")
dlg._icon_path, dlg._icon_changed = os.path.join(tempfile.mkdtemp(), "manca.png"), True
dlg._on_save()
check("bad icon: dialog stays open, nothing renamed", lib.get(ids[1]).name == old_name
      and dlg.result() == 0 and dlg._path_warn.text())
_set_icon = lib.set_icon
lib.set_icon = lambda *_a: (_ for _ in ()).throw(OSError(28, "No space left on device"))
dlg._on_save()
lib.set_icon = _set_icon
check("icon OSError shown, nothing renamed", lib.get(ids[1]).name == old_name
      and "space" in dlg._path_warn.text(), dlg._path_warn.text())
dlg._icon_changed = False
dlg._on_save()
check("save without icon change renames", lib.get(ids[1]).name == "Rinominato" and dlg.result() == 1)
dlg.deleteLater()

# durations: trimming or relinking a sound refreshes the cached duration
from soundboard.ui.sound_views import DurationRole  # noqa: E402


def shown_duration(sid):
    return w.model.index(w.model.row_of(sid)).data(DurationRole)


eng.durations[ids[2]] = 4000
lib.update_sound(ids[2], gain_db=0.5); pump(0.05)
check("duration known", shown_duration(ids[2]) == 4000, str(shown_duration(ids[2])))
eng.durations[ids[2]] = 1000
lib.update_sound(ids[2], trim_end_ms=1000); pump(0.05)
check("trim refreshes the duration", shown_duration(ids[2]) == 1000, str(shown_duration(ids[2])))
eng.durations[ids[2]] = 2500
lib.update_sound(ids[2], path=make_tone(os.path.join(tempfile.mkdtemp(), "altro.wav"), 300, 0.2)); pump(0.05)
check("relink refreshes the duration", shown_duration(ids[2]) == 2500, str(shown_duration(ids[2])))

# adding/removing a sound keeps the selected sound current (Enter still plays it)
for mode in ("grid", "list"):
    w.set_view_mode(mode); pump(0.1)
    v = w.current_view()
    w.select_sound(ids[3]); v.setFocus(); pump(0.05)
    new_id = lib.add_sound(make_tone(os.path.join(tempfile.mkdtemp(), "n.wav"), 500, 0.2), "Nuovo").id
    pump(0.05)
    check(f"{mode}: selection kept after add", v.current_sound_id() == ids[3], str(v.current_sound_id()))
    eng.calls.clear()
    QTest.keyClick(v, Qt.Key_Return); pump(0.05)
    check(f"{mode}: Enter plays the selected sound after add", triggers() == [("trigger", ids[3])])
    eng.stop_all(); pump(0.05)
    lib.remove_sound(new_id); pump(0.05)
    check(f"{mode}: selection kept after remove", v.current_sound_id() == ids[3])
w.close()

# KDE's 15 s safety unblock (controller signal capture_timed_out) also ends the UI capture
from PySide6.QtCore import Signal  # noqa: E402
from soundboard.ui.hotkey_edit import HotkeyBridge, HotkeyEdit, capture_active  # noqa: E402


class TimeoutHotkeys(FakeHotkeys):
    capture_timed_out = Signal()


thk = TimeoutHotkeys()
tbridge = HotkeyBridge(lib, thk)
tedit = HotkeyEdit(tbridge)
tedit.show(); pump(0.05)
tedit.start_capture(); pump(0.02)
started = tedit.is_capturing() and capture_active() and thk.capturing_calls == [True]
thk.capture_timed_out.emit(); pump(0.02)
check("safety unblock cancels the capture", started and not tedit.is_capturing() and not capture_active(),
      str(thk.capturing_calls))
tedit.start_capture(); pump(0.02)
check("capture restarts after a timeout (reference count balanced)",
      tedit.is_capturing() and thk.capturing_calls == [True, False, True], str(thk.capturing_calls))
QTest.keyClick(tedit, Qt.Key_Escape); pump(0.02)
check("set_capturing balanced after a timeout", thk.capturing_calls == [True, False, True, False]
      and not capture_active(), str(thk.capturing_calls))
tedit.hide()
sys.exit(summary())
