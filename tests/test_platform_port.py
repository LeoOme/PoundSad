"""Windows/macOS port, testable on Linux: platform paths, the virtual-cable router (fake devices),
the cable-mode UI, autostart through the Run key (fake winreg) and a LaunchAgent, the import
socket's per-OS address, macOS file-open events and the installers' smoke-test mode.

Safe while the user's own PoundSad runs: temp XDG_CONFIG_HOME/HOME, offscreen, own instance id,
no PipeWire router, a separate KGlobalAccel component, no audio is played.
"""
import os
import plistlib
import subprocess
import sys
import tempfile

from _util import PROJECT, check, pump, summary

TMP = tempfile.mkdtemp(prefix="sb_port_")
XDG = os.path.join(TMP, "xdg")
os.makedirs(XDG)
os.environ.update({
    "QT_QPA_PLATFORM": "offscreen",
    "XDG_CONFIG_HOME": XDG,
    "SOUNDBOARD_INSTANCE_ID": f"test_port_{os.getpid()}",
    "SOUNDBOARD_NO_ROUTER": "1",
    "SOUNDBOARD_HOTKEY_COMPONENT": "soundboard_test_port",
})

from soundboard import app as sbapp  # noqa: E402  (sets the audio env vars first)
from soundboard import autostart, import_client, platform_support as ps  # noqa: E402
from PySide6.QtCore import QObject, QUrl, Signal  # noqa: E402
from PySide6.QtGui import QFileOpenEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])

from fakes import build_library as _build_library  # noqa: E402


def build_library(tmpdir, n):
    os.makedirs(tmpdir, exist_ok=True)
    return _build_library(tmpdir, n)
from soundboard import device_router as dr  # noqa: E402
from soundboard.device_router import DeviceRouter, MicSource  # noqa: E402

# ---------------------------------------------------------------------- platform_support
check("config_root follows XDG_CONFIG_HOME", str(ps.config_root()) == XDG, str(ps.config_root()))
from soundboard.config import config_dir  # noqa: E402
check("config_dir = <root>/soundboard", str(config_dir()) == os.path.join(XDG, "soundboard"))
check("Linux: not frozen, no bundle dir", not ps.is_frozen() and ps.bundle_dir() is None)
check("app_command from source: python -m soundboard",
      ps.app_command() == [sys.executable, "-m", "soundboard"], str(ps.app_command()))
fake_ff = os.path.join(TMP, "my-ffmpeg")
open(fake_ff, "w").close()
os.environ[ps.FFMPEG_ENV] = fake_ff
check("ffmpeg_exe: $SOUNDBOARD_FFMPEG wins", ps.ffmpeg_exe() == fake_ff)
del os.environ[ps.FFMPEG_ENV]
check("ffmpeg_exe: falls back to PATH / 'ffmpeg'", os.path.basename(ps.ffmpeg_exe()) == "ffmpeg")

# frozen layout: <bundle>/ffmpeg/ffmpeg is found first
bundle = os.path.join(TMP, "bundle")
os.makedirs(os.path.join(bundle, "ffmpeg"))
open(os.path.join(bundle, "ffmpeg", "ffmpeg"), "w").close()
sys.frozen, sys._MEIPASS = True, bundle
try:
    check("frozen: bundled ffmpeg found", ps.ffmpeg_exe() == os.path.join(bundle, "ffmpeg", "ffmpeg"),
          ps.ffmpeg_exe())
    check("frozen: app_command is the executable itself", ps.app_command() == [os.path.abspath(sys.executable)])
finally:
    del sys.frozen, sys._MEIPASS

saved = (ps.IS_WINDOWS, ps.IS_LINUX)
ps.IS_WINDOWS, ps.IS_LINUX = True, False
try:
    name = ps.local_socket_name("soundboard-single-instance")
    check("Windows: socket name is a bare pipe name with the user tag",
          name == f"soundboard-single-instance-{ps.user_tag()}" and os.sep not in name, name)
    check("Windows: no runtime dir", ps.runtime_dir() is None)
finally:
    ps.IS_WINDOWS, ps.IS_LINUX = saved
