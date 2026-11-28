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

# Out-of-range numbers (Python's json accepts Infinity/1e400/huge ints) fall back to the default.
big = 10 ** 400
data["sounds"][0].update(volume=big, gain_db=float("inf"), trim_start_ms=big, trim_end_ms=float("inf"),
                         fade_in_ms=float("-inf"), fade_out_ms=1e400)
data["settings"].update(monitor_volume=float("inf"), mic_volume=big)
with open(lib2.config_file, "w") as fh:
    fh.write(json.dumps(data).replace("1e400", "Infinity"))
lib4 = Library(os.path.join(d, "cfg"))
s4 = lib4.get(a)
check("overflowing/infinite stored values tolerated", s4.volume == 1.0 and not s4.has_edits()
      and lib4.settings.monitor_volume == 0.8 and lib4.settings.mic_volume == 0.8, str(s4))
check("infinite/huge edit values rejected", raises(lambda: lib4.update_sound(a, gain_db=float("inf")))
      and raises(lambda: lib4.update_sound(a, trim_start_ms=big))
      and raises(lambda: lib4.update_sound(a, fade_in_ms=float("inf"))))

# "sounds" / "settings" of the wrong type: treated as empty, no crash.
for bad in (5, True, "x", {"k": 1}):
    with open(lib2.config_file, "w") as fh:
        json.dump({"version": 1, "settings": bad, "sounds": bad}, fh)
    try:
        lb = Library(os.path.join(d, "cfg"))
        ok = lb.sounds == [] and lb.settings.view_mode == "grid"
    except Exception as exc:  # noqa: BLE001
        ok = f"{type(exc).__name__}: {exc}"
    check(f"non-list sounds / non-dict settings tolerated ({bad!r})", ok is True, str(ok))

# Read error (not a parse error) on an existing config: file left untouched, never overwritten.
rd = os.path.join(d, "ro")
lr = Library(rd)
lr.add_sound(wav, "Keep")
lr.flush()
before = open(lr.config_file, "rb").read()
if os.geteuid() != 0:
    os.chmod(lr.config_file, 0)
    lr2 = Library(rd)
    lr2.add_sound(wav, "New")
    lr2.update_settings(view_mode="list")
    lr2.flush()
    os.chmod(lr2.config_file, 0o644)
    check("unreadable config: untouched, not backed up, not overwritten",
          open(lr2.config_file, "rb").read() == before and os.listdir(rd) == ["config.json"],
          str(os.listdir(rd)))
check("corrupt config still moved aside", (open(lr.config_file, "w").write("{not json"), True)
      and Library(rd).sounds == [] and any(n.startswith("config.json.bak-") for n in os.listdir(rd)))

# Icon path from another home: the copy in this config's icons dir is used.
import shutil  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
png = os.path.join(d, "i.png")
img = QImage(8, 8, QImage.Format.Format_RGB32)
img.fill(0xff0000)
img.save(png)
src = os.path.join(d, "home1")
li = Library(src)
ia = li.add_sound(wav, "WithIcon").id
ib = li.add_sound(wav, "NoIcon").id
li.set_icon(ia, png)
li.set_icon(ib, png)
li.set_icon(ib, None)
li.flush()
dst = os.path.join(d, "home2")
shutil.copytree(src, dst)
shutil.rmtree(src)
open(os.path.join(dst, "icons", f"{ib}.png"), "wb").write(open(png, "rb").read())  # stray file
lc = Library(dst)
check("icon found in the current icons dir", lc.get(ia).icon == os.path.join(dst, "icons", f"{ia}.png"),
      str(lc.get(ia).icon))
check("sound without icon stays without", lc.get(ib).icon is None)

# Content-Disposition filename* with a charset that raises UnicodeError (web_import).
from soundboard.web_import import filename_from_content_disposition  # noqa: E402
check("filename* with idna/undefined charset", all(
    filename_from_content_disposition(f"attachment; filename*={cs}''%41b.mp3") == "Ab.mp3"
    for cs in ("idna", "undefined", "utf-8", "nonexistent")))
sys.exit(summary())
