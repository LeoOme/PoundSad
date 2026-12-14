"""End-to-end global hotkeys: real UI capture -> Library -> HotkeyController -> real KGlobalAccel
-> (simulated press via D-Bus invokeShortcut) -> real AudioEngine playing on a test null sink.

Uses the KGlobalAccel component "soundboard_test" and Ctrl+Alt+Shift+F7..F10 keys; removes every
test action at the end and checks ~/.config/kglobalshortcutsrc is unchanged. No audible audio.
"""
import ast
import os
import shutil
import sys
import tempfile
import time

from _util import (NullSink, check, make_tone, pump, qt_device_id, require_no_user_instance, sh,
                   sink_targets, summary, wait_for)

COMP = "soundboard_test"
os.environ["SOUNDBOARD_HOTKEY_COMPONENT"] = COMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
require_no_user_instance()

from soundboard import app as sbapp  # noqa: E402  (sets audio env vars)
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from soundboard.hotkeys import hotkey_to_int  # noqa: E402

KG = "--dest org.kde.kglobalaccel"
MODS = Qt.ControlModifier | Qt.AltModifier | Qt.ShiftModifier
RC = os.path.expanduser("~/.config/kglobalshortcutsrc")


def gd(path, method, *args):
    out = sh(f"gdbus call --session {KG} --object-path {path} --method {method} " + " ".join(args))
    try:
        return ast.literal_eval(out.strip())[0] if out.strip() else None
    except Exception:
        return out


def comp_actions():
    r = gd(f"/component/{COMP}", "org.kde.kglobalaccel.Component.shortcutNames")
    return list(r) if isinstance(r, (list, tuple)) else []


def owner_of(hotkey):
    r = gd("/kglobalaccel", "org.kde.KGlobalAccel.action", str(hotkey_to_int(hotkey)))
    return list(r) if isinstance(r, (list, tuple)) else []


def invoke(action):
    gd(f"/component/{COMP}", "org.kde.kglobalaccel.Component.invokeShortcut", f"'{action}'")


def press(edit, key, mods=MODS):
    QTest.keyClick(edit, key, mods)
    pump(0.3)


