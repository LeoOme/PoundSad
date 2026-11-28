"""Hotkey text <-> KGlobalAccel int round trip, for the formats the UI can produce."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6.QtCore import QCoreApplication
app = QCoreApplication([])
from soundboard.config import normalize_hotkey
from soundboard.hotkeys import hotkey_to_int, int_to_hotkey
bad = 0
for k in ["Alt+F12", "!", "Shift+A", "Num+5", "Ctrl+Num+5", "Meta+Shift+Tab", "F9",
          "Ctrl+Alt+Shift+F7", "Alt+Ins", "Ctrl+Media Play", "Ctrl+è", "Alt+ò"]:
    try:
        n = normalize_hotkey(k); i = hotkey_to_int(n); back = int_to_hotkey(i)
        ok = back == n; bad += not ok
        print(f"{k!r:22} norm={n!r:20} int={i!r:12} back={back!r:20} {'OK' if ok else 'MISMATCH'}")
    except Exception as e:
        bad += 1; print(f"{k!r:22} ERROR {type(e).__name__}: {e}")
sys.exit(1 if bad else 0)