check("Linux: socket in $XDG_RUNTIME_DIR when available",
      not os.environ.get("XDG_RUNTIME_DIR")
      or sbapp.socket_name().startswith(os.environ["XDG_RUNTIME_DIR"]), sbapp.socket_name())

# ---------------------------------------------------------------------- device router
check("cable_rank: VB-CABLE best, speakers none",
      dr.cable_rank("CABLE Input (VB-Audio Virtual Cable)") == 0
      and dr.cable_rank("Speakers (Realtek(R) Audio)") is None
      and dr.cable_rank("BlackHole 2ch") is not None)
check("recording side of VB-CABLE is CABLE Output",
      dr.recording_side_name("CABLE Input (VB-Audio Virtual Cable)") == "CABLE Output (VB-Audio Virtual Cable)")
check("recording side of BlackHole is itself", dr.recording_side_name("BlackHole 2ch") == "BlackHole 2ch")
check("recording side: any case, Hi-Fi Cable and CABLE-A..D",
      dr.recording_side_name("cable input (VB-Audio Virtual Cable)") == "cable output (VB-Audio Virtual Cable)"
      and dr.recording_side_name("Hi-Fi Cable Input (VB-Audio Hi-Fi Cable)")
      == "Hi-Fi Cable Output (VB-Audio Hi-Fi Cable)"
      and dr.recording_side_name("CABLE-A Input (VB-Audio Cable A)") == "CABLE-A Output (VB-Audio Cable A)"
      and dr.recording_side_name("CABLE INPUT") == "CABLE OUTPUT"
      and dr.recording_side_name("Voicemeeter Input (VB-Audio Voicemeeter VAIO)") == "Voicemeeter Out B1"
      and dr.recording_side_name("VB-Cable") == "VB-Cable")
check("convert_channels mono->stereo duplicates samples",
      dr.convert_channels(bytes([1, 0, 2, 0]), "h", 1, 2) == bytes([1, 0, 1, 0, 2, 0, 2, 0]))
check("convert_channels stereo->mono keeps the left channel",
      dr.convert_channels(bytes([1, 0, 9, 0, 2, 0, 9, 0]), "h", 2, 1) == bytes([1, 0, 2, 0]))
check("convert_channels ignores a partial frame",
      dr.convert_channels(bytes([1, 0, 9]), "h", 1, 2) == bytes([1, 0, 1, 0]))


class FakeDevices:
    def __init__(self):
        self.outs = [MicSource("spk", "Speakers (Realtek(R) Audio)", False),
                     MicSource("vm", "Voicemeeter Input (VB-Audio Voicemeeter VAIO)", True),
                     MicSource("cable", "CABLE Input (VB-Audio Virtual Cable)", True)]
        self.ins = [MicSource("mic", "Microphone (USB Audio)", False),
                    MicSource("cable-out", "CABLE Output (VB-Audio Virtual Cable)", True)]
        self._slot = None

    def outputs(self): return list(self.outs)
    def inputs(self): return list(self.ins)
    def qt_output(self, i): return None
    def qt_input(self, i): return None
    def connect_changes(self, slot): self._slot = slot

    def changed(self):
        self._slot()


lib = build_library(TMP, 2)
devs = FakeDevices()
router = DeviceRouter(lib, devices=devs, start_thread=False)
seen: list = []
router.device_changed.connect(seen.append)
router.start()
check("auto: VB-CABLE picked before Voicemeeter", router.device_id() == "cable", str(router.device_id()))
check("sink ready with a cable", router.is_sink_ready())
check("list_sources: cables first, speakers last",
      [s.name for s in router.list_sources()] == ["cable", "vm", "spk"],
      str([s.name for s in router.list_sources()]))
check("list_inputs: the cable's recording side is not offered as the voice",
      [s.name for s in router.list_inputs()] == ["mic"])
check("recording_side for the UI", router.recording_side() == "CABLE Output (VB-Audio Virtual Cable)")