tmp = tempfile.mkdtemp(prefix="sb_hk_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, "xdg")
rc_backup = os.path.join(tmp, "kglobalshortcutsrc.bak")
shutil.copy2(RC, rc_backup)
parts = None
try:
    with NullSink("sbtest_hk"):
        qa = QApplication(sys.argv)
        parts = sbapp.build(config_path=os.path.join(tmp, "cfg"), start_router=False)
        lib, eng, ctrl, win = parts.library, parts.engine, parts.hotkeys, parts.window
        win.resize(1400, 850)
        win.show()
        check("controller available (KGlobalAccel reachable)", ctrl.is_available())
        wait_for(lambda: qt_device_id("sbtest_hk"), 3)
        lib.update_settings(monitor_device=qt_device_id("sbtest_hk"), monitor_volume=0.5,
                            mic_enabled=False)
        a = lib.add_sound(make_tone(os.path.join(tmp, "a.wav"), 440, 3.0), "Suono A").id
        b = lib.add_sound(make_tone(os.path.join(tmp, "b.wav"), 660, 3.0), "Suono B").id
        pump(1.0)

        # --- capture through the real UI (grid tile hotkey line -> detail panel field)
        win.edit_hotkey(a)
        pump(0.2)
        edit_play = win.detail.hotkey_edit("hotkey_play")
        check("capture started from the tile", edit_play.is_capturing())
        check("KDE global shortcuts blocked while capturing", ctrl.is_capturing())
        press(edit_play, Qt.Key_Control, Qt.ControlModifier)  # modifier alone: no commit
        check("modifier alone does not commit", lib.get(a).hotkey_play is None and edit_play.is_capturing())
        press(edit_play, Qt.Key_F7)
        check("Ctrl+Alt+Shift+F7 saved for A (play)", lib.get(a).hotkey_play == "Ctrl+Alt+Shift+F7",
              str(lib.get(a).hotkey_play))
        check("capture ended, KDE shortcuts unblocked", not edit_play.is_capturing() and not ctrl.is_capturing())
        wait_for(lambda: f"play/{a}" in comp_actions(), 3)
        check("registered in KGlobalAccel", f"play/{a}" in comp_actions(), str(comp_actions()))
        own = owner_of("Ctrl+Alt+Shift+F7")
        check("KDE maps the key to our action with Italian name",
              own[:2] == [COMP, f"play/{a}"] and "Riproduci: Suono A" in own, str(own))

        # --- simulated press -> real engine plays on the test sink
        t0 = time.monotonic()
        invoke(f"play/{a}")
        ok = wait_for(lambda: eng.is_playing(a), 2)
        check("hotkey press plays the sound", ok, f"{(time.monotonic() - t0) * 1000:.0f} ms incl. gdbus")
        pump(0.15)
        check("stream goes to the test sink", "sbtest_hk" in sink_targets(), str(sink_targets()))

        # --- stop key from the detail panel
        edit_stop = win.detail.hotkey_edit("hotkey_stop")
        edit_stop.start_capture(); pump(0.1)
        press(edit_stop, Qt.Key_F8)
        check("Ctrl+Alt+Shift+F8 saved for A (stop)", lib.get(a).hotkey_stop == "Ctrl+Alt+Shift+F8")
        wait_for(lambda: f"stop/{a}" in comp_actions(), 3)
        invoke(f"stop/{a}")
        check("stop hotkey stops the sound", wait_for(lambda: not eng.is_playing(a), 2))

        # --- stop all from the settings page
        win.show_page(1); pump(0.2)
        edit_all = win.settings_page.hk_stop_all.edit
        edit_all.start_capture(); pump(0.1)
        press(edit_all, Qt.Key_F9)
        check("Ferma tutto = Ctrl+Alt+Shift+F9", lib.settings.hotkey_stop_all == "Ctrl+Alt+Shift+F9")
        win.show_page(0); pump(0.2)
        wait_for(lambda: "stop_all" in comp_actions(), 3)
        eng.trigger(a); eng.trigger(b)
        wait_for(lambda: eng.is_playing(a) and eng.is_playing(b), 2)
        invoke("stop_all")
        check("stop-all hotkey stops everything", wait_for(lambda: not eng.playing_ids(), 2))

        # --- pause/resume from the settings page (one toggle key)
        win.show_page(1); pump(0.2)
        edit_pause = win.settings_page.hk_pause.edit
        edit_pause.start_capture(); pump(0.1)
        press(edit_pause, Qt.Key_F10)
        check("Pausa/Riprendi = Ctrl+Alt+Shift+F10", lib.settings.hotkey_pause == "Ctrl+Alt+Shift+F10")
        win.show_page(0); pump(0.2)
        check("pause action registered in KDE", wait_for(lambda: "pause" in comp_actions(), 3),
              str(comp_actions()))
        eng.trigger(a)
        wait_for(lambda: eng.is_playing(a), 2)
        invoke("pause")
        check("pause hotkey pauses", wait_for(eng.is_paused, 2) and eng.is_playing(a))
        check("toolbar button reads Riprendi", win.pause_btn.text() == "Riprendi")
        invoke("pause")
        check("pause hotkey again resumes", wait_for(lambda: not eng.is_paused(), 2))
        eng.stop_all(); pump(0.3)

        # --- conflicts are refused, nothing stolen
        win.edit_hotkey(b); pump(0.2)
        press(edit_play, Qt.Key_F7)  # already A's play key
        check("in-app conflict refused", lib.get(b).hotkey_play is None and edit_play.is_capturing())
        kwin_owner = owner_of("Meta+D")
        if kwin_owner and kwin_owner[0] != COMP:
            press(edit_play, Qt.Key_D, Qt.MetaModifier)
            check("system conflict (Meta+D) refused", lib.get(b).hotkey_play is None, str(kwin_owner[:2]))
            check("KDE's own Meta+D untouched", owner_of("Meta+D")[:2] == kwin_owner[:2])
        else:
            print("INFO: Meta+D not bound on this system, system-conflict check skipped")

        # --- Esc while capturing cancels capture only (does not stop all sounds)
        eng.trigger(a); wait_for(lambda: eng.is_playing(a), 2)
        QTest.keyClick(edit_play, Qt.Key_Escape); pump(0.3)
        check("Esc cancels capture", not edit_play.is_capturing() and not ctrl.is_capturing())
        check("Esc during capture did not stop sounds", eng.is_playing(a))
        eng.stop_all(); pump(0.3)

        # --- master toggle
        win.hotkeys_btn.click(); pump(0.5)
        check("toolbar toggle disables hotkeys", lib.settings.hotkeys_enabled is False)
        invoke(f"play/{a}"); pump(0.6)
        check("disabled: press does nothing", not eng.is_playing(a))
        win.hotkeys_btn.click(); pump(0.5)
        check("toolbar toggle re-enables", lib.settings.hotkeys_enabled is True)
        invoke(f"play/{a}")
        check("re-enabled: press plays", wait_for(lambda: eng.is_playing(a), 2))
        eng.stop_all(); pump(0.3)

        # --- rename / remove keep KDE in sync
        lib.update_sound(a, name="Suono Alfa"); pump(0.6)
        check("rename updates KDE name", "Riproduci: Suono Alfa" in owner_of("Ctrl+Alt+Shift+F7"),
              str(owner_of("Ctrl+Alt+Shift+F7")))
        lib.remove_sound(a); pump(0.8)
        acts = comp_actions()
        check("deleting the sound unregisters its keys",
              f"play/{a}" not in acts and f"stop/{a}" not in acts, str(acts))
        check("freed key no longer owned by us", owner_of("Ctrl+Alt+Shift+F7")[:1] != [COMP])

        win.grab().save(os.path.join(tmp, "hk.png"))
        t0 = time.monotonic()
        parts.shutdown()
        check("shutdown fast", time.monotonic() - t0 < 1.5, f"{time.monotonic() - t0:.2f}s")
        parts = None
finally:
    if parts is not None:
        parts.shutdown()
    # remove every test action, then the component disappears
    for act in comp_actions():
        gd("/kglobalaccel", "org.kde.KGlobalAccel.unregister", f"'{COMP}'", f"'{act}'")
    pump(0.5)
    check("test component fully removed", not comp_actions())
    wait_for(lambda: f"[{COMP}]" not in open(RC).read(), 8)
    check("no test group left in kglobalshortcutsrc", f"[{COMP}]" not in open(RC).read())
    same = open(RC).read() == open(rc_backup).read()
    check("user's kglobalshortcutsrc identical to before", same,
          "" if same else sh(f"diff '{rc_backup}' '{RC}' | head -20"))
    shutil.rmtree(tmp, ignore_errors=True)
sys.exit(summary())
