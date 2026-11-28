"""Non-destructive edit fields and tray settings in config: validation, persistence, tolerance."""
import json
import os
import sys
import tempfile

from _util import check, make_tone, summary

from PySide6.QtCore import QCoreApplication  # noqa: E402

app = QCoreApplication([])
from soundboard.config import Library  # noqa: E402


def raises(f):
    try:
        f()
        return None
    except ValueError as e:
        return str(e)


d = tempfile.mkdtemp()
wav = make_tone(os.path.join(d, "a.wav"), 440, 2.0)
lib = Library(os.path.join(d, "cfg"))
a = lib.add_sound(wav, "A").id
check("new sound has no edits", not lib.get(a).has_edits())
lib.update_sound(a, trim_start_ms=250, trim_end_ms=1500.4, fade_in_ms=100, fade_out_ms=300,
                 gain_db=3.456, normalize=True)
s = lib.get(a)
check("edits stored", (s.trim_start_ms, s.trim_end_ms, s.fade_in_ms, s.fade_out_ms, s.gain_db, s.normalize)
      == (250, 1500, 100, 300, 3.46, True), str(s))
check("has_edits", s.has_edits())
lib.update_sound(a, gain_db=99)
check("gain clamped to +20 dB", lib.get(a).gain_db == 20.0)
check("negative rejected", raises(lambda: lib.update_sound(a, fade_in_ms=-5)))
check("too short selection rejected", raises(lambda: lib.update_sound(a, trim_start_ms=1490)))
check("bad type rejected", raises(lambda: lib.update_sound(a, normalize="yes")))
check("original file untouched", os.path.getsize(wav) > 0 and os.path.exists(wav))
lib.update_sound(a, trim_start_ms=0, trim_end_ms=None, fade_in_ms=0, fade_out_ms=0, gain_db=0, normalize=False)
check("reset removes all edits", not lib.get(a).has_edits())
lib.update_sound(a, trim_start_ms=100, gain_db=-6)
lib.update_settings(start_minimized=False, close_to_tray=False)
lib.flush()
lib2 = Library(os.path.join(d, "cfg"))
check("edits persisted", lib2.get(a).trim_start_ms == 100 and lib2.get(a).gain_db == -6.0)
check("tray settings persisted", lib2.settings.start_minimized is False and lib2.settings.close_to_tray is False)
data = json.load(open(lib2.config_file))
data["sounds"][0].update(trim_start_ms="x", trim_end_ms=10, fade_in_ms=-1, gain_db=None)
json.dump(data, open(lib2.config_file, "w"))
lib3 = Library(os.path.join(d, "cfg"))
s3 = lib3.get(a)
check("bad stored edits tolerated", s3.trim_start_ms == 0 and s3.trim_end_ms == 10 or
      (s3.trim_end_ms is None and s3.fade_in_ms == 0 and s3.gain_db == 0.0), str(s3))
del data["sounds"][0]["trim_start_ms"]
for k in ("trim_end_ms", "fade_in_ms", "fade_out_ms", "gain_db", "normalize"):
    data["sounds"][0].pop(k, None)
json.dump(data, open(lib2.config_file, "w"))
check("old config without edit fields loads", not Library(os.path.join(d, "cfg")).get(a).has_edits())
sys.exit(summary())