lib.update_settings(mic_source="vm")
pump(0.3)
check("explicit choice wins", router.device_id() == "vm" and seen[-1:] == ["vm"], str(seen))
devs.outs = [o for o in devs.outs if o.name != "vm"]
devs.changed()
pump(0.3)
check("chosen device unplugged: no device (never another output)",
      router.device_id() is None and not router.is_sink_ready() and seen[-1:] == [None], str(seen))
lib.update_settings(mic_source=None)
pump(0.3)
check("back to automatic", router.device_id() == "cable")

check("passthrough off by default", router._pt_wanted is None)
lib.update_settings(mic_enabled=True, mic_passthrough="mic")
pump(0.3)
check("passthrough: mic -> cable while the mic output is on", router._pt_wanted == ("mic", "cable"),
      str(router._pt_wanted))
lib.update_settings(mic_passthrough="cable-out")
pump(0.3)
check("passthrough never records the cable itself", router._pt_wanted is None)
lib.update_settings(mic_passthrough="mic", mic_enabled=False)
pump(0.3)
check("passthrough stops with the mic output", router._pt_wanted is None)
lib.update_settings(mic_enabled=True)
pump(0.3)
devs.outs = [devs.outs[0]]   # only the speakers left
devs.changed()
pump(0.3)
check("no cable at all: no device, passthrough stopped",
      router.device_id() is None and router._pt_wanted is None)

# passthrough: reports of a replaced run are ignored (a late failure must not leave the mic on)
devs3 = FakeDevices()
lib3 = build_library(os.path.join(TMP, "pt"), 1)
router3 = DeviceRouter(lib3, devices=devs3, start_thread=False)
router3.start()
lib3.update_settings(mic_enabled=True, mic_passthrough="mic")
pump(0.3)
gen1 = router3._pt_gen
devs3.ins.append(MicSource("mic2", "Headset (USB)", False))
devs3.changed()
lib3.update_settings(mic_passthrough="mic2")     # changed while the first start is in flight
pump(0.3)
check("passthrough: new start, new generation",
      router3._pt_wanted == ("mic2", "cable") and router3._pt_gen > gen1, str(router3._pt_wanted))
router3._on_pt_failed(gen1, "late failure of the first start")
router3._on_pt_running(router3._pt_gen, True)
check("passthrough: a stale failure is ignored",
      router3._pt_wanted == ("mic2", "cable") and router3.passthrough_state() == (True, None)
      and not router3._retry.isActive(), str(router3.passthrough_state()))
router3._on_pt_running(gen1, False)
check("passthrough: a stale 'stopped' is ignored", router3.passthrough_state()[0] is True)
lib3.update_settings(mic_passthrough=None)       # "don't mix my microphone"
pump(0.3)
check("passthrough: turning it off stops it", router3._pt_wanted is None
      and router3.passthrough_state() == (False, None))

# passthrough: a run that dies is retried every time, with a growing delay
lib3.update_settings(mic_passthrough="mic")
pump(0.3)
router3._on_pt_running(router3._pt_gen, True)
delays = []
for _ in range(3):
    router3._on_pt_failed(router3._pt_gen, "stream died")
    delays.append(router3._retry.interval())
    check_running = router3.passthrough_state()
    router3._retry.stop()
    router3._retry_passthrough()                 # what the timer does
check("passthrough: retried after each failure, 2 s doubling",
      delays == [2000, 4000, 8000] and router3._pt_wanted == ("mic", "cable"), str(delays))
check("passthrough: the error is shown while it is down", check_running[0] is False
      and check_running[1] == "stream died", str(check_running))
router3._on_pt_running(router3._pt_gen, True)
router3._pt_started_at -= dr.STABLE_S              # it then ran for a while
router3._on_pt_failed(router3._pt_gen, "stream died")
check("passthrough: a long run resets the delay", router3._retry.interval() == 2000,
      str(router3._retry.interval()))
for _ in range(12):
    router3._on_pt_failed(router3._pt_gen, "stream died")
    router3._retry.stop()
    router3._retry_passthrough()
router3._on_pt_failed(router3._pt_gen, "stream died")
check("passthrough: delay capped at 60 s", router3._retry.interval() == dr.RETRY_MAX_MS)

