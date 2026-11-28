"""Hotkey fields in config: normalization, validation, in-app conflicts, persistence."""
import json
import os
import sys
import tempfile

from _util import check, make_tone, summary

from PySide6.QtCore import QCoreApplication  # noqa: E402

app = QCoreApplication([])
from soundboard.config import Library, normalize_hotkey  # noqa: E402


def raises(f):
    try:
        f()
        return None
    except ValueError as e:
        return str(e)


check("alt+f12 -> Alt+F12", normalize_hotkey("alt+f12") == "Alt+F12")
check("ctrl+shift+1 normalized", normalize_hotkey("ctrl+shift+1") == "Ctrl+Shift+1")
check("F9 alone ok", normalize_hotkey("F9") == "F9")
check("empty -> None", normalize_hotkey("  ") is None and normalize_hotkey(None) is None)
check("multi-chord rejected", raises(lambda: normalize_hotkey("Ctrl+K, Ctrl+C")))
check("bare modifier rejected", raises(lambda: normalize_hotkey("Alt")) or raises(lambda: normalize_hotkey("Ctrl+")))
check("garbage rejected", raises(lambda: normalize_hotkey("Ctrl+Pippo")))
d = tempfile.mkdtemp()
wav = make_tone(os.path.join(d, "a.wav"), 440, 0.2)
lib = Library(os.path.join(d, "cfg"))
a = lib.add_sound(wav, "A").id
b = lib.add_sound(wav, "B").id
lib.update_sound(a, hotkey_play="alt+f12", hotkey_stop="Alt+F11")
check("stored normalized", lib.get(a).hotkey_play == "Alt+F12" and lib.get(a).hotkey_stop == "Alt+F11")
e = raises(lambda: lib.update_sound(b, hotkey_play="Alt+F12")); check("duplicate rejected", e, e)
e = raises(lambda: lib.update_sound(b, hotkey_play="F5", hotkey_stop="F5")); check("play==stop rejected", e, e)
e = raises(lambda: lib.update_settings(hotkey_stop_all="Alt+F11")); check("stop_all clash rejected", e, e)
lib.update_settings(hotkey_stop_all="Alt+F9")
e = raises(lambda: lib.update_sound(b, hotkey_stop="alt+f9")); check("clash with stop_all rejected", e, e)
lib.update_sound(a, hotkey_play="Alt+F12")
check("re-setting own key ok", lib.get(a).hotkey_play == "Alt+F12")
lib.update_sound(a, hotkey_play=None)
lib.update_sound(b, hotkey_play="Alt+F12")
check("freed key reusable", lib.get(b).hotkey_play == "Alt+F12")
check("hotkey_owner", lib.hotkey_owner("alt+f12") == "«B» (riproduci)", lib.hotkey_owner("alt+f12"))
lib.update_settings(hotkeys_enabled=False)
lib.flush()
lib2 = Library(os.path.join(d, "cfg"))
check("persisted", lib2.get(b).hotkey_play == "Alt+F12" and lib2.settings.hotkey_stop_all == "Alt+F9"
      and lib2.settings.hotkeys_enabled is False)
data = json.load(open(lib2.config_file))
data["sounds"][0]["hotkey_play"] = "Ctrl+K, Ctrl+C"
data["settings"]["hotkey_stop_all"] = 42
json.dump(data, open(lib2.config_file, "w"))
lib3 = Library(os.path.join(d, "cfg"))
check("bad stored values tolerated", lib3.get(a).hotkey_play is None and lib3.settings.hotkey_stop_all is None)
sys.exit(summary())
