"""End-to-end: the real Nagare host code (host/nagare_host/poundsad.py of a Nagare checkout)
against the real PoundSad import server, as the browser extension's "Invia a PoundSad" uses it.

    NAGARE_DIR=/path/to/nagare python3 tests/test_nagare_integration.py

Stable interface: Nagare's CI runs this exact command (path, name, NAGARE_DIR, exit status 0/1/2)
on every push. Any change to it must be announced on github.com/ilkebabbaro/nagare first. Here
it runs in .github/workflows/nagare.yml.

Skipped (exit 2) without NAGARE_DIR. Runs third-party code: point it only at a Nagare checkout
you trust. Everything runs in a private $XDG_RUNTIME_DIR with its own instance id, so a PoundSad
that is open on this desktop is never reached. No audio, PipeWire or KDE involved.
"""
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from _util import check, make_tone, summary, wait_for

NAGARE = os.environ.get("NAGARE_DIR", "")
if not (NAGARE and os.path.isfile(os.path.join(NAGARE, "host", "nagare_host", "poundsad.py"))):
    print("SKIP: set NAGARE_DIR to a Nagare checkout (1.1.0 or later) to run this test.")
    sys.exit(2)

TMP = tempfile.mkdtemp(prefix="sb_nag_", dir="/tmp" if os.path.isdir("/tmp") else None)
RUNTIME = os.path.join(TMP, "run")
os.makedirs(RUNTIME, mode=0o700)
os.environ.update({
    "QT_QPA_PLATFORM": "offscreen",
    "XDG_RUNTIME_DIR": RUNTIME,
    "XDG_CONFIG_HOME": os.path.join(TMP, "cfg"),
    "XDG_DATA_HOME": os.path.join(TMP, "data"),
    "XDG_DATA_DIRS": os.path.join(TMP, "share"),
    "SOUNDBOARD_INSTANCE_ID": f"test_nagare_{os.getpid()}",
})

from PySide6.QtWidgets import QApplication  # noqa: E402

from soundboard import __version__  # noqa: E402
from soundboard.config import Library  # noqa: E402
from soundboard.import_server import ImportServer  # noqa: E402

sys.path.insert(0, os.path.join(NAGARE, "host"))
from nagare_host import __version__ as nagare_version  # noqa: E402
from nagare_host import poundsad  # noqa: E402
from nagare_host.config import Config, Limits  # noqa: E402
from nagare_host.context import Context  # noqa: E402
from nagare_host.errors import POUNDSAD_CLOSED, POUNDSAD_REFUSED, HostError  # noqa: E402
from nagare_host.jobs import JobManager  # noqa: E402
from nagare_host.tools import Tools  # noqa: E402

print(f"Nagare {nagare_version} ({NAGARE}) <-> PoundSad {__version__}")
app = QApplication.instance() or QApplication(sys.argv)


