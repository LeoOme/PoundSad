"""HotkeyController robustness, without KDE: crash watchdog (setInactive after the process dies),
circuit breaker for a hung kglobalacceld, and the end of the UI capture at the 15 s unblock.

Never touches the user's session: it re-runs itself under ``dbus-run-session`` (a private bus)
with a fake kglobalaccel (this file with ``--fake``, PyGObject) under a test service name, and
the watchdog's ``gdbus`` is a stub that only logs its arguments.
"""
import os
import shutil
import sys

SERVICE = "org.example.PoundSadFakeKGlobalAccel"
COMP = "sbtest_watchdog"

if sys.argv[1:2] == ["--fake"]:
    # ------------------------------------------------------------------ fake kglobalaccel
    from gi.repository import Gio, GLib

    LOG = sys.argv[2]
    MAIN_XML = """<node><interface name="org.kde.KGlobalAccel">
     <method name="doRegister"><arg direction="in" type="as"/></method>
     <method name="unregister"><arg direction="in" type="s"/><arg direction="in" type="s"/>
      <arg direction="out" type="b"/></method>
     <method name="setInactive"><arg direction="in" type="as"/></method>
     <method name="blockGlobalShortcuts"><arg direction="in" type="b"/></method>
     <method name="setShortcut"><arg direction="in" type="as"/><arg direction="in" type="ai"/>
      <arg direction="in" type="u"/><arg direction="out" type="ai"/>
      <annotation name="org.qtproject.QtDBus.QtTypeName.In1" value="QList&lt;int&gt;"/>
      <annotation name="org.qtproject.QtDBus.QtTypeName.Out0" value="QList&lt;int&gt;"/></method>
     <method name="shortcut"><arg direction="in" type="as"/><arg direction="out" type="ai"/>
      <annotation name="org.qtproject.QtDBus.QtTypeName.Out0" value="QList&lt;int&gt;"/></method>
     <method name="isGlobalShortcutAvailable"><arg direction="in" type="i"/>
      <arg direction="in" type="s"/><arg direction="out" type="b"/></method>
     <method name="action"><arg direction="in" type="i"/><arg direction="out" type="as"/></method>
     <signal name="yourShortcutGotChanged"><arg type="as"/><arg type="ai"/></signal>
     <signal name="yourShortcutsChanged"><arg type="as"/><arg type="a(ai)"/></signal>
    </interface></node>"""
    COMP_XML = """<node><interface name="org.kde.kglobalaccel.Component">
     <method name="shortcutNames"><arg direction="out" type="as"/></method>
     <signal name="globalShortcutPressed"><arg type="s"/><arg type="s"/><arg type="x"/></signal>
    </interface></node>"""
    keys: dict = {}
    registered: set = set()

    def log(member, args):
        with open(LOG, "a") as f:
            f.write(f"{member} {args!r}\n")

    def on_main(conn, sender, path, iface, member, params, inv):
        a = params.unpack()
        log(member, a)
        if member == "doRegister":
            registered.add((a[0][0], a[0][1]))
            inv.return_value(None)
        elif member == "unregister":
            registered.discard((a[0], a[1]))
            keys.pop((a[0], a[1]), None)
            inv.return_value(GLib.Variant("(b)", (True,)))
        elif member in ("setInactive", "blockGlobalShortcuts"):
            inv.return_value(None)
        elif member == "setShortcut":
            keys[(a[0][0], a[0][1])] = list(a[1])
            inv.return_value(GLib.Variant("(ai)", (list(a[1]),)))
        elif member == "shortcut":
            inv.return_value(GLib.Variant("(ai)", (keys.get((a[0][0], a[0][1]), []),)))
        elif member == "isGlobalShortcutAvailable":
            free = all(a[0] not in k or c == a[1] for (c, _), k in keys.items())
            inv.return_value(GLib.Variant("(b)", (free,)))
        elif member == "action":
            owner = next(([c, act, c, act] for (c, act), k in keys.items() if a[0] in k), [])
            inv.return_value(GLib.Variant("(as)", (owner,)))
        else:
            inv.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", member)

    def on_comp(conn, sender, path, iface, member, params, inv):
        log(member, ())
        inv.return_value(GLib.Variant("(as)", ([act for c, act in registered if c == COMP],)))

    def on_bus(conn, _name):
        conn.register_object("/kglobalaccel", Gio.DBusNodeInfo.new_for_xml(MAIN_XML).interfaces[0],
                             on_main, None, None)
        conn.register_object("/component/" + COMP,
                             Gio.DBusNodeInfo.new_for_xml(COMP_XML).interfaces[0],
                             on_comp, None, None)

    Gio.bus_own_name(Gio.BusType.SESSION, SERVICE, Gio.BusNameOwnerFlags.NONE, on_bus,
                     lambda *_: print("READY", flush=True), None)
    GLib.MainLoop().run()
    sys.exit(0)