# toasts: once per episode, not once per retry; the backoff isn't skipped by unrelated changes
toasts = []
router3.error.connect(toasts.append)
lib3.update_settings(mic_passthrough=None)
pump(0.3)
lib3.update_settings(mic_passthrough="mic")         # a new episode
pump(0.3)
for _ in range(4):
    router3._on_pt_running(router3._pt_gen, True)    # opens, then dies again
    router3._on_pt_failed(router3._pt_gen, "stream died")
    router3._retry.stop()
    router3._retry_passthrough()
check("passthrough: one toast for a run that keeps dying", len(toasts) == 1, str(toasts))
router3._on_pt_failed(router3._pt_gen, "stream died")
lib3.update_settings(mic_volume=0.3)                 # e.g. a volume slider
pump(0.3)
check("passthrough: a settings change doesn't skip the retry delay",
      router3._pt_wanted is None and router3._retry.isActive())
lib3.update_settings(mic_passthrough="mic2")         # the user picks another microphone
pump(0.3)
check("passthrough: a new choice starts now, with a fresh delay",
      router3._pt_wanted == ("mic2", "cable") and not router3._retry.isActive()
      and router3._pt_failures == 0)
router3._on_pt_failed(router3._pt_gen, "mic2 failed")
check("passthrough: a new choice gets its own toast", toasts[-1:] == ["mic2 failed"] and len(toasts) == 2,
      str(toasts))
router3.shutdown()


# passthrough worker: stream errors and a silent microphone stop the run and report it
class FakeStream:
    def __init__(self):
        self.st, self.err, self.stopped = dr.QtAudio.State.ActiveState, dr.QtAudio.Error.NoError, 0
    def state(self): return self.st
    def error(self): return self.err
    def stop(self): self.stopped += 1
    def deleteLater(self): pass


def armed_worker(gen):
    w = dr._Passthrough()
    w._gen, w._src, w._sink = gen, FakeStream(), FakeStream()
    w._in_io = w._out_io = object()
    got = {"failed": [], "running": []}
    w.failed.connect(lambda g, m: got["failed"].append((g, m)))
    w.running.connect(lambda g, on: got["running"].append((g, on)))
    return w, got


w, got = armed_worker(7)
w._sink.st = dr.QtAudio.State.IdleState
w._sink.err = dr.QtAudio.Error.UnderrunError
w._check_streams()
check("worker: an idle/underrun cable is normal", not got["failed"] and w._src is not None)
src = w._src
src.st, src.err = dr.QtAudio.State.StoppedState, dr.QtAudio.Error.IOError
w._check_streams()
check("worker: a stream error stops the run and reports it with its generation",
      len(got["failed"]) == 1 and got["failed"][0][0] == 7 and "smesso di funzionare" in got["failed"][0][1]
      and got["running"] == [(7, False)] and w._src is None and src.stopped == 1, str(got))
w, got = armed_worker(8)
w._last_data = dr.time.monotonic() - dr.STALL_S - 1
w._check_stall()
check("worker: no audio from the microphone for 3 s = dead stream", [g for g, _m in got["failed"]] == [8])
w, got = armed_worker(9)
w._last_data = dr.time.monotonic()
w._check_stall()
w.stop()
check("worker: our own stop is not a failure", not got["failed"] and got["running"] == [(9, False)])

# shutdown: the worker ends its thread itself
lib4 = build_library(os.path.join(TMP, "thr"), 1)
router4 = DeviceRouter(lib4, devices=FakeDevices())
thread4 = router4._thread
pump(0.05)
router4.shutdown()
check("shutdown: passthrough thread finished, not left behind",
      thread4.isFinished() and not dr._STUCK_THREADS and router4._thread is None)

# ---------------------------------------------------------------------- engine: mic device
from soundboard.audio_engine import INJECT_SINK_NAME, AudioEngine  # noqa: E402
eng_lib = build_library(os.path.join(TMP, "eng"), 1)
engine = AudioEngine(eng_lib)
check("engine: mic device defaults to the PipeWire sink", engine._mic_device_id == INJECT_SINK_NAME)
engine.set_mic_device("some-cable-id")
check("engine: set_mic_device switches the mic output",
      engine._mic_device_id == "some-cable-id" and engine._inject_ready is True)
