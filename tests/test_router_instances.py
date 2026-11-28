"""Router sink ownership: a live instance's sink is never adopted; a crashed one's is."""
import os
import signal
import subprocess
import sys

from _util import PROJECT, check, pump, require_no_user_instance, sh, summary

require_no_user_instance()
from PySide6.QtCore import QCoreApplication  # noqa: E402
from soundboard.pipewire_router import INJECT_SINK_NAME, PipeWireRouter  # noqa: E402

CHILD = r'''
import sys
sys.path.insert(0, %r)
from PySide6.QtCore import QCoreApplication, QSocketNotifier, QTimer
from soundboard.pipewire_router import PipeWireRouter
app = QCoreApplication(sys.argv)
r = PipeWireRouter(); r.start()
def poll():
    if r.is_sink_ready():
        print("READY", flush=True); t.stop()
t = QTimer(); t.timeout.connect(poll); t.start(50)
n = QSocketNotifier(sys.stdin.fileno(), QSocketNotifier.Read)
def bye():
    r.shutdown(); app.quit()
n.activated.connect(bye)
app.exec()
''' % PROJECT


def sinks():
    return sh("pactl list short sinks").count(INJECT_SINK_NAME)


def spawn():
    p = subprocess.Popen([sys.executable, "-c", CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)
    return p, p.stdout.readline().strip()


app = QCoreApplication(sys.argv)
child = None
try:
    check("no sink before test", sinks() == 0)
    child, line = spawn()
    check("instance A (other process) created the sink", line == "READY" and sinks() == 1)
    b = PipeWireRouter(); b.start(); pump(1.5)
    check("instance B sees the sink", b.is_sink_ready())
    check("instance B does NOT own A's live sink", not b._owns_module)
    b.shutdown(); pump(0.5)
    check("B's shutdown leaves A's sink alone", sinks() == 1)
    os.kill(child.pid, signal.SIGKILL); child.wait(5); child = None
    pump(0.3)
    check("crashed A leaves its sink behind", sinks() == 1)
    c = PipeWireRouter(); c.start(); pump(1.5)
    check("instance C adopts the crashed instance's sink", c.is_sink_ready() and c._owns_module)
    c.shutdown(); pump(0.5)
    check("C's shutdown removes the adopted sink", sinks() == 0)
    child, line = spawn()
    child.stdin.write("x\n"); child.stdin.flush(); child.wait(5); child = None
    pump(0.3)
    check("a normally closed instance removes its own sink", sinks() == 0)
finally:
    if child:
        child.kill()
    for line in sh("pactl list short modules").splitlines():
        if INJECT_SINK_NAME in line:
            sh(f"pactl unload-module {line.split()[0]}")
sys.exit(summary())