def in_thread(fn, timeout: float = 30.0):
    """Nagare's calls block; run them in a thread while the Qt loop serves PoundSad."""
    box = {}

    def run():
        try:
            box["r"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["e"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    wait_for(lambda: not t.is_alive(), timeout)
    return box.get("r"), box.get("e")


def _swallow(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001
        pass


class StubJob:
    """What poundsad.deliver() needs of a Nagare job (same shape as Nagare's own tests)."""

    def __init__(self):
        self.updates, self.cancelled, self.hooks = [], False, []

    def update(self, **changes):
        self.updates.append(changes)

    def on_cancel(self, fn):
        if self.cancelled:
            fn()
            return lambda: None
        self.hooks.append(fn)
        return lambda: fn in self.hooks and self.hooks.remove(fn)

    def cancel(self):
        self.cancelled = True
        hooks, self.hooks = self.hooks, []
        for fn in hooks:
            fn()

    def outcome(self):
        return [u["poundsad"] for u in self.updates if "poundsad" in u][-1]


# ------------------------------------------------------------------ both sides
lib = Library(os.path.join(TMP, "cfg", "soundboard"))
DL = os.path.join(TMP, "Musica", "soundboard")
srv = ImportServer(lib, download_dir=DL)
imported = []
srv.imported.connect(lambda *a: imported.append(a))
check("PoundSad import server listens", srv.start())

config = Config(output_dir=Path(TMP) / "Scaricati" / "Nagare", work_dir=Path(TMP) / "work",
                data_dir=Path(TMP) / "nagare-data", tool_paths={}, limits=Limits())
config.ensure_dirs()
ctx = Context(config=config, tools=Tools(None, None, None, None), jobs=JobManager(lambda s: None, Limits()))
OUT = config.output_dir


def links_left() -> list:
    return [p.name for p in config.work_dir.iterdir() if p.name.startswith("poundsad-")]


# ------------------------------------------------------------------ status (the popup's check)
r, e = in_thread(lambda: poundsad.handle_status(ctx, {}))
check("status: running, PoundSad's version", e is None and r == {"installed": True, "running": True,
                                                                 "version": __version__}, repr(r or e))

# ------------------------------------------------------------------ manual send (button)
clip = make_tone(str(OUT / "Me at the zoo [jNQXAC9IVRw].mp3"), 440, 0.3)
r, e = in_thread(lambda: poundsad.handle_send(ctx, {"file": os.path.basename(clip), "title": "Me at the zoo"}))
check("send: answered with the sound's name", e is None and r == {"sound": {"name": "Me at the zoo"}}, repr(r or e))
s = next((x for x in lib.sounds if x.name == "Me at the zoo"), None)
check("send: sound in PoundSad's library, copied into its sound folder",
      s is not None and os.path.dirname(s.path) == DL and os.path.basename(s.path) == os.path.basename(clip)
      and os.path.isfile(s.path), repr(s))
check("send: the download stays in Nagare's folder", os.path.isfile(clip))
check("send: Nagare's private hard link is gone", links_left() == [], str(links_left()))
check("send: PoundSad's notice says 'Nagare', window not raised",
      wait_for(lambda: imported, 2) and imported[-1][2:] == ("Nagare", False), str(imported))

# ------------------------------------------------------------------ automatic send (end of a job)
files = [Path(make_tone(str(OUT / f"Concerto [abc] [clip 00m0{i}s-00m0{i + 2}s].opus"), 500 + 20 * i, 0.2))
         for i in range(1, 4)]
job = StubJob()
r, e = in_thread(lambda: poundsad.deliver(ctx, job, files, "Concerto"))
want = [f"Concerto · 00m0{i}s–00m0{i + 2}s" for i in range(1, 4)]
check("deliver: 3 files of one job, all added", e is None and job.outcome() == {"ok": True, "count": 3},
      f"{e!r} {job.updates[-1:]}")
check("deliver: names with the clip ranges, in order", [x.name for x in lib.sounds][-3:] == want,
      str([x.name for x in lib.sounds]))
check("deliver: no private link left", links_left() == [])

# ------------------------------------------------------------------ a refusal reaches Nagare's UI cleanly
empty = OUT / "Vuoto.mp3"
empty.write_bytes(b"")
job = StubJob()
in_thread(lambda: poundsad.deliver(ctx, job, [empty], "Vuoto"))
out = job.outcome()
msg = (out.get("error") or {}).get("message", "")
check("refusal: reported to Nagare, PoundSad's Italian message, without folders",
      out.get("ok") is False and out["error"]["code"] == POUNDSAD_REFUSED and "vuoto" in msg.lower()
      and "Vuoto.mp3" in msg and "/" not in msg, repr(out))

# ------------------------------------------------------------------ cancel while PoundSad copies
# A slow copy, realistically: the source is already open when the time passes (the .part file is
# opened right after it), so Nagare removing its private link must not break the copy.
import builtins  # noqa: E402
import soundboard.import_server as ims  # noqa: E402


def slow_open(file, mode="r", *a, **k):
    if mode == "xb":
        time.sleep(3)
    return builtins.open(file, mode, *a, **k)


ims.open = slow_open
slow = Path(make_tone(str(OUT / "Lento.mp3"), 700, 0.2))
job = StubJob()
threading.Timer(0.6, job.cancel).start()
t0 = time.monotonic()
r, e = in_thread(lambda: poundsad.deliver(ctx, job, [slow], "Lento"))
dt = time.monotonic() - t0
check("cancel: Nagare stops waiting at once (not after PoundSad's 3 s copy)",
      e is None and dt < 2.0 and job.outcome() == {"ok": False, "count": 0, "canceled": True},
      f"{dt:.2f}s {job.updates[-1:]} {e!r}")
check("cancel: PoundSad still finishes the copy it started",
      wait_for(lambda: any(x.name == "Lento" for x in lib.sounds), 6))
check("cancel: no private link left", wait_for(lambda: links_left() == [], 3), str(links_left()))

# cancel while the file still waits in PoundSad's queue (behind another copy): it is never opened,
# Nagare's link is gone, the import fails quietly (no error notice for a send the user cancelled)
first = Path(make_tone(str(OUT / "Primo.mp3"), 720, 0.2))
queued = Path(make_tone(str(OUT / "In coda.mp3"), 740, 0.2))
failed = []
srv.failed.connect(failed.append)
busy = StubJob()
t1 = threading.Thread(target=lambda: poundsad.deliver(ctx, busy, [first], "Primo"), daemon=True)
t1.start()
wait_for(lambda: srv._pending >= 1, 3)
from soundboard.import_client import PoundSadClient as OurClient  # noqa: E402
queued_link = Path(tempfile.mkdtemp(prefix="poundsad-", dir=config.work_dir)) / queued.name
os.link(queued, queued_link)
qc = OurClient().connect()
threading.Thread(target=lambda: _swallow(lambda: qc.import_file(str(queued_link), name="In coda",
                                                                source="Nagare")), daemon=True).start()
wait_for(lambda: srv._pending >= 2, 3)
qc.abort()                                   # what Nagare does on cancel...
shutil.rmtree(queued_link.parent)            # ...and then it removes its private link
qc.close()
wait_for(lambda: srv._pending == 0 and not t1.is_alive(), 10)
app.processEvents()
check("cancel while queued: not added, no error notice, no file left in the sound folder",
      not any(x.name == "In coda" for x in lib.sounds) and failed == []
      and not [f for f in os.listdir(DL) if f.startswith("In coda")], f"{failed} {os.listdir(DL)}")
check("…and the copy ahead of it was not disturbed", any(x.name == "Primo" for x in lib.sounds))
ims.open = builtins.open
del ims.open

# ------------------------------------------------------------------ PoundSad closed
srv.shutdown()
r, e = in_thread(lambda: poundsad.handle_status(ctx, {}))
check("closed: status says not running", e is None and r["running"] is False, repr(r or e))
r, e = in_thread(lambda: poundsad.handle_send(ctx, {"file": os.path.basename(clip), "title": "Me at the zoo"}))
check("closed: send fails with POUNDSAD_CLOSED, the file stays in Nagare's folder",
      isinstance(e, HostError) and e.code == POUNDSAD_CLOSED and os.path.isfile(clip), repr(e))

ctx.jobs.shutdown()
lib.flush()
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(summary())
