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

# Forward compatibility: keys written by a newer version survive a save of this one.
fd = os.path.join(d, "newer")
os.makedirs(fd)
newer = {"version": 99, "future_top": {"a": 1},
         "settings": {"view_mode": "list", "future_setting": [1, 2], "monitor_volume": 0.5},
         "sounds": [{"id": "s1", "name": "One", "path": wav, "future_field": {"x": True},
                     "volume": 0.4, "loop": True},
                    {"id": "s2", "name": "Two", "path": wav, "other_future": 3},
                    {"id": "s1", "name": "Dup id", "path": wav, "dup_future": "d"}]}
with open(os.path.join(fd, "config.json"), "w") as fh:
    json.dump(newer, fh)
import contextlib  # noqa: E402
import io  # noqa: E402
err = io.StringIO()
with contextlib.redirect_stderr(err):
    lf = Library(fd)
check("newer config version: one warning on stderr", err.getvalue().count("\n") == 1
      and "99" in err.getvalue(), repr(err.getvalue()))
dup_id = lf.sounds[2].id
lf.update_sound("s1", name="One renamed", volume=0.9)
lf.update_settings(view_mode="grid")
lf.remove_sound("s2")
lf.flush()
saved = json.load(open(lf.config_file))
s1 = next(e for e in saved["sounds"] if e["id"] == "s1")
check("newer version number kept on save", saved["version"] == 99, str(saved["version"]))
check("unknown top-level key kept", saved.get("future_top") == {"a": 1})
check("unknown settings key kept, known keys win",
      saved["settings"].get("future_setting") == [1, 2] and saved["settings"]["view_mode"] == "grid"
      and saved["settings"]["monitor_volume"] == 0.5, str(saved["settings"]))
check("unknown sound key kept, known keys win",
      s1.get("future_field") == {"x": True} and s1["name"] == "One renamed" and s1["volume"] == 0.9,
      str(s1))
check("removed sound: its unknown keys are dropped",
      len(saved["sounds"]) == 2 and not any("other_future" in e for e in saved["sounds"]))
dup = next(e for e in saved["sounds"] if e["id"] == dup_id)
check("sound with a duplicate id (new id) keeps its own unknown keys",
      dup_id != "s1" and dup.get("dup_future") == "d" and "future_field" not in dup, str(dup))
added = lf.add_sound(wav, "Fresh").id
lf.flush()
fresh = next(e for e in json.load(open(lf.config_file))["sounds"] if e["id"] == added)
import dataclasses  # noqa: E402
from soundboard.config import Sound  # noqa: E402
check("new sound has no unknown keys", set(fresh) == {f.name for f in dataclasses.fields(Sound)},
      str(sorted(fresh)))
err = io.StringIO()
with contextlib.redirect_stderr(err):
    lf2 = Library(fd)
check("reload: extras still there after a second round trip",
      lf2.get("s1").name == "One renamed" and (lf2.update_sound("s1", volume=0.3), lf2.flush(), True)
      and next(e for e in json.load(open(lf2.config_file))["sounds"] if e["id"] == "s1")
      .get("future_field") == {"x": True})
lc_err = io.StringIO()
with contextlib.redirect_stderr(lc_err):
    cur = Library(os.path.join(d, "cfg"))
    cur.update_settings(view_mode="list")
    cur.flush()
check("current-version config: no warning, version unchanged",
      lc_err.getvalue() == "" and json.load(open(cur.config_file))["version"] == 1, lc_err.getvalue())

# Web import: a server trickling bytes is aborted by the overall deadline, .part removed.
import http.server  # noqa: E402
import threading  # noqa: E402
import time as _time  # noqa: E402
from soundboard.web_import import WebImporter  # noqa: E402
from PySide6.QtCore import QEventLoop  # noqa: E402


class _Trickle(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", "100000")
        self.end_headers()
        try:
            for _ in range(200):
                self.wfile.write(b"\0")
                self.wfile.flush()
                _time.sleep(0.1)
        except OSError:
            pass

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Trickle)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
wd = os.path.join(d, "web")
os.makedirs(wd)
wlib = Library(os.path.join(d, "webcfg"))
wlib.update_settings(download_dir=wd)
imp = WebImporter(wlib, timeout_ms=5000, total_timeout_ms=1500)
wfail = []
imp.failed.connect(wfail.append)
t0 = _time.monotonic()
imp.import_url(f"http://127.0.0.1:{srv.server_address[1]}/slow.mp3")
saw_part = False
while not wfail and _time.monotonic() - t0 < 8:
    app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
    saw_part = saw_part or any(n.endswith(".part") for n in os.listdir(wd))
    _time.sleep(0.01)
elapsed = _time.monotonic() - t0
for _ in range(20):
    app.processEvents()
check("trickling download aborted by the overall deadline (not the inactivity timeout)",
      len(wfail) == 1 and 1.3 < elapsed < 4 and "slow" in wfail[0], f"{wfail} {elapsed:.1f}s")
