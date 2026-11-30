"""Windows/macOS: the real system backends that the other tests can only fake on Linux.

Run on the GitHub Actions Windows and macOS runners (.github/workflows/tests.yml):

    python tests/test_native_backends.py

* import socket: ImportServer + import_client over the real transport (Windows named pipe through
  ctypes, macOS UNIX socket + getpeereid), including abort() from another thread;
* the single-instance lock (msvcrt.locking / flock) refuses a second holder;
* global hotkeys: NativeHotkeyController with the real backend (RegisterHotKey thread / Carbon)
  registers, reports a key taken by another registration, releases on capture and shutdown;
* audio devices: DeviceRouter enumerates the real outputs/inputs without failing;
* start at login, only with CI=true (it writes the real Run key / LaunchAgent): on, off;
* the editor's effects (pitch, speed, reverse, every effect) decoded by this system's ffmpeg;
* the app's smoke-test mode from source.

Exit 2 ("SKIP") on Linux. Private config and instance id: a PoundSad that is open is untouched.
"""
import os
import subprocess
import sys
import tempfile
import threading
import wave

from _util import PROJECT, check, pump, summary, wait_for

if sys.platform not in ("win32", "darwin"):
    print("SKIP: Windows/macOS only (the Linux backends have their own tests).")
    sys.exit(2)

TMP = tempfile.mkdtemp(prefix="sb_native_")
os.environ.update({
    "QT_QPA_PLATFORM": "offscreen",
    "XDG_CONFIG_HOME": os.path.join(TMP, "cfg"),
    "SOUNDBOARD_INSTANCE_ID": f"test_native_{os.getpid()}",
})
if sys.platform == "darwin":
    # The runner's $TMPDIR is long: with the test instance id the socket path would pass the
    # 104-byte sun_path limit. A user's $TMPDIR + "poundsad/import.sock" is about 70 bytes.
    RUNTIME = tempfile.mkdtemp(prefix="sbn", dir="/tmp")
    os.chmod(RUNTIME, 0o700)
    os.environ["XDG_RUNTIME_DIR"] = RUNTIME     # short private path (sun_path is 104 bytes)

from soundboard import app as sbapp  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from soundboard import autostart, platform_support as ps  # noqa: E402
from soundboard.config import Library  # noqa: E402
from soundboard.import_client import PoundSadClient, PoundSadNotRunning, socket_path  # noqa: E402
from soundboard.import_server import ImportServer  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)
IN_CI = os.environ.get("CI", "").lower() == "true"


