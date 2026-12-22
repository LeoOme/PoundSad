"""Router logic with fakes only (no real PipeWire): synthetic pw-dump batches, recorded commands.

Covers: our internal sink becoming the default output (restore, rate limit, no injection meanwhile,
one warning per episode) and the owner-PID check against PID reuse."""
import builtins
import json
import os
import subprocess
import sys
import time

from _util import check, pump, summary

from PySide6.QtCore import QCoreApplication  # noqa: E402
from soundboard import i18n  # noqa: E402
from soundboard import pipewire_router as pr  # noqa: E402
from soundboard.pipewire_router import INJECT_SINK_NAME, PipeWireRouter  # noqa: E402

app = QCoreApplication(sys.argv)


def set_lang(code):
    os.environ["SOUNDBOARD_LANG"] = code
    i18n.init(code)


set_lang("en")

HEADSET, SPEAKERS, MIC = "alsa_output.headset", "alsa_output.speakers", "alsa_input.mic"


def node(nid, **props):
    return {"id": nid, "type": "PipeWire:Interface:Node", "info": {"props": props}}


def port(pid, nid, direction, **props):
    return {"id": pid, "type": "PipeWire:Interface:Port",
            "info": {"direction": direction, "props": {"node.id": nid, **props}}}


def link(lid, on, op, inode, ip):
    return {"id": lid, "type": "PipeWire:Interface:Link",
            "info": {"output-node-id": on, "output-port-id": op, "input-node-id": inode, "input-port-id": ip}}


def default_meta(sink, as_text=False, with_props=True):
    value = {"name": sink}
    obj = {"id": 39, "type": "PipeWire:Interface:Metadata",
           "metadata": [{"subject": 0, "key": "default.audio.sink", "type": "Spa:String:JSON",
                         "value": json.dumps(value) if as_text else value}]}
    if with_props:
        obj["props"] = {"metadata.name": "default"}
    return obj


def snapshot(default=HEADSET):
    batch = [
        node(50, **{"node.name": INJECT_SINK_NAME, "media.class": "Audio/Sink", "pulse.module.id": 77,
                    pr._OWNER_PROP: os.getpid()}),
        port(51, 50, "output", **{"port.name": "monitor_FL", "audio.channel": "FL", "port.monitor": True}),
        port(52, 50, "output", **{"port.name": "monitor_FR", "audio.channel": "FR", "port.monitor": True}),
        node(60, **{"node.name": HEADSET, "media.class": "Audio/Sink", "priority.session": 1000}),
        node(61, **{"node.name": SPEAKERS, "media.class": "Audio/Sink", "priority.session": 900}),
        node(70, **{"node.name": MIC, "media.class": "Audio/Source"}),
        port(71, 70, "output", **{"port.name": "capture_MONO", "audio.channel": "MONO"}),
        node(80, **{"node.name": "discord", "media.class": "Stream/Input/Audio", "application.name": "Discord"}),
        port(81, 80, "input", **{"port.name": "input_FL", "audio.channel": "FL", "port.id": 0}),
        port(82, 80, "input", **{"port.name": "input_FR", "audio.channel": "FR", "port.id": 1}),
        link(90, 70, 71, 80, 81),
        link(91, 70, 71, 80, 82),
        {"id": 31, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "settings"},
         "metadata": [{"subject": 0, "key": "default.audio.sink", "value": {"name": "bogus"}}]},
    ]
    if default is not None:
        batch.append(default_meta(default))
    return batch


class FakeMon:
    def __init__(self):
        self.data = b""

    def readAllStandardOutput(self):
        d, self.data = self.data, b""
        return d


def make_router(default=HEADSET, target=MIC):
    r = PipeWireRouter()
    r.calls = []
    r.errors = []
    r.error.connect(r.errors.append)
    r._run_async = lambda args, on_done=None, timeout_ms=3000: r.calls.append(list(args))
    r._run_sync = lambda args, deadline: r.calls.append(list(args))
    r._module_id, r._owns_module, r._sink_seen_once = 77, True, True
    r._target = target
    feed(r, snapshot(default))
    return r


def feed(r, batch):
    """Through the real pw-dump parser (_on_monitor_output), then reconcile at once."""
    if batch:  # an empty batch just reconciles again (e.g. an unrelated graph change)
        mon = FakeMon()
        mon.data = (json.dumps(batch, indent=2) + "\n").encode()
        r._mon = mon
        r._on_monitor_output()
        r._mon = None
    r._reconcile_timer.stop()
    r._reconcile()


def take(r, prefix):
    got = [c for c in r.calls if c[:len(prefix)] == prefix]
    r.calls = [c for c in r.calls if c[:len(prefix)] != prefix]
    return got


def links_created(r):
    """Fake pw-link: the links we asked for appear in the graph."""
    made = take(r, ["pw-link"])
    batch, lid = [], 100
    for c in made:
        if c[1] != "-d":
            op, ip = int(c[1]), int(c[2])
            batch.append(link(lid + op, 50, op, r._ports[ip]["node"], ip))
    return made, batch