check("engine: an absent cable is never replaced by another device", engine._inject_device() is None)
engine.set_mic_device(None)
check("engine: no cable -> no mic copy", engine._inject_ready is False and engine._inject_device() is None)
engine.shutdown()

# ---------------------------------------------------------------------- cable-mode UI
from soundboard.ui.panels import OutputController, SettingsPage  # noqa: E402
devs2 = FakeDevices()
lib2 = build_library(os.path.join(TMP, "ui"), 1)
router2 = DeviceRouter(lib2, devices=devs2, start_thread=False)
router2.start()
ctl = OutputController(lib2, router2)
check("controller: cable mode detected", ctl.is_cable_mode())
choices = ctl.source_choices()
check("source choices start with Automatic (current cable named)",
      choices[0][0] is None and "CABLE Input" in choices[0][1], str(choices[0]))
lib2.update_settings(mic_enabled=True)
pump(0.3)
text, level, tip = ctl.mic_status()
check("status with a cable: ok, names the recording side",
      level == "ok" and "CABLE Output" in tip, f"{text} / {tip}")
check("tray: mic action available", ctl.mic_available())
page = SettingsPage(ctl)
check("settings page: voice combo present, 'don't mix' + real mics only",
      page.voice_combo is not None and page.voice_combo.count() == 2
      and page.voice_combo.itemData(0) is None and page.voice_combo.itemData(1) == "mic",
      str([page.voice_combo.itemData(i) for i in range(page.voice_combo.count())]) if page.voice_combo else "none")
page.voice_combo.activated.emit(1)
pump(0.05)
check("choosing a voice stores mic_passthrough", lib2.settings.mic_passthrough == "mic")
devs2.outs = [devs2.outs[0]]
devs2.changed()
pump(0.3)
text, level, tip = ctl.mic_status()
check("status without any cable: warn and explains why", level == "warn" and "VB-CABLE" in tip, text)
check("no cable: tray mic action unavailable", not ctl.mic_available())
from soundboard.ui.panels import OutputController as _OC  # noqa: E402
from fakes import FakeRouter  # noqa: E402
check("Linux router: not cable mode", not _OC(lib2, FakeRouter()).is_cable_mode())

# ---------------------------------------------------------------------- autostart: Windows (fake winreg)
class FakeKey:
    def __init__(self, store): self.store = store
    def __enter__(self): return self
    def __exit__(self, *a): return False


class FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self): self.values = {}
    def OpenKey(self, root, sub, res, access): return FakeKey(self.values)
    def CreateKeyEx(self, root, sub, res, access): return FakeKey(self.values)

    def QueryValueEx(self, key, name):
        if name not in key.store:
            raise FileNotFoundError(name)
        return key.store[name], self.REG_SZ

    def SetValueEx(self, key, name, res, typ, value): key.store[name] = value

    def DeleteValue(self, key, name):
        if name not in key.store:
            raise FileNotFoundError(name)
        del key.store[name]


fake_reg = FakeWinreg()
autostart._winreg = fake_reg
saved = (ps.IS_WINDOWS, ps.IS_LINUX)
ps.IS_WINDOWS, ps.IS_LINUX = True, False
try:
    check("Windows autostart: off initially", not autostart.is_enabled())
    autostart.set_enabled(True)
    cmd = fake_reg.values.get(ps.WINDOWS_RUN_VALUE, "")
    check("Windows autostart: Run value written", autostart.is_enabled() and cmd.endswith(" --minimized"), cmd)
    check("Windows autostart from source: -c with the project folder on sys.path",
          " -c " in cmd and repr(os.path.realpath(PROJECT))[1:-1] in cmd, cmd)
    sys.frozen = True
    try:
        autostart.set_enabled(True)
        cmd = fake_reg.values[ps.WINDOWS_RUN_VALUE]
        check("Windows autostart frozen: just the exe + --minimized",
              cmd == autostart._win_quote(os.path.abspath(sys.executable)) + " --minimized", cmd)
    finally:
        del sys.frozen
    check("Windows: entry location names the Run key", "CurrentVersion\\Run\\PoundSad" in autostart.entry_location())
    autostart.set_enabled(False)
    check("Windows autostart: value removed", not autostart.is_enabled() and not fake_reg.values)
    autostart.set_enabled(False)
    check("Windows autostart: disabling twice is fine", not autostart.is_enabled())
