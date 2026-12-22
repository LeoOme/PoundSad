"""PipeWire routing for "mic injection" (sounds mixed into the real microphone, no virtual microphone).

How it works
------------
* An internal null sink (``INJECT_SINK_NAME``) is created through pipewire-pulse
  (``pactl load-module module-null-sink``). The audio engine plays the "mic copy"
  of every sound into it.
* The PipeWire graph is watched with a long-lived ``pw-dump -m`` (QProcess). Its
  output is a sequence of JSON arrays (first a full snapshot, then incremental
  updates; removed objects come as ``{"id": N, "info": null}``). We keep a small
  model of nodes, ports and links.
* When a target source is selected, every ``Stream/Input/Audio`` node linked from
  that source (Discord, OBS, ...) also gets links from our sink's monitor ports,
  created with ``pw-link <out-port-id> <in-port-id>`` (numeric ids, never names).
  Links are reconciled after every graph change (debounced), so recording apps
  that come and go are followed automatically.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from . import APP_NAME
from .i18n import tr

INJECT_SINK_NAME = "soundboard_inject"
def inject_sink_description() -> str:
    """Human readable name of the internal sink (shown by the desktop's audio settings).
    Translated at sink creation time; quotes are stripped (it goes into pactl properties)."""
    text = tr("{app} (internal)", app=APP_NAME)
    return text.replace('"', "").replace("'", "").replace("\\", "")


# Custom node property marking a sink created by this app. Its value is the PID of the
# creating process: a marked sink whose creator is dead is a crash leftover we may adopt
# and unload; one whose creator is still alive belongs to another running instance.
_OWNER_PROP = "soundboard.inject"


def _has_owner_marker(value) -> bool:
    """True for our marker: "true" (older versions) or the creator's PID."""
    return _truthy(value) or (not isinstance(value, bool) and (_as_int(value) or 0) > 1)


def _owner_is_other_live_process(value) -> bool:
    if isinstance(value, bool) or _truthy(value):
        return False  # old boolean "true" marker: not a PID
    pid = _as_int(value)
    if pid is None or pid <= 1 or pid == os.getpid():
        return False  # no usable PID, or ours
    if not os.path.exists(f"/proc/{pid}"):
        return False
    # The PID may have been reused by an unrelated process after a crash: only a process that
    # looks like a soundboard instance counts. On read errors, assume it is alive (safe side).
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmdline = f.read()
    except FileNotFoundError:
        return False  # exited meanwhile
    except OSError:
        return True
    return b"soundboard" in cmdline.lower()

_SOURCE_CLASSES = ("Audio/Source", "Audio/Source/Virtual")
_STREAM_INPUT_CLASS = "Stream/Input/Audio"
_PEAK_NAMES = ("peak detect", "peakdetect", "volumemonitor")

_RECONCILE_DELAY_MS = 120
_MONITOR_RESTART_MS = 2000
_SINK_RETRY_S = 3.0
_MAX_SINK_FAILURES = 5
_MAX_LINK_FAILURES = 3           # failures in a row before reporting and slowing down
_LINK_RETRY_S = 10.0             # then one try per this many seconds
_PENDING_TIMEOUT_S = 3.0
_SINK_APPEAR_TIMEOUT_S = 10.0  # a loaded null sink whose node never shows up in pw-dump is unloaded
_DEFAULT_RESTORE_MAX = 3         # restores of the default output when it becomes our sink...
_DEFAULT_RESTORE_WINDOW_S = 60.0  # ...per this many seconds (never fight WirePlumber in a loop)
_DEFAULT_RESTORE_GAP_S = 2.0     # minimum time between two restores (metadata update in flight)


def _c_locale_env() -> dict[str, str]:
    """Environment of the helper processes (pactl, pw-link, pw-dump): the user's one (PULSE_SERVER,
    XDG_RUNTIME_DIR, ...) with the C locale, so stderr messages that are parsed (pw-link's
    "File exists") are not translated (pw-link calls setlocale)."""
    env = dict(os.environ)
    env.pop("LANGUAGE", None)
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    return env


def _set_c_locale(proc: QProcess) -> None:
    penv = QProcessEnvironment()
    for key, value in _c_locale_env().items():
        penv.insert(key, value)
    proc.setProcessEnvironment(penv)


@dataclass
class MicSource:
    name: str          # node.name
    description: str   # node.description / node.nick, human readable
    is_virtual: bool


def _truthy(value) -> bool:
    return value is True or value == 1 or (isinstance(value, str) and value.lower() in ("true", "1", "yes"))


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _metadata_name(value) -> str | None:
    """``{"name": "..."}`` metadata value (an object, or its JSON text) -> the name."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return value or None
    if isinstance(value, dict):
        name = value.get("name")
        return str(name) if name else None
    return None


class PipeWireRouter(QObject):
    sources_changed = Signal()         # available microphones changed
    clients_changed = Signal()         # set of injected recording apps changed
    sink_ready_changed = Signal(bool)  # internal sink exists and is usable
    error = Signal(str)                # human readable, translated

    def __init__(self, parent=None):
        super().__init__(parent)
        # Graph model
        self._nodes: dict[int, dict] = {}            # node id -> props
        self._ports: dict[int, dict] = {}            # port id -> {"node", "dir", "props"}
        self._links: dict[int, tuple[int, int, int, int]] = {}  # id -> (out_node, out_port, in_node, in_port)

        # Monitor process
        self._mon: QProcess | None = None
        self._buf = bytearray()
        self._scan_from = 0
        self._have_snapshot = False
        self._mon_failures = 0

        # Sink state
        self._module_id: int | None = None
        self._owns_module = False
        self._loading = False
        self._load_proc: QProcess | None = None
        self._last_load_attempt = 0.0
        self._sink_failures = 0
        self._sink_wait_until = 0.0   # loaded module's node expected in the graph by then
        self._sink_id: int | None = None
        self._sink_seen_once = False
        self._prev_default_sink: str | None = None
        self._sink_ready = False

        # Default output, from the "default" Metadata object of the pw-dump stream
        self._default_meta_id: int | None = None
        self._default_sink_name: str | None = None
        self._default_restores: list[float] = []   # monotonic times of recent restore attempts
        self._default_retry_scheduled = False
        self._default_warned = False   # one warning per "our sink is the default" episode

        # Injection state
        self._target: str | None = None
        self._owned: set[tuple[int, int]] = set()          # (out_port, in_port) pairs we manage
        self._pending_create: dict[tuple[int, int], float] = {}  # pair -> deadline
        self._pending_remove: dict[int, float] = {}          # link id -> deadline
        self._link_failures: dict[tuple[int, int], int] = {}     # failures in a row
        self._link_retry_at: dict[tuple[int, int], float] = {}   # not before this time

        # Published state
        self._sources: list[MicSource] = []
        self._clients: list[str] = []

        self._started = False
        self._shut = False
        self._children: set[QProcess] = set()

        self._reconcile_timer = QTimer(self)
        self._reconcile_timer.setSingleShot(True)
        self._reconcile_timer.setInterval(_RECONCILE_DELAY_MS)
        self._reconcile_timer.timeout.connect(self._reconcile)

        self._restart_timer = QTimer(self)
        self._restart_timer.setSingleShot(True)
        self._restart_timer.timeout.connect(self._start_monitor)

    # ------------------------------------------------------------------ API
    def start(self) -> None:
        if self._started or self._shut:
            return
        self._started = True
        self._start_monitor()

    def shutdown(self) -> None:
        """Remove our links, destroy the internal sink, stop monitoring.

        Idempotent and bounded (well under a second in practice)."""
        if self._shut:
            return
        self._shut = True
        self._reconcile_timer.stop()
        self._restart_timer.stop()

        if self._mon is not None:
            mon, self._mon = self._mon, None
            try:
                mon.readyReadStandardOutput.disconnect()
                mon.finished.disconnect()
                mon.errorOccurred.disconnect()
            except (RuntimeError, TypeError):
                pass
            mon.kill()
            mon.waitForFinished(300)

        # A sink creation still in flight: wait briefly so we can unload it too.
        if self._load_proc is not None and self._load_proc.state() != QProcess.NotRunning:
            if self._load_proc.waitForFinished(500):
                # finished fires inside waitForFinished: _run_async's finish() has already read
                # stdout (and skipped _after_load, we are shut): take its stored result.
                ok, out = getattr(self._load_proc, "sb_result", None) or (
                    self._load_proc.exitCode() == 0,
                    bytes(self._load_proc.readAllStandardOutput()).decode(errors="replace").strip())
                mid = _as_int(out)
                if mid is not None and ok:
                    self._module_id, self._owns_module = mid, True

        for proc in list(self._children):
            if proc is self._load_proc:
                continue
            proc.kill()
        self._children.clear()

        deadline = time.monotonic() + 0.9
        if self._module_id is not None and self._owns_module:
            # Unloading the module destroys its ports, and with them all our links.
            self._run_sync(["pactl", "unload-module", str(self._module_id)], deadline)
        else:
            # Not our sink (reused from someone else): remove just our links. A link
            # created moments ago may not be in the model yet: disconnect by port ids.
            existing = self._monitor_links()
            for pair in list(self._owned):
                lid = existing.get(pair)
                args = [str(lid)] if lid is not None else [str(pair[0]), str(pair[1])]
                self._run_sync(["pw-link", "-d", *args], deadline)
        self._module_id = None
        self._owned.clear()
        if self._sink_ready:
            self._sink_ready = False
            self.sink_ready_changed.emit(False)
        if self._clients:
            self._clients = []
            self.clients_changed.emit()

    def is_sink_ready(self) -> bool:
        return self._sink_ready

    def list_sources(self) -> list[MicSource]:
        return list(self._sources)

    def set_target_source(self, name: str | None) -> None:
        name = name or None
        if name == self._target:
            return
        self._target = name
        self._link_failures.clear()
        self._link_retry_at.clear()
        if not self._shut:
            self._reconcile_timer.start(0)

    def target_source(self) -> str | None:
        return self._target

    def injected_clients(self) -> list[str]:
        return list(self._clients)

    # ------------------------------------------------------------ processes
    def _run_sync(self, args: list[str], deadline: float) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            return
        try:
            subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=min(remaining, 1.0), check=False,
                           env=_c_locale_env())
        except (OSError, subprocess.SubprocessError):
            pass

    def _run_async(self, args: list[str], on_done=None, timeout_ms: int = 3000) -> QProcess:
        proc = QProcess(self)
        proc.setProgram(args[0])
        proc.setArguments(args[1:])
        _set_c_locale(proc)
        self._children.add(proc)
        done = [False]

        def finish(ok: bool):
            if done[0]:
                return
            done[0] = True
            out = bytes(proc.readAllStandardOutput()).decode(errors="replace").strip()
            err = bytes(proc.readAllStandardError()).decode(errors="replace").strip()
            proc.sb_result = (ok, out)  # read by shutdown() for an in-flight load-module
            self._children.discard(proc)
            proc.deleteLater()
            if on_done is not None and not self._shut:
                on_done(ok, out, err)

        proc.finished.connect(lambda code, status: finish(status == QProcess.NormalExit and code == 0))
        proc.errorOccurred.connect(lambda e: finish(False) if e == QProcess.FailedToStart else None)
        QTimer.singleShot(timeout_ms, proc, proc.kill)
        proc.start()
        return proc

    # -------------------------------------------------------------- monitor
    def _start_monitor(self) -> None:
        if self._shut:
            return
        self._buf.clear()
        self._scan_from = 0
        self._have_snapshot = False
        mon = QProcess(self)
        mon.setProgram("pw-dump")
        mon.setArguments(["-m", "-N"])
        _set_c_locale(mon)
        mon.setStandardErrorFile(QProcess.nullDevice())
        mon.readyReadStandardOutput.connect(self._on_monitor_output)
        mon.finished.connect(self._on_monitor_finished)
        mon.errorOccurred.connect(self._on_monitor_error)
        self._mon = mon
        mon.start()

    def _on_monitor_error(self, err) -> None:
        if err == QProcess.FailedToStart and not self._shut:
            self.error.emit(tr("Couldn't start pw-dump: PipeWire monitoring isn't available."))
            self._mon = None

    def _on_monitor_finished(self, *_args) -> None:
        if self._shut:
            return
        self._mon = None
        self._mon_failures += 1
        if self._mon_failures == 3:
            self.error.emit(tr("PipeWire monitoring stopped; retrying…"))
        self._restart_timer.start(min(_MONITOR_RESTART_MS * self._mon_failures, 15000))

    def _on_monitor_output(self) -> None:
        mon = self._mon
        if mon is None:
            return
        self._buf += bytes(mon.readAllStandardOutput())
        changed = False
        while True:
            # pw-dump prints each batch as an indented JSON array whose closing
            # bracket is alone on a line at column 0.
            idx = self._buf.find(b"\n]\n", self._scan_from)
            if idx < 0:
                self._scan_from = max(0, len(self._buf) - 2)
                break
            chunk = bytes(self._buf[:idx + 2])
            del self._buf[:idx + 3]
            self._scan_from = 0
            try:
                batch = json.loads(chunk)
            except ValueError:
                continue  # corrupted chunk: skip and resync on the next one
            if isinstance(batch, list):
                if not self._have_snapshot:
                    self._nodes.clear()
                    self._ports.clear()
                    self._links.clear()
                    self._default_meta_id = None
                    self._default_sink_name = None
                    self._have_snapshot = True
                    self._mon_failures = 0
                self._apply_batch(batch)
                changed = True
        if changed and not self._reconcile_timer.isActive():
            self._reconcile_timer.start()

    def _apply_batch(self, batch: list) -> None:
        for obj in batch:
            if not isinstance(obj, dict):
                continue
            oid = obj.get("id")
            if not isinstance(oid, int):
                continue
            info = obj.get("info")
            if "info" in obj and info is None:
                self._nodes.pop(oid, None)
                self._ports.pop(oid, None)
                self._links.pop(oid, None)
                if oid == self._default_meta_id:
                    self._default_meta_id = None
                    self._default_sink_name = None
                continue
            otype = obj.get("type", "")
            if otype.endswith(":Metadata"):
                self._apply_metadata(oid, obj)
                continue
            if not isinstance(info, dict):
                continue
            if otype.endswith(":Node"):
                props = info.get("props")
                if isinstance(props, dict):
                    self._nodes[oid] = props
                else:
                    self._nodes.setdefault(oid, {})
            elif otype.endswith(":Port"):
                props = info.get("props")
                old = self._ports.get(oid)
                if not isinstance(props, dict):
                    props = old["props"] if old else {}
                node = _as_int(props.get("node.id"))
                if node is None and old:
                    node = old["node"]
                direction = info.get("direction") or (old["dir"] if old else None)
                if direction is None:
                    direction = "output" if props.get("port.direction") == "out" else "input"
                self._ports[oid] = {"node": node, "dir": direction, "props": props}
            elif otype.endswith(":Link"):
                vals = tuple(_as_int(info.get(k)) for k in
                             ("output-node-id", "output-port-id", "input-node-id", "input-port-id"))
                if all(v is not None for v in vals):
                    self._links[oid] = vals  # type: ignore[assignment]

    def _apply_metadata(self, oid: int, obj: dict) -> None:
        """Track ``default.audio.sink`` of the "default" metadata (updates carry only changed keys)."""
        props = obj.get("props")
        name = props.get("metadata.name") if isinstance(props, dict) else None
        if name is not None and name != "default":
            if oid == self._default_meta_id:
                self._default_meta_id = None
                self._default_sink_name = None
            return
        if name is None and oid != self._default_meta_id:
            return
        self._default_meta_id = oid
        entries = obj.get("metadata")
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict) or _as_int(entry.get("subject")) not in (0, None):
                continue
            key = entry.get("key")
            if key is None:  # all keys of the subject removed
                self._default_sink_name = None
            elif key == "default.audio.sink":
                self._default_sink_name = _metadata_name(entry.get("value"))
        if self._default_sink_name and self._default_sink_name != INJECT_SINK_NAME:
            self._prev_default_sink = self._default_sink_name

    # ----------------------------------------------------------- the model
    def _find_sink(self) -> int | None:
        best = None
        for nid, props in self._nodes.items():
            if props.get("node.name") != INJECT_SINK_NAME or props.get("media.class") != "Audio/Sink":
                continue
            if self._module_id is not None and _as_int(props.get("pulse.module.id")) == self._module_id:
                return nid
            if best is None or nid < best:
                best = nid
        return best

    def _monitor_ports(self, sink_id: int | None) -> dict[str, int]:
        result: dict[str, int] = {}
        if sink_id is None:
            return result
        for pid, port in self._ports.items():
            if port["node"] != sink_id or port["dir"] != "output":
                continue
            props = port["props"]
            if not (_truthy(props.get("port.monitor")) or str(props.get("port.name", "")).startswith("monitor_")):
                continue
            ch = str(props.get("audio.channel") or props.get("port.name", "").removeprefix("monitor_") or pid)
            result[ch] = pid
        return result

    def _monitor_links(self) -> dict[tuple[int, int], int]:
        """(out_port, in_port) -> link id for every link leaving our sink's monitor ports."""
        mon_ports = set(self._monitor_ports(self._sink_id).values())
        return {(lk[1], lk[3]): lid for lid, lk in self._links.items() if lk[1] in mon_ports}

    def _find_target(self) -> int | None:
        if not self._target:
            return None
        for nid, props in self._nodes.items():
            if props.get("node.name") == self._target and str(props.get("media.class", "")).startswith("Audio/Source"):
                return nid
        return None

    def _is_injectable_stream(self, nid: int) -> bool:
        props = self._nodes.get(nid)
        if props is None or props.get("media.class") != _STREAM_INPUT_CLASS:
            return False
        if nid == self._sink_id:
            return False
        if _as_int(props.get("application.process.id")) == os.getpid():
            return False
        if _truthy(props.get("stream.monitor")):
            return False
        names = " ".join(str(props.get(k, "")) for k in ("media.name", "node.name", "application.name")).lower()
        return not any(p in names for p in _PEAK_NAMES)

    def _stream_input_ports(self, nid: int) -> list[tuple[int, str]]:
        ports = []
        for pid, port in self._ports.items():
            if port["node"] == nid and port["dir"] == "input":
                props = port["props"]
                if _truthy(props.get("port.control")) or "control" in str(props.get("format.dsp", "")):
                    continue
                order = _as_int(props.get("port.id"))
                ports.append((order if order is not None else pid, pid, str(props.get("audio.channel", "")).upper()))
        ports.sort()
        return [(pid, ch) for _o, pid, ch in ports]

    @staticmethod
    def _channel_pairs(monitor: dict[str, int], in_ports: list[tuple[int, str]]) -> list[tuple[int, int]]:
        fl, fr = monitor.get("FL"), monitor.get("FR")
        srcs = [p for p in (fl, fr) if p is not None] or list(monitor.values())
        if not srcs or not in_ports:
            return []
        if len(in_ports) == 1:
            return [(s, in_ports[0][0]) for s in srcs]
        chans = {ch for _pid, ch in in_ports}
        pairs: list[tuple[int, int]] = []
        has_stereo = bool(chans & {"FL", "FR"})
        for pid, ch in in_ports:
            if ch == "FL" and fl is not None:
                pairs.append((fl, pid))
            elif ch == "FR" and fr is not None:
                pairs.append((fr, pid))
            elif ch in ("MONO", "FC") and not has_stereo:
                pairs.extend((s, pid) for s in srcs)
        if not pairs:
            # Unpositioned ports (AUX0, AUX1, ...): map by order.
            for src, (pid, _ch) in zip(srcs, in_ports):
                pairs.append((src, pid))
        return pairs

    def _stream_name(self, nid: int) -> str:
        props = self._nodes.get(nid, {})
        for key in ("application.name", "node.description", "node.nick", "node.name"):
            val = props.get(key)
            if val:
                return str(val)
        return f"#{nid}"

    # ------------------------------------------------------------ reconcile
    def _reconcile(self) -> None:
        if self._shut or not self._have_snapshot:
            return
        now = time.monotonic()
        self._update_sources()

        sink_id = self._find_sink()
        if sink_id != self._sink_id:
            self._on_sink_changed(sink_id)
        monitor = self._monitor_ports(sink_id)
        ready = sink_id is not None and bool(monitor)
        if ready != self._sink_ready:
            self._sink_ready = ready
            self.sink_ready_changed.emit(ready)
        if sink_id is None:
            self._ensure_sink(now)

        # Our sink as the default output would get the desktop's audio (games, browser...) and
        # send it into the recording apps: restore another output, and inject nothing meanwhile.
        sink_is_default = sink_id is not None and self._default_sink_name == INJECT_SINK_NAME
        if sink_is_default:
            self._handle_default_is_ours(now)
        else:
            self._default_warned = False

        # Desired injection links.
        desired: set[tuple[int, int]] = set()
        target = self._find_target() if ready and not sink_is_default else None
        if target is not None:
            streams = {lk[2] for lk in self._links.values() if lk[0] == target}
            for sid in streams:
                if self._is_injectable_stream(sid):
                    desired.update(self._channel_pairs(monitor, self._stream_input_ports(sid)))

        existing = self._monitor_links()

        # Expire / settle pending operations.
        for pair, deadline in list(self._pending_create.items()):
            if pair in existing or deadline < now:
                del self._pending_create[pair]
        for lid, deadline in list(self._pending_remove.items()):
            if lid not in self._links or deadline < now:
                del self._pending_remove[lid]

        # Adopt links that already do exactly what we want (e.g. crash leftovers).
        self._owned |= desired & existing.keys()

        # Failures count only while the same link stays wanted and missing: port ids are reused, so
        # a count kept longer would end up blocking a channel of some later recording.
        for pair in [p for p in self._link_failures if p not in desired or p in existing]:
            del self._link_failures[pair]
            self._link_retry_at.pop(pair, None)

        # Remove links that are no longer wanted.
        for pair in list(self._owned):
            if pair in desired:
                continue
            lid = existing.get(pair)
            if lid is None:
                if pair not in self._pending_create:
                    self._owned.discard(pair)
                continue
            if lid not in self._pending_remove:
                self._pending_remove[lid] = now + _PENDING_TIMEOUT_S
                self._run_async(["pw-link", "-d", str(lid)], self._after_link_op, 2000)

        # Create missing links.
        for pair in sorted(desired - existing.keys()):
            if pair in self._pending_create:
                continue
            if now < self._link_retry_at.get(pair, 0.0):
                continue
            self._pending_create[pair] = now + _PENDING_TIMEOUT_S
            self._owned.add(pair)
            self._run_async(["pw-link", str(pair[0]), str(pair[1])],
                            lambda ok, out, err, pair=pair: self._after_create(pair, ok, err), 2000)

        self._update_clients(existing)

    def _after_link_op(self, ok: bool, _out: str, _err: str) -> None:
        if not self._reconcile_timer.isActive():
            self._reconcile_timer.start()

    def _after_create(self, pair: tuple[int, int], ok: bool, err: str) -> None:
        if not ok and "exist" not in err.lower():
            self._pending_create.pop(pair, None)
            count = self._link_failures.get(pair, 0) + 1
            self._link_failures[pair] = count
            # The journal keeps a trace: a missing channel is only heard by the others.
            print(f"soundboard: pw-link {pair[0]} {pair[1]} failed ({count}): {err}", file=sys.stderr)
            if count >= _MAX_LINK_FAILURES:
                self._link_retry_at[pair] = time.monotonic() + _LINK_RETRY_S
                QTimer.singleShot(int(_LINK_RETRY_S * 1000) + 50, self, self._reconcile)
            if count == _MAX_LINK_FAILURES:
                port = self._ports.get(pair[1])
                who = self._stream_name(port["node"]) if port else tr("an application")
                self.error.emit(tr("Couldn't connect the soundboard to «{name}».", name=who))
        if not self._reconcile_timer.isActive():
            self._reconcile_timer.start()

    def _update_sources(self) -> None:
        sources = []
        for nid, props in self._nodes.items():
            mclass = props.get("media.class")
            name = props.get("node.name")
            if mclass not in _SOURCE_CLASSES or not name:
                continue
            name = str(name)
            if name == INJECT_SINK_NAME or name.endswith(".monitor") or props.get("device.class") == "monitor":
                continue
            desc = str(props.get("node.description") or props.get("node.nick") or name)
            virtual = mclass == "Audio/Source/Virtual" or _truthy(props.get("node.virtual"))
            sources.append(MicSource(name, desc, virtual))
        sources.sort(key=lambda s: (s.is_virtual, s.description.casefold(), s.name))
        if sources != self._sources:
            self._sources = sources
            self.sources_changed.emit()

    def _update_clients(self, existing: dict[tuple[int, int], int]) -> None:
        names = set()
        for pair in self._owned:
            if pair in existing:
                port = self._ports.get(pair[1])
                if port is not None:
                    names.add(self._stream_name(port["node"]))
        clients = sorted(names, key=str.casefold)
        if clients != self._clients:
            self._clients = clients
            self.clients_changed.emit()

    # ------------------------------------------------------------ the sink
    def _on_sink_changed(self, sink_id: int | None) -> None:
        self._sink_id = sink_id
        self._owned.clear()
        self._pending_create.clear()
        self._pending_remove.clear()
        if sink_id is None:
            if self._owns_module:
                # Our module vanished (unloaded externally or pipewire-pulse restarted).
                self._module_id = None
                self._owns_module = False
            return
        self._sink_failures = 0
        props = self._nodes.get(sink_id, {})
        mid = _as_int(props.get("pulse.module.id"))
        if self._module_id is None or mid != self._module_id:
            # Reusing an existing sink: adopt it only if it was created by us (crash leftover).
            self._module_id = mid
            marker = props.get(_OWNER_PROP)
            self._owns_module = _has_owner_marker(marker) and not _owner_is_other_live_process(marker)
            if self._owns_module and not self._sink_seen_once:
                self._cleanup_stale_links(sink_id)
        self._sink_seen_once = True

    def _cleanup_stale_links(self, sink_id: int) -> None:
        """Remove injection links left over by a crashed run.

        A stale injection link goes from our monitor into a recording stream
        that also records from something else (its real microphone)."""
        mon_ports = set(self._monitor_ports(sink_id).values())
        for lid, (_on, op, inode, _ip) in list(self._links.items()):
            if op not in mon_ports or not self._is_injectable_stream(inode):
                continue
            other_inputs = any(lk[2] == inode and lk[0] != sink_id for lk in self._links.values())
            if other_inputs:
                self._pending_remove[lid] = time.monotonic() + _PENDING_TIMEOUT_S
                self._run_async(["pw-link", "-d", str(lid)], self._after_link_op, 2000)

    def _ensure_sink(self, now: float) -> None:
        if self._loading or self._shut:
            return
        if self._sink_failures >= _MAX_SINK_FAILURES:
            return
        if self._module_id is not None and self._owns_module:
            # Loaded, but its node is not in the graph (yet): never load a second one meanwhile.
            if now < self._sink_wait_until:
                return
            # Never appeared (pactl and pw-dump on different servers?): unload it, count a failure.
            mid, self._module_id, self._owns_module = self._module_id, None, False
            self._sink_failures += 1
            if self._sink_failures == 1:
                self.error.emit(tr("Couldn't create the soundboard's internal audio device."))
            self._run_async(["pactl", "unload-module", str(mid)], self._after_link_op, 2000)
            return
        wait = self._last_load_attempt + _SINK_RETRY_S - now
        if wait > 0:
            QTimer.singleShot(int(wait * 1000) + 50, self, self._reconcile)
            return
        self._loading = True
        self._last_load_attempt = now
        self._run_async(["pactl", "get-default-sink"], self._after_get_default, 2000)

    def _after_get_default(self, ok: bool, out: str, _err: str) -> None:
        if ok and out and out != INJECT_SINK_NAME:
            self._prev_default_sink = out
        description = inject_sink_description()
        props = " ".join([
            f'node.description="{description}"',
            f'device.description="{description}"',
            "priority.session=1",
            "priority.driver=1",
            "node.virtual=true",
            f"{_OWNER_PROP}={os.getpid()}",
        ])
        self._load_proc = self._run_async([
            "pactl", "load-module", "module-null-sink",
            f"sink_name={INJECT_SINK_NAME}",
            "channels=2", "channel_map=front-left,front-right",
            "rate=48000", "format=float32le",
            f"sink_properties='{props}'",
        ], self._after_load, 3000)

    def _after_load(self, ok: bool, out: str, err: str) -> None:
        self._loading = False
        self._load_proc = None
        mid = _as_int(out) if ok else None
        if mid is None:
            self._sink_failures += 1
            if self._sink_failures == 1:
                self.error.emit(
                    tr("Couldn't create the soundboard's internal audio device: {error}", error=err)
                    if err else tr("Couldn't create the soundboard's internal audio device."))
            self._reconcile_timer.start()
            return
        self._module_id = mid
        self._owns_module = True
        # _sink_failures is reset when the node shows up (_on_sink_changed); check it did.
        self._sink_wait_until = time.monotonic() + _SINK_APPEAR_TIMEOUT_S
        QTimer.singleShot(int(_SINK_APPEAR_TIMEOUT_S * 1000) + 50, self, self._reconcile)
        # WirePlumber may pick the new sink as default: restore the previous one.
        QTimer.singleShot(400, self, self._check_default_sink)
        QTimer.singleShot(2000, self, self._check_default_sink)

    def _other_output_sink(self) -> str | None:
        """Name of the output to restore as default: the previous one if it still exists,
        else the one with the highest priority.session. None if our sink is the only one."""
        candidates = []
        for nid, props in self._nodes.items():
            name = props.get("node.name")
            if props.get("media.class") != "Audio/Sink" or not name or name == INJECT_SINK_NAME:
                continue
            if _has_owner_marker(props.get(_OWNER_PROP)):
                continue
            candidates.append((-(_as_int(props.get("priority.session")) or 0), nid, str(name)))
        if not candidates:
            return None
        names = {c[2] for c in candidates}
        if self._prev_default_sink in names:
            return self._prev_default_sink
        return min(candidates)[2]

    def _handle_default_is_ours(self, now: float) -> None:
        other = self._other_output_sink()
        if other is not None:
            recent = [t for t in self._default_restores if now - t < _DEFAULT_RESTORE_WINDOW_S]
            self._default_restores = recent
            if len(recent) >= _DEFAULT_RESTORE_MAX:
                wait = _DEFAULT_RESTORE_WINDOW_S - (now - recent[0])
            else:
                wait = (recent[-1] + _DEFAULT_RESTORE_GAP_S - now) if recent else 0.0
            if wait <= 0:
                recent.append(now)
                self._run_async(["pactl", "set-default-sink", other], None, 2000)
                return
            if not self._default_retry_scheduled:
                # Rate limited (or the last attempt is still settling): check again later.
                self._default_retry_scheduled = True
                QTimer.singleShot(int(wait * 1000) + 50, self, self._default_retry)
            if len(recent) < _DEFAULT_RESTORE_MAX:
                return  # a restore is under way: no warning yet
        if self._target and not self._default_warned:
            self._default_warned = True
            self.error.emit(tr("No audio output is available: sounds aren't being sent into the "
                               "microphone until one is connected."))

    def _default_retry(self) -> None:
        self._default_retry_scheduled = False
        if not self._shut and not self._reconcile_timer.isActive():
            self._reconcile_timer.start()

    def _check_default_sink(self) -> None:
        prev = self._prev_default_sink
        if not prev or self._shut:
            return

        def done(ok: bool, out: str, _err: str):
            if ok and out == INJECT_SINK_NAME:
                self._run_async(["pactl", "set-default-sink", prev], None, 2000)

        self._run_async(["pactl", "get-default-sink"], done, 2000)