if os.environ.get("SB_TEST_PRIVATE_BUS") != "1":
    runner = shutil.which("dbus-run-session")
    if not runner:
        print("SKIP: dbus-run-session not found (needed for a private D-Bus session)")
        sys.exit(2)
    os.environ["SB_TEST_PRIVATE_BUS"] = "1"
    os.execv(runner, [runner, "--", sys.executable, os.path.abspath(__file__)])

# ---------------------------------------------------------------------- test (private bus)
import signal  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402

from _util import check, pump, summary, wait_for  # noqa: E402

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["SOUNDBOARD_HOTKEY_COMPONENT"] = COMP
tmp = tempfile.mkdtemp()
os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, "config")

# Stub gdbus first in PATH: the watchdog's calls are only logged.
stub_dir = os.path.join(tmp, "bin")
os.makedirs(stub_dir)
GDBUS_LOG = os.path.join(tmp, "gdbus.log")
with open(os.path.join(stub_dir, "gdbus"), "w") as f:
    f.write(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{GDBUS_LOG}"\n')
os.chmod(os.path.join(stub_dir, "gdbus"), 0o755)
os.environ["PATH"] = stub_dir + os.pathsep + os.environ["PATH"]

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication(sys.argv)
from soundboard.config import Library  # noqa: E402
from soundboard.hotkeys import HotkeyController  # noqa: E402


def gdbus_log() -> list[str]:
    try:
        with open(GDBUS_LOG) as f:
            return f.read().splitlines()
    except OSError:
        return []


def alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def tails_for(pid: int) -> list[int]:
    out = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/cmdline", "rb") as f:
                    args = f.read().split(b"\0")
            except OSError:
                continue
            if f"--pid={pid}".encode() in args:
                out.append(int(name))
    return out


def gone(pid: int, timeout=3.0) -> bool:
    end = time.monotonic() + timeout
    while alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    return not alive(pid)


# ===================================================== 1) watchdog, controller in this process
lib = Library(os.path.join(tmp, "cfg"))
ctrl = HotkeyController(lib, None)          # SERVICE not on the bus yet: unavailable
check("unavailable without the service", not ctrl.is_available())
ctrl._available = True
ctrl._applied = {"play/a": ("Alt+F1", "A", True), "stop/b": ("Alt+F2", "B", True),
                 "play/c": ("Alt+F3", "C", False)}
ctrl._update_inactive_watchdog()
pid1 = ctrl._inactive_wd_pid
check("watchdog spawned", pid1 > 0 and alive(pid1), str(pid1))
wait_for(lambda: tails_for(os.getpid()), 2)
check("watchdog waits for this PID", len(tails_for(os.getpid())) == 1, str(tails_for(os.getpid())))
ctrl._update_inactive_watchdog()
check("same actions: same watchdog", ctrl._inactive_wd_pid == pid1)
ctrl._applied["stop_all"] = ("Alt+F9", "S", True)
ctrl._update_inactive_watchdog()
pid2 = ctrl._inactive_wd_pid
def _state(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0]
    except OSError:
        return "-"


_old_gone = gone(pid1)
_ok = pid2 > 0 and pid2 != pid1 and _old_gone and alive(pid2)
check("actions changed: old watchdog killed, new one spawned", _ok,
      "" if _ok else f"pid1={pid1} gone={_old_gone} state1={_state(pid1)} pid2={pid2} state2={_state(pid2)}")
wait_for(lambda: len(tails_for(os.getpid())) == 1, 3)
check("exactly one watchdog per process", len(tails_for(os.getpid())) == 1, str(tails_for(os.getpid())))
ctrl._applied = {"play/c": ("Alt+F3", "C", False)}
ctrl._update_inactive_watchdog()
check("no active action: no watchdog", ctrl._inactive_wd_pid == 0 and gone(pid2))
ctrl._applied = {"play/a": ("Alt+F1", "A", True)}
ctrl._update_inactive_watchdog()
pid3 = ctrl._inactive_wd_pid
ctrl.shutdown()                              # clean exit (also what runs before os.execv)
check("shutdown kills the watchdog", pid3 > 0 and gone(pid3) and ctrl._inactive_wd_pid == 0)
wait_for(lambda: not tails_for(os.getpid()), 3)
check("no waiting tail left behind (os.execv keeps the PID)", not tails_for(os.getpid()))
time.sleep(0.3)
check("watchdog never fired while this process lives", not gdbus_log(), str(gdbus_log()))

# ===================================================== 2) watchdog fires after SIGKILL
child_src = f"""
import os, sys, time
sys.path.insert(0, {os.path.dirname(os.path.dirname(os.path.abspath(__file__)))!r})
from PySide6.QtCore import QCoreApplication
app = QCoreApplication([])
from soundboard.config import Library
from soundboard.hotkeys import HotkeyController
c = HotkeyController(Library({os.path.join(tmp, "cfg2")!r}), None, service="org.example.NotThere")
c._available = True
c._applied = {{"play/x": ("Alt+F1", "X", True), "stop_all": ("Alt+F9", "S", True),
              "play/off": ("Alt+F3", "O", False)}}
c._update_inactive_watchdog()
print(c._inactive_wd_pid, flush=True)
time.sleep(60)
"""
child = subprocess.Popen([sys.executable, "-c", child_src], stdout=subprocess.PIPE, text=True)
wd = int(child.stdout.readline().strip() or 0)
check("child: watchdog spawned", wd > 0 and alive(wd))
time.sleep(0.3)
check("child alive: nothing sent", not gdbus_log(), str(gdbus_log()))
child.send_signal(signal.SIGKILL)
child.wait()
end = time.monotonic() + 6
while len(gdbus_log()) < 2 and time.monotonic() < end:
    time.sleep(0.05)
lines = gdbus_log()
check("after SIGKILL: setInactive for each active action", len(lines) == 2
      and all("--method org.kde.KGlobalAccel.setInactive" in ln and "--timeout" in ln
              and "--dest org.example.NotThere" in ln and "--session" in ln for ln in lines)
      and any(f"['{COMP}', 'play/x'," in ln for ln in lines)
      and any(f"['{COMP}', 'stop_all'," in ln for ln in lines), "\n".join(lines))
check("inactive actions not touched", not any("play/off" in ln for ln in lines))
check("watchdog exits after firing", gone(wd))
open(GDBUS_LOG, "w").close()

# ===================================================== 3) fake kglobalaccel: circuit breaker
gi_python = None
for cand in (sys.executable, "/usr/bin/python3"):
    if cand and subprocess.run([cand, "-c", "from gi.repository import Gio"],
                               capture_output=True).returncode == 0:
        gi_python = cand
        break
if gi_python is None:
    print("SKIP part 3: PyGObject (gi) not available for the fake kglobalaccel")
    sys.exit(summary())

FAKE_LOG = os.path.join(tmp, "fake.log")
fake = subprocess.Popen([gi_python, os.path.abspath(__file__), "--fake", FAKE_LOG],
                        stdout=subprocess.PIPE, text=True)
check("fake kglobalaccel started", fake.stdout.readline().strip() == "READY")


def fake_calls(member=None) -> list[str]:
    try:
        with open(FAKE_LOG) as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    return [ln for ln in lines if member is None or ln.split(" ", 1)[0] == member]


from _util import make_tone  # noqa: E402

lib = Library(os.path.join(tmp, "cfg3"))
wav = make_tone(os.path.join(tmp, "tone.wav"), 440, 0.2)
ids = [lib.add_sound(wav, f"S{i}").id for i in range(5)]
for i, sid in enumerate(ids):
    lib.update_sound(sid, hotkey_play=f"Alt+F{i + 1}")
errors = []
t0 = time.monotonic()
ctrl = HotkeyController(lib, None, service=SERVICE)
check("responsive service: connect is quick", time.monotonic() - t0 < 1.0, f"{time.monotonic() - t0:.2f}s")
ctrl.error.connect(errors.append)
pump(0.5)
check("bindings applied", ctrl.is_available() and len(ctrl._applied) == 5 and not ctrl.failed_bindings(),
      f"{ctrl._applied} {ctrl.failed_bindings()}")
check("watchdog covers the 5 active actions",
      ctrl._inactive_wd_pid > 0 and len(ctrl._inactive_wd_actions) == 5)
check("no retry pending when KDE answers", not ctrl._retry_timer.isActive())

# hung service (SIGSTOP): one timeout, not one per binding
fake.send_signal(signal.SIGSTOP)
for i, sid in enumerate(ids):
    lib.update_sound(sid, hotkey_play=f"Alt+Shift+F{i + 1}")
ctrl._sync_timer.stop()
t0 = time.monotonic()
ctrl._sync()
dt = time.monotonic() - t0
check("hung service: sync gives up after one timeout", dt < 2.5, f"{dt:.2f}s")
check("hung service: retry scheduled", ctrl._retry_timer.isActive())
check("hung service: no bogus failures", not ctrl.failed_bindings() and not errors,
      f"{ctrl.failed_bindings()} {errors}")
fake.send_signal(signal.SIGCONT)
ok = wait_for(lambda: len(ctrl._applied) == 5 and not ctrl._retry_timer.isActive()
              and all(v[0].startswith("Alt+Shift+") for v in ctrl._applied.values()), 8)
check("after the service recovers, the retry applies every binding", ok and not ctrl.failed_bindings(),
      f"{ctrl._applied} {ctrl.failed_bindings()}")

# capture: the 15 s safety unblock also ends the UI capture
from soundboard.ui.hotkey_edit import HotkeyBridge, HotkeyEdit, capture_active  # noqa: E402

ctrl._capture_timer.setInterval(300)
bridge = HotkeyBridge(lib, ctrl)
edit = HotkeyEdit(bridge)
edit.show(); pump(0.05)
edit.start_capture()
check("capture blocks KDE", edit.is_capturing() and ctrl.is_capturing() and capture_active())
wait_for(lambda: not edit.is_capturing(), 2)
check("safety unblock ends the UI capture", not edit.is_capturing() and not ctrl.is_capturing()
      and not capture_active())
blocks = fake_calls("blockGlobalShortcuts")
check("block/unblock balanced", [b.split(" ", 1)[1] for b in blocks] == ["(True,)", "(False,)"],
      str(blocks))
edit.start_capture()
check("capture can start again", edit.is_capturing() and ctrl.is_capturing())
edit.cancel_capture()
check("and ends normally", not ctrl.is_capturing() and len(fake_calls("blockGlobalShortcuts")) == 4)

wd = ctrl._inactive_wd_pid
ctrl.shutdown()
check("shutdown: setInactive for every binding",
      wait_for(lambda: len([c for c in fake_calls("setInactive") if COMP in c]) >= 5, 2))
check("shutdown: watchdog killed", gone(wd))

# hung service at startup: the constructor must not wait for the 25 s introspection timeout
fake.send_signal(signal.SIGSTOP)
t0 = time.monotonic()
ctrl2 = HotkeyController(lib, None, service=SERVICE)
dt = time.monotonic() - t0
check("hung service at connect: no 25 s freeze", dt < 2.5 and not ctrl2.is_available(), f"{dt:.2f}s")
check("hung service at connect: retry scheduled", ctrl2._retry_timer.isActive())
fake.send_signal(signal.SIGCONT)
check("connects once the service answers", wait_for(ctrl2.is_available, 8)
      and wait_for(lambda: len(ctrl2._applied) == 5, 3))
ctrl2.shutdown()
fake.terminate()
fake.wait()
check("watchdog never fired", not [ln for ln in gdbus_log() if "setInactive" in ln], str(gdbus_log()))
sys.exit(summary())