finally:
    ps.IS_WINDOWS, ps.IS_LINUX = saved
    autostart._winreg = None
check("quote: spaces quoted, trailing backslash doubled inside quotes",
      autostart._win_quote(r"C:\Program Files\x\\") == '"C:\\Program Files\\x\\\\\\\\"'
      and autostart._win_quote("plain") == "plain", autostart._win_quote(r"C:\Program Files\x\\"))

# ---------------------------------------------------------------------- autostart: macOS LaunchAgent
home = os.path.join(TMP, "home")
os.makedirs(home)
saved_home = os.environ.get("HOME")
os.environ["HOME"] = home
saved = (ps.IS_MACOS, ps.IS_LINUX)
ps.IS_MACOS, ps.IS_LINUX = True, False
try:
    agent = autostart.launch_agent_path()
    check("macOS: LaunchAgent under ~/Library/LaunchAgents with the bundle id",
          str(agent) == os.path.join(home, "Library", "LaunchAgents", ps.MAC_BUNDLE_ID + ".plist"), str(agent))
    autostart.set_enabled(True)
    data = plistlib.loads(agent.read_bytes())
    check("macOS: agent runs the app --minimized at load",
          data.get("RunAtLoad") is True and data["ProgramArguments"][-1] == "--minimized"
          and data["Label"] == ps.MAC_BUNDLE_ID and autostart.is_enabled(), str(data))
    check("macOS from source: working directory = project", data.get("WorkingDirectory") == str(autostart.project_dir()))
    autostart.set_enabled(False)
    check("macOS: agent removed", not agent.exists() and not autostart.is_enabled())
finally:
    ps.IS_MACOS, ps.IS_LINUX = saved
    os.environ["HOME"] = saved_home or ""

# ---------------------------------------------------------------------- import socket address
saved_win = import_client.IS_WINDOWS
import_client.IS_WINDOWS = True
try:
    p = import_client.socket_path()
    check("Windows import address: per-user named pipe",
          p.startswith("\\\\.\\pipe\\poundsad-import-") and p.endswith(os.environ["SOUNDBOARD_INSTANCE_ID"]), p)
finally:
    import_client.IS_WINDOWS = saved_win
saved_platform, saved_rt = sys.platform, os.environ.pop("XDG_RUNTIME_DIR", None)
os.environ["TMPDIR"] = TMP
sys.platform = "darwin"
try:
    p = import_client.socket_path()
    check("macOS import address: $TMPDIR/poundsad/...", p and p.startswith(os.path.join(TMP, "poundsad")), str(p))
finally:
    sys.platform = saved_platform
    if saved_rt is not None:
        os.environ["XDG_RUNTIME_DIR"] = saved_rt

# ---------------------------------------------------------------------- macOS file-open events
class Stub(QObject):
    pass


class FakeImporter:
    def __init__(self): self.urls = []
    def import_url(self, u): self.urls.append(u)


class FakeTray:
    def __init__(self): self.shown = 0
    def show_window(self): self.shown += 1


class FakeWindow:
    def __init__(self): self.msgs, self.selected = [], []
    def show_message(self, text, level="info"): self.msgs.append((text, level))
    def select_sound(self, sid): self.selected.append(sid)


lib3 = build_library(os.path.join(TMP, "open"), 0)
flt = sbapp._FileOpenFilter(app)
QApplication.sendEvent(app, QFileOpenEvent(QUrl("soundpad://sound/url/https://example.org/a.mp3")))
check("file-open before launch: queued", flt.pending_uri() == "soundpad://sound/url/https://example.org/a.mp3")