SET_DEFAULT = ["pactl", "set-default-sink"]

# ------------------------------------------------------------- normal case
r = make_router()
check("default output read from the 'default' metadata (not 'settings')", r._default_sink_name == HEADSET)
made, batch = links_created(r)
check("normal case: injection links created", sorted(made) == [["pw-link", "51", "81"], ["pw-link", "52", "82"]],
      str(made))
feed(r, batch)
check("normal case: Discord injected, no warning, no default change",
      r.injected_clients() == ["Discord"] and not r.errors and not take(r, SET_DEFAULT))

# ------------------------------------------- our sink becomes the default
feed(r, [default_meta(INJECT_SINK_NAME, with_props=False)])   # incremental update: only changed key
check("incremental metadata update tracked", r._default_sink_name == INJECT_SINK_NAME)
check("previous default restored", take(r, SET_DEFAULT) == [SET_DEFAULT + [HEADSET]])
removed = sorted(take(r, ["pw-link", "-d"]))
check("our injection links removed while our sink is default",
      removed == [["pw-link", "-d", "151"], ["pw-link", "-d", "152"]], str(removed))
check("no new links, no warning while a restore is under way", not take(r, ["pw-link"]) and not r.errors)
feed(r, [{"id": 151, "info": None}, {"id": 152, "info": None}])
check("clients empty after the links are gone", r.injected_clients() == [])
feed(r, [])
check("no second restore within the gap", not take(r, SET_DEFAULT))
# WirePlumber keeps picking our sink: attempts are rate limited.
for _ in range(10):
    r._default_restores = [t - pr._DEFAULT_RESTORE_GAP_S - 0.1 for t in r._default_restores]
    feed(r, [])
attempts = take(r, SET_DEFAULT)
check("rate limited: at most N restores per window", len(attempts) == pr._DEFAULT_RESTORE_MAX - 1
      and len(r._default_restores) == pr._DEFAULT_RESTORE_MAX, str(attempts))
check("restore given up for now: one warning", len(r.errors) == 1, str(r.errors))
feed(r, [])
feed(r, [])
check("still one warning, still no links", len(r.errors) == 1 and not take(r, ["pw-link"]))
check("retry scheduled for when the window allows it", r._default_retry_scheduled)
r._default_restores = [t - pr._DEFAULT_RESTORE_WINDOW_S for t in r._default_restores]
feed(r, [])
check("after the window: restores again", take(r, SET_DEFAULT) == [SET_DEFAULT + [HEADSET]])

# back to a real output: links come back, a later episode can warn again
feed(r, [default_meta(HEADSET, with_props=False)])
made, batch = links_created(r)
check("default is a real output again: links re-created", sorted(made) == [["pw-link", "51", "81"],
                                                                          ["pw-link", "52", "82"]], str(made))
feed(r, batch)
check("Discord injected again", r.injected_clients() == ["Discord"])
check("episode over: warning flag reset", not r._default_warned)
r._shut = True

# ------------------------------------- previous default gone: best other sink
r = make_router()
links_created(r)
feed(r, [{"id": 60, "info": None}, default_meta(INJECT_SINK_NAME, as_text=True)])
check("JSON-text metadata value parsed", r._default_sink_name == INJECT_SINK_NAME)
check("previous default gone: highest priority.session restored", take(r, SET_DEFAULT) == [SET_DEFAULT + [SPEAKERS]])
r._shut = True

# ---------------------------------------- our sink is the only output left
r = make_router()
_m, batch = links_created(r)
feed(r, batch)
feed(r, [{"id": 60, "info": None}, {"id": 61, "info": None}, default_meta(INJECT_SINK_NAME, with_props=False)])
check("only our sink: no restore attempted", not take(r, SET_DEFAULT))
check("only our sink: injection links removed", sorted(take(r, ["pw-link", "-d"])) ==
      [["pw-link", "-d", "151"], ["pw-link", "-d", "152"]])
feed(r, [{"id": 151, "info": None}, {"id": 152, "info": None}])
check("only our sink: one translated warning",
      len(r.errors) == 1 and "No audio output is available" in r.errors[0], str(r.errors))
feed(r, [])
check("only our sink: no repeated warning, no links", len(r.errors) == 1 and not take(r, ["pw-link"]))
# Italian text
set_lang("it")
r._default_warned = False
feed(r, [])
check("warning translated to Italian", len(r.errors) == 2 and "Nessuna uscita audio" in r.errors[1], r.errors[-1])
set_lang("en")
# headset comes back: WirePlumber picks it, injection resumes
feed(r, [node(60, **{"node.name": HEADSET, "media.class": "Audio/Sink"}), default_meta(HEADSET, with_props=False)])
made, _b = links_created(r)
check("output back: injection resumes", sorted(made) == [["pw-link", "51", "81"], ["pw-link", "52", "82"]], str(made))
r._shut = True