def in_thread(fn, timeout: float = 20.0):
    box = {}

    def run():
        try:
            box["r"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["e"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    wait_for(lambda: not t.is_alive(), timeout)
    return box.get("r"), box.get("e"), t


def write_wav(path: str, secs: float = 0.3) -> str:
    """Silence, stdlib only (the runner may have no ffmpeg on PATH)."""
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\0\0\0\0" * int(48000 * secs))
    return path


lib = Library(os.path.join(TMP, "lib"))

# ---------------------------------------------------------------------- import socket
path = socket_path()
check("import address exists for this system", bool(path), str(path))
r, e, _ = in_thread(lambda: PoundSadClient().hello())
check("nobody listening: PoundSadNotRunning", isinstance(e, PoundSadNotRunning), repr(e))
dl = os.path.join(TMP, "sounds")
srv = ImportServer(lib, download_dir=dl)
check("import server listens", srv.start() and srv.is_listening(), str(srv.path))
r, e, _ = in_thread(lambda: PoundSadClient().hello(client="native-test"))
check("hello over the real transport", e is None and isinstance(r, dict) and r.get("ok") is True, repr(e or r))
src = write_wav(os.path.join(TMP, "clip.wav"))
r, e, _ = in_thread(lambda: PoundSadClient().import_file(src, name="Clip", source="native-test"))
check("import over the real transport: sound added",
      e is None and r and r.get("name") == "Clip" and any(s.name == "Clip" for s in lib.sounds), repr(e or r))
check("copied into the sound folder", bool(r) and os.path.isfile(r.get("path", "")) and
      os.path.dirname(os.path.abspath(r.get("path", ""))) == os.path.abspath(dl), repr(r))

second = ImportServer(lib, download_dir=dl)
check("a second server never takes over a live address", not second.start())
second.shutdown()

# abort() from another thread while a request waits: the client must not hang.
client = PoundSadClient()
in_thread(client.connect)
box = {}


def blocked_read():
    try:
        client._read_line()   # nothing was sent: blocks until aborted
    except BaseException as exc:  # noqa: BLE001
        box["e"] = exc


t = threading.Thread(target=blocked_read, daemon=True)
t.start()
pump(0.3)
client.abort()
wait_for(lambda: not t.is_alive(), 5)
check("abort() interrupts a blocked read", not t.is_alive() and isinstance(box.get("e"), ConnectionAbortedError),
      repr(box.get("e")))
client.close()
srv.shutdown()
r, e, _ = in_thread(lambda: PoundSadClient().hello())
check("after shutdown: PoundSadNotRunning", isinstance(e, PoundSadNotRunning), repr(e))

# ---------------------------------------------------------------------- single-instance lock
lock_path = os.path.join(TMP, "instance.lock")
fd1 = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
fd2 = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
try:
    sbapp._lock_fd(fd1)
    ok1 = True
except OSError as exc:
    ok1 = exc
try:
    sbapp._lock_fd(fd2)
    second_err = None
except OSError as exc:
    second_err = exc
import errno  # noqa: E402
check("instance lock: first holder gets it", ok1 is True, repr(ok1))
check("instance lock: second holder refused with EWOULDBLOCK/EAGAIN",
      second_err is not None and second_err.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES),
      repr(second_err))
os.close(fd1)
os.close(fd2)

# ---------------------------------------------------------------------- global hotkeys
from soundboard.hotkeys_native import NativeHotkeyController  # noqa: E402


class Engine:
    def __init__(self): self.calls = []
    def trigger(self, sid): self.calls.append(("trigger", sid))
    def stop(self, sid): self.calls.append(("stop", sid))
    def stop_all(self): self.calls.append(("stop_all", None))


hk_lib = Library(os.path.join(TMP, "hk"))
snd = hk_lib.add_sound(write_wav(os.path.join(TMP, "hk.wav")), "Key")
KEY = "Ctrl+Alt+Shift+F11"
hk_lib.update_sound(snd.id, hotkey_play=KEY)
hk = NativeHotkeyController(hk_lib, Engine())
pump(0.5)
check("hotkey backend available", hk.is_available(), f"{hk.backend_name()}: {hk.unavailable_reason()}")
check("hotkey registered (no failed binding)", hk.is_available() and not hk.failed_bindings(),
      str(hk.failed_bindings()))
other = NativeHotkeyController(hk_lib, Engine())
pump(0.5)
check("a key we hold is reported as taken to another registration",
      bool(other.failed_bindings()) or bool(other.binding_problem(KEY)),
      f"{other.failed_bindings()} / {other.binding_problem(KEY)}")
other.shutdown()
hk.set_capturing(True)
pump(0.3)
probe = NativeHotkeyController(hk_lib, Engine())
pump(0.5)
check("while capturing, our keys are released", not probe.failed_bindings(), str(probe.failed_bindings()))
probe.shutdown()
pump(0.3)
hk.set_capturing(False)
pump(0.5)
check("after capture the key is ours again", not hk.failed_bindings(), str(hk.failed_bindings()))
hk.shutdown()
hk.shutdown()
check("shutdown twice is fine", True)

# ---------------------------------------------------------------------- audio devices
from soundboard.device_router import DeviceRouter  # noqa: E402
router = DeviceRouter(Library(os.path.join(TMP, "dev")))
router.start()
pump(0.5)
outs, ins = router.list_sources(), router.list_inputs()
check("device router enumerates real devices",
      isinstance(outs, list) and isinstance(ins, list), f"{len(outs)} outputs, {len(ins)} inputs: "
      + ", ".join(s.description for s in outs[:6]))
print(f"INFO cable found: {router.device_label()!r}")
router.shutdown()

# ---------------------------------------------------------------------- start at login (CI only)
if IN_CI:
    before = autostart.is_enabled()
    try:
        autostart.set_enabled(True)
        check("autostart: on", autostart.is_enabled(), autostart.entry_location())
        if sys.platform == "win32":
            cmd = autostart.windows_command()
            check("autostart: Run command ends with --minimized", cmd.endswith(" --minimized"), cmd)
        autostart.set_enabled(False)
        check("autostart: off", not autostart.is_enabled())
    finally:
        autostart.set_enabled(before)
else:
    print("INFO autostart checks skipped (they write the real entry; set CI=true to run them)")

# ---------------------------------------------------------------------- editor effects with this ffmpeg
import math  # noqa: E402
from array import array  # noqa: E402

from soundboard import audio_engine as ae  # noqa: E402
from soundboard.config import EDIT_DEFAULTS, EFFECTS  # noqa: E402

tone = os.path.join(TMP, "tone.wav")
with wave.open(tone, "wb") as w:
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(48000)
    w.writeframes(array("h", [int(8000 * math.sin(2 * math.pi * 440 * i / 48000))
                              for i in range(48000) for _ in (0, 1)]).tobytes())
print("INFO rubberband available:", "rubberband" in ae._ffmpeg_filters())
cases = [("pitch +12", {"pitch_semitones": 12.0}, 1.0), ("speed 2x", {"speed": 2.0}, 0.5),
         ("reverse", {"reverse": True}, 1.0)]
cases += [(f"effect {name}", {"effect": name, "effect_amount": 80}, None) for name in EFFECTS]
for label, edits, want_secs in cases:
    job = ae._EditedDecodeJob("n", tone, ae.normalize_edits({**EDIT_DEFAULTS, **edits}))
    job.start()
    wait_for(lambda: job.data is not None or job.error_message is not None, 60)
    n = len(bytes(job.data.data())) // 4 if job.data is not None else 0
    got = n / 48000
    ok = job.data is not None and n > 0 and (want_secs is None or abs(got - want_secs) < 0.1)
    check(f"editor {label}: decoded by this ffmpeg", ok, f"{got:.3f}s {job.error_message or ''}")

# ---------------------------------------------------------------------- smoke-test mode from source
if ps.ffmpeg_exe() != "ffmpeg" or os.environ.get(ps.FFMPEG_ENV):
    out_file = os.path.join(TMP, "smoke.txt")
    env = dict(os.environ, SOUNDBOARD_SMOKE_TEST="1", SOUNDBOARD_SMOKE_TEST_OUT=out_file,
               SOUNDBOARD_INSTANCE_ID=f"test_native_smoke_{os.getpid()}", PYTHONPATH=PROJECT)
    r = subprocess.run([sys.executable, "-m", "soundboard"], cwd=TMP, env=env, capture_output=True,
                       text=True, timeout=120)
    line = open(out_file).read().strip() if os.path.exists(out_file) else ""
    check("smoke test from source: SMOKE OK", r.returncode == 0 and line.startswith("SMOKE OK"),
          f"rc={r.returncode} {line!r} {r.stderr[-600:]!r}")
else:
    print("INFO smoke test skipped: no ffmpeg (set SOUNDBOARD_FFMPEG)")

sys.exit(summary())