class Parts:
    pass


parts = Parts()
parts.library, parts.importer, parts.tray, parts.window = lib3, FakeImporter(), FakeTray(), FakeWindow()
flt.attach(parts)
check("queued link imported once attached", parts.importer.urls == ["soundpad://sound/url/https://example.org/a.mp3"])
from _util import make_tone  # noqa: E402
wav = make_tone(os.path.join(TMP, "dropped.wav"), 330, 0.2)
QApplication.sendEvent(app, QFileOpenEvent(QUrl.fromLocalFile(wav)))
check("file dropped on the Dock icon: added and selected",
      len(lib3.sounds) == 1 and parts.window.selected == [lib3.sounds[0].id] and parts.tray.shown >= 2,
      f"{len(lib3.sounds)} {parts.window.selected}")
app.removeEventFilter(flt)

# ---------------------------------------------------------------------- smoke-test mode (installers' CI)
out_file = os.path.join(TMP, "smoke.txt")
env = dict(os.environ, SOUNDBOARD_SMOKE_TEST="1", SOUNDBOARD_SMOKE_TEST_OUT=out_file,
           SOUNDBOARD_INSTANCE_ID=f"test_port_smoke_{os.getpid()}", PYTHONPATH=PROJECT)
r = subprocess.run([sys.executable, "-m", "soundboard"], cwd=TMP, env=env, capture_output=True,
                   text=True, timeout=60)
line = open(out_file).read().strip() if os.path.exists(out_file) else ""
check("smoke test: exit 0 and 'SMOKE OK' in stdout and in the out file",
      r.returncode == 0 and "SMOKE OK" in r.stdout and line.startswith("SMOKE OK"),
      f"rc={r.returncode} {line!r} {r.stderr[-400:]!r}")
check("smoke test: used a temporary config (nothing written to this test's XDG_CONFIG_HOME)",
      not os.path.exists(os.path.join(XDG, "soundboard", "config.json")))

# ---------------------------------------------------------------------- --quit (installers)
import time  # noqa: E402
qenv = dict(os.environ, SOUNDBOARD_INSTANCE_ID=f"test_port_quit_{os.getpid()}", PYTHONPATH=PROJECT,
            SOUNDBOARD_NO_IMPORT_SERVER="1", XDG_CONFIG_HOME=os.path.join(TMP, "quitcfg"))
t0 = time.monotonic()
r = subprocess.run([sys.executable, "-m", "soundboard", "--quit"], cwd=TMP, env=qenv,
                   capture_output=True, text=True, timeout=30)
check("--quit without an instance: exit 0 at once, no GUI",
      r.returncode == 0 and time.monotonic() - t0 < 10, f"rc={r.returncode} {r.stderr[-300:]!r}")
inst = subprocess.Popen([sys.executable, "-m", "soundboard"], cwd=TMP, env=qenv,
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
try:
    from PySide6.QtNetwork import QLocalSocket  # noqa: E402
    sock_name = None
    os.environ["SOUNDBOARD_INSTANCE_ID"], saved_id = qenv["SOUNDBOARD_INSTANCE_ID"], os.environ["SOUNDBOARD_INSTANCE_ID"]
    sock_name = sbapp.socket_name()
    os.environ["SOUNDBOARD_INSTANCE_ID"] = saved_id

    def listening():
        s = QLocalSocket()
        s.connectToServer(sock_name)
        ok = s.waitForConnected(200)
        s.abort()
        return ok

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and inst.poll() is None and not listening():
        time.sleep(0.2)
    r = subprocess.run([sys.executable, "-m", "soundboard", "--quit"], cwd=TMP, env=qenv,
                       capture_output=True, text=True, timeout=30)
    try:
        code = inst.wait(timeout=20)
    except subprocess.TimeoutExpired:
        code = None
    check("--quit with a running instance: it quits normally", r.returncode == 0 and code == 0,
          f"quit rc={r.returncode}, instance rc={code}")
finally:
    if inst.poll() is None:
        inst.kill()
        inst.wait()

sys.exit(summary())