# --------------------------------------------- no target: no warning
r = make_router(target=None)
feed(r, [{"id": 60, "info": None}, {"id": 61, "info": None}, default_meta(INJECT_SINK_NAME, with_props=False)])
check("no target microphone: no warning", not r.errors)
r._shut = True

# --------------------------- default unknown (no metadata): normal behaviour
r = make_router(default=None)
made, _b = links_created(r)
check("no default metadata: links created as before", len(made) == 2 and r._default_sink_name is None)
r._shut = True

# ---------------- metadata object removed / monitor restarted: state reset
r = make_router(default=INJECT_SINK_NAME)
take(r, SET_DEFAULT)
feed(r, [{"id": 39, "info": None}])
check("default metadata removed: default unknown", r._default_sink_name is None and r._default_meta_id is None)
r._have_snapshot = False
feed(r, snapshot(HEADSET))
check("monitor restart: default re-read from the snapshot", r._default_sink_name == HEADSET)
r._shut = True

# --------------------------------------------- bug 2: PID reuse
other = subprocess.Popen(["sleep", "30"])
fake_sb = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "-m", "soundboard"])
try:
    time.sleep(0.2)
    check("owner check: our own PID is not 'another instance'", not pr._owner_is_other_live_process(os.getpid()))
    check("owner check: dead PID -> not alive", not pr._owner_is_other_live_process(2 ** 22 + 12345))
    check("owner check: PID reused by an unrelated process -> not alive",
          not pr._owner_is_other_live_process(str(other.pid)))
    check("owner check: live soundboard process -> alive", pr._owner_is_other_live_process(str(fake_sb.pid)))
    check("owner check: old boolean marker -> not a PID", not pr._owner_is_other_live_process("true"))
    real_open = builtins.open

    def denied(path, *a, **k):
        if str(path).endswith("/cmdline"):
            raise PermissionError(path)
        return real_open(path, *a, **k)
    builtins.open = denied
    try:
        check("owner check: cmdline unreadable -> assume alive", pr._owner_is_other_live_process(str(other.pid)))
    finally:
        builtins.open = real_open
    # a crash leftover whose PID was reused is adopted (and so unloaded at shutdown)
    r = PipeWireRouter()
    r._run_async = lambda *a, **k: None
    r._nodes[50] = {"node.name": INJECT_SINK_NAME, "media.class": "Audio/Sink", "pulse.module.id": 5,
                    pr._OWNER_PROP: other.pid}
    r._on_sink_changed(50)
    check("leftover sink with a reused PID is adopted", r._owns_module and r._module_id == 5)
    r._nodes[50][pr._OWNER_PROP] = fake_sb.pid
    r._module_id = None
    r._on_sink_changed(50)
    check("sink of a live soundboard instance is not adopted", not r._owns_module)
    r._shut = True
finally:
    other.kill()
    fake_sb.kill()
    other.wait()
    fake_sb.wait()

pump(0.05)
# --- link failures: port ids are reused by PipeWire, so old failures must not block new links
def created(r):
    """pw-link creations issued since the last call."""
    out = [tuple(map(int, c[1:])) for c in r.calls if c[0] == "pw-link" and c[1] != "-d"]
    r.calls.clear()
    return out


def gone(*ids):
    return [{"id": i, "info": None} for i in ids]


r = make_router()
created(r)
STREAM = [o for o in snapshot() if o["id"] in (80, 81, 82, 90, 91)]
ok_links = [link(95, 50, 51, 80, 81), link(96, 50, 52, 80, 82)]
blocked = None
for n in range(5):          # the app reopens its microphone 5 times, the first try always fails
    r._after_create((51, 81), False, "failed to link ports: Input/output error")
    feed(r, [])
    if (51, 81) not in created(r):
        blocked = n
        break
    feed(r, ok_links)       # the second try works
    feed(r, gone(80, 81, 82, 90, 91, 95, 96))
    feed(r, STREAM)         # reopened with the same ids
    created(r)
check("failures in earlier recordings don't block a later one (same ids)", blocked is None,
      f"blocked at recording {blocked}")

r = make_router()
created(r)
for _ in range(3):
    r._after_create((51, 81), False, "Input/output error")
feed(r, [])
check("3 failures in a row: reported once, not retried at once", len(r.errors) == 1
      and (51, 81) not in created(r), str(r.errors))
real_monotonic = time.monotonic
time.monotonic = lambda: real_monotonic() + 60
try:
    feed(r, [])
    check("…but retried later", (51, 81) in created(r))
    r._after_create((51, 81), False, "Input/output error")
    feed(r, [])
    check("…without reporting it again", len(r.errors) == 1 and (51, 81) not in created(r),
          str(r.errors))
finally:
    time.monotonic = real_monotonic

sys.exit(summary())