check("deadline abort: .part file removed, slot freed, nothing added",
      saw_part and os.listdir(wd) == [] and imp.active_count() == 0 and wlib.sounds == [],
      f"saw_part={saw_part} {os.listdir(wd)} active={imp.active_count()}")
check("default overall deadline is 10 minutes",
      WebImporter(wlib).total_timeout_ms == 10 * 60_000)
srv.shutdown()

# ------------------------------------------------------------------ pitch / speed / reverse / effect (R5)
from soundboard.config import EDIT_DEFAULTS, EFFECTS  # noqa: E402

fd = tempfile.mkdtemp()
fwav = make_tone(os.path.join(fd, "fx.wav"), 440, 1.0)
flib = Library(os.path.join(fd, "cfg"))
f = flib.add_sound(fwav, "FX").id
check("fx: new sound has neutral pitch/speed/reverse/effect",
      all(getattr(flib.get(f), k) == EDIT_DEFAULTS[k] for k in
          ("pitch_semitones", "speed", "reverse", "effect", "effect_amount")))
for field, value in (("pitch_semitones", 3.0), ("speed", 1.5), ("reverse", True)):
    flib.update_sound(f, **{field: value})
    check(f"fx: {field} alone counts as an edit", flib.get(f).has_edits())
    flib.update_sound(f, **{field: EDIT_DEFAULTS[field]})
    check(f"fx: {field} back to neutral = no edit", not flib.get(f).has_edits())
# an effect needs both a name and an amount (the editor keeps the chosen effect at 0 %)
flib.update_sound(f, effect="robot")
check("fx: an effect at 0 % is kept but is no edit", flib.get(f).effect == "robot" and not flib.get(f).has_edits())
flib.update_sound(f, effect="", effect_amount=40)
check("fx: an amount without an effect is no edit", not flib.get(f).has_edits())
flib.update_sound(f, effect="robot", effect_amount=40)
check("fx: effect + amount is an edit", flib.get(f).has_edits())
flib.update_sound(f, effect="", effect_amount=0)
for field, value, want in (("pitch_semitones", 99, 12.0), ("pitch_semitones", -13.3, -12.0),
                           ("pitch_semitones", 3.3, 3.5), ("pitch_semitones", -0.2, 0.0),
                           ("speed", 0.1, 0.5), ("speed", 5, 2.0), ("speed", 1.234, 1.23),
                           ("effect_amount", 150, 100), ("effect_amount", -4, 0), ("effect_amount", 33.6, 34),
                           ("effect", None, ""), ("effect", "", "")):
    flib.update_sound(f, **{field: value})
    got = getattr(flib.get(f), field)
    check(f"fx: {field}={value!r} stored as {want!r}", got == want and type(got) is type(want), repr(got))
flib.update_sound(f, pitch_semitones=-0.2)
check("fx: -0.2 semitones rounds to +0.0, not -0.0", str(flib.get(f).pitch_semitones) == "0.0",
      str(flib.get(f).pitch_semitones))
for field, value in (("pitch_semitones", float("nan")), ("pitch_semitones", True), ("speed", "fast"),
                     ("speed", float("inf")), ("reverse", 1), ("effect", "chorus"), ("effect", 3),
                     ("effect_amount", None)):
    check(f"fx: {field}={value!r} refused", raises(lambda: flib.update_sound(f, **{field: value})))
flib.update_sound(f, pitch_semitones=-5.5, speed=0.75, reverse=True, effect="echo", effect_amount=60)
flib.flush()
again = Library(os.path.join(fd, "cfg")).get(f)
check("fx: saved and loaded back",
      (again.pitch_semitones, again.speed, again.reverse, again.effect, again.effect_amount)
      == (-5.5, 0.75, True, "echo", 60), str(again))
raw = json.load(open(os.path.join(fd, "cfg", "config.json")))
entry = next(e for e in raw["sounds"] if e["id"] == f)
entry.update(pitch_semitones="x", speed=9, reverse="yes", effect="chorus", effect_amount=1000)
json.dump(raw, open(os.path.join(fd, "cfg", "config.json"), "w"))
bad = Library(os.path.join(fd, "cfg")).get(f)
check("fx: bad values in config.json fall back or clamp, the sound still loads",
      (bad.pitch_semitones, bad.speed, bad.reverse, bad.effect, bad.effect_amount) == (0.0, 2.0, False, "", 100),
      str(bad))
old = os.path.join(fd, "old")
os.makedirs(old)
json.dump({"version": 1, "settings": {}, "sounds": [{"id": "o1", "name": "Old", "path": fwav, "gain_db": 3.0}]},
          open(os.path.join(old, "config.json"), "w"))
o = Library(old).get("o1")
check("fx: a 0.2.x config (no new keys) loads with neutral values",
      o is not None and o.gain_db == 3.0 and all(getattr(o, k) == EDIT_DEFAULTS[k] for k in
                                                  ("pitch_semitones", "speed", "reverse", "effect", "effect_amount")))
check("fx: EFFECTS lists the five planned effects",
      EFFECTS == ("echo", "telephone", "bass", "robot", "distortion"))
sys.exit(summary())
