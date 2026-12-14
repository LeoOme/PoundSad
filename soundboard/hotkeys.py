"""Global hotkeys through KDE's KGlobalAccel (D-Bus), kept in sync with the Library.

Action ids: ``play/<sound_id>``, ``stop/<sound_id>``, ``stop_all``, ``pause`` in the component
``COMPONENT`` (env ``SOUNDBOARD_HOTKEY_COMPONENT`` overrides it, for tests).

Behaviour of kglobalacceld 6.8 that shapes this module (verified on Plasma 6.8.3):

* ``setShortcut`` does NOT refuse a key that another component owns: it stores it and both
  actions end up sharing the key (the earliest registered one wins the key press). So every
  key is checked with ``isGlobalShortcutAvailable`` first (after releasing our own previous
  key for that action) and is never sent to KDE when it is taken: we never steal or shadow
  another application's shortcut.
* flags ``SetPresent | NoAutoloading`` (2 | 4): NoAutoloading makes KDE take our key instead
  of the one it remembers (the Library is the source of truth; changes made in System
  Settings are adopted back into the Library through ``yourShortcutsChanged``), SetPresent
  marks the action active so the key is grabbed. IsDefault is never used (no default keys).
* ``setInactive`` keeps the registration and the key (still reserved, still listed in System
  Settings → Scorciatoie) but KDE stops grabbing it: the key reaches the focused app.
  Used for ``hotkeys_enabled=False`` and on shutdown.

D-Bus marshalling with PySide6: plain ``QDBusMessage`` calls work for basic types (``s``,
``as``, ``i``, ``b``) but PySide6 cannot read complex replies (``ai``, ``aas``, ``a(...)``:
QDBusArgument reading crashes) nor build a ``u``. So ``setShortcut``/``shortcut`` go through
``QMetaObject.invokeMethod`` on a dynamic ``QDBusInterface``, whose introspected signature
(``QList<int>``, ``uint``) lets QtDBus do the marshalling; ``allActionsForComponent`` is
replaced by the component's ``shortcutNames() -> as`` and ``getGlobalShortcutsByKey`` by
``action(i) -> as`` (plus a bounded ``gdbus`` call in a rare ambiguous case).
"""
from __future__ import annotations

import ast
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
import traceback

from PySide6.QtCore import (Q_ARG, Q_RETURN_ARG, QKeyCombination, QMetaObject, QObject, QProcess,
                            Qt, QTimer, Signal, Slot, SLOT)
from PySide6.QtDBus import (QDBus, QDBusConnection, QDBusInterface, QDBusMessage,
                            QDBusServiceWatcher)
from PySide6.QtGui import QKeySequence

from . import APP_NAME
from .i18n import tr

COMPONENT = os.environ.get("SOUNDBOARD_HOTKEY_COMPONENT", "").strip() or "soundboard"
# Name shown in System Settings > Shortcuts. The component id (COMPONENT) never changes.
COMPONENT_FRIENDLY = APP_NAME

SERVICE = "org.kde.kglobalaccel"
_PATH = "/kglobalaccel"
_IFACE = "org.kde.KGlobalAccel"
_COMP_IFACE = "org.kde.kglobalaccel.Component"

# KGlobalAccel::SetShortcutFlag
_SET_PRESENT = 2
_NO_AUTOLOADING = 4

CALL_TIMEOUT_MS = 1500
CAPTURE_TIMEOUT_MS = 15_000      # safety net: blockGlobalShortcuts never lasts longer
RETRY_MIN_MS = 2_000             # kglobalacceld hung (no reply): retry the sync/connection later
RETRY_MAX_MS = 60_000

# D-Bus errors meaning "the service did not answer in time" (circuit breaker, see _sync).
_TIMEOUT_ERRORS = ("org.freedesktop.DBus.Error.NoReply", "org.freedesktop.DBus.Error.Timeout",
                   "org.freedesktop.DBus.Error.TimedOut")

STOP_ALL = "stop_all"
PAUSE = "pause"          # toggles pause/resume of all sounds


def hotkey_to_int(hotkey: str | None) -> int:
    """Qt key code + modifiers of a portable hotkey text (0 if empty/invalid)."""
    if not hotkey:
        return 0
    seq = QKeySequence.fromString(hotkey, QKeySequence.SequenceFormat.PortableText)
    if seq.isEmpty():
        return 0
    return int(seq[0].toCombined())


def int_to_hotkey(key: int) -> str | None:
    if not key:
        return None
    seq = QKeySequence(QKeyCombination.fromCombined(int(key)))
    text = seq.toString(QKeySequence.SequenceFormat.PortableText)
    return text or None


class HotkeyController(QObject):
    """Keeps KGlobalAccel in sync with the Library; dispatches presses to the engine."""

    status_changed = Signal()          # availability / failed bindings changed
    error = Signal(str)                # translated
    capture_timed_out = Signal()       # the 15 s safety net unblocked KDE: the UI ends its capture

    def __init__(self, library, engine, parent=None, *, service: str | None = None,
                 component: str | None = None):
        """``service``/``component`` are test hooks (default: kglobalaccel / COMPONENT)."""
        super().__init__(parent)
        self._library = library
        self._engine = engine
        self._service = service or SERVICE
        self._component = component or COMPONENT
        self._bus = QDBusConnection.sessionBus()
        self._iface: QDBusInterface | None = None
        self._available = False
        self._shut_down = False
        # action_id -> (hotkey text, friendly name, enabled flag used) as applied to KDE
        self._applied: dict[str, tuple[str, str, bool]] = {}
        self._failed: dict[str, str] = {}
        self._failed_key: dict[str, tuple[str, bool]] = {}   # action -> (hotkey, enabled) tried
        self._capturing = False
        self._watchdog_pid = 0
        # Detached process that marks our active keys inactive if this process dies uncleanly.
        self._inactive_wd_pid = 0
        self._inactive_wd_actions: tuple[str, ...] = ()
        self._syncing = False
        self._stalled = False            # a blocking call timed out during the current sync
        self._need_cleanup = False       # a stalled sync may have skipped an unregister
        self._retry_ms = RETRY_MIN_MS
        self._adopting = False
        self._signals_connected = False
        self.last_dispatch: tuple[str, float] | None = None   # (action, perf_counter) for tests

        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(0)
        self._sync_timer.timeout.connect(self._sync)

        self._capture_timer = QTimer(self)
        self._capture_timer.setSingleShot(True)
        self._capture_timer.setInterval(CAPTURE_TIMEOUT_MS)
        self._capture_timer.timeout.connect(self._on_capture_timeout)

        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._on_retry)

        try:
            self._watcher = QDBusServiceWatcher(
                self._service, self._bus,
                QDBusServiceWatcher.WatchModeFlag.WatchForRegistration
                | QDBusServiceWatcher.WatchModeFlag.WatchForUnregistration, self)
            self._watcher.serviceRegistered.connect(self._on_service_registered)
            self._watcher.serviceUnregistered.connect(self._on_service_unregistered)
        except Exception:
            traceback.print_exc()

        library.sounds_changed.connect(self._schedule_sync)
        library.settings_changed.connect(self._schedule_sync)
        try:
            from PySide6.QtCore import QCoreApplication
            app = QCoreApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self.shutdown)
        except Exception:
            pass

        self._connect_service(initial=True)

    # ================================================================ public API
    def is_available(self) -> bool:
        return self._available and not self._shut_down

    def component(self) -> str:
        return self._component

    def failed_bindings(self) -> dict[str, str]:
        return dict(self._failed)

    def system_conflict(self, hotkey: str) -> str | None:
        """Description (translated) of ANOTHER app / KDE action using ``hotkey`` (ours ignored)."""
        if not self.is_available():
            return None
        try:
            key = hotkey_to_int(hotkey)
            if not key:
                return None
            owner = self._call("action", [key])
            owner = owner[0] if owner else None
            if isinstance(owner, list) and len(owner) >= 2 and owner[0] != self._component:
                return _describe(owner)
            if not owner or (isinstance(owner, list) and not owner):
                # Nobody owns it exactly; KDE may still refuse it (shadowing a sequence).
                if self._key_available(key):
                    return None
                return self._foreign_owner_via_gdbus(key) or tr("another system shortcut")
            # We own it: is there someone else too (an app that bypassed the check)?
            return self._foreign_owner_via_gdbus(key)
        except Exception:
            traceback.print_exc()
            return None

    def set_capturing(self, on: bool) -> None:
        """Block all global shortcuts while the UI captures a key (auto-unblock after 15 s)."""
        on = bool(on) and not self._shut_down
        if on:
            self._capture_timer.start()          # (re)start the safety net
            if self._capturing:
                return
            self._capturing = True
            if self._available:
                self._call("blockGlobalShortcuts", [True], reply=False)
                self._start_watchdog()
        else:
            self._capture_timer.stop()
            if not self._capturing:
                return
            self._capturing = False
            if self._available:
                self._call("blockGlobalShortcuts", [False])
            self._stop_watchdog()

    def is_capturing(self) -> bool:
        return self._capturing

    def _on_capture_timeout(self) -> None:
        was = self._capturing
        self.set_capturing(False)
        if was:
            self.capture_timed_out.emit()

    def resync(self) -> None:
        """Re-apply every binding (retries failed ones). Safe to call any time."""
        if self._shut_down or not self._available:
            return
        self._applied.clear()
        self._failed_key.clear()
        self._sync()

    def shutdown(self) -> None:
        """Unblock shortcuts; keep the registrations (System Settings + next start) but mark
        them inactive so KDE stops grabbing the keys while the app is closed."""
        if self._shut_down:
            return
        # First: a clean exit deactivates the keys itself, and the watchdog must not fire later
        # (after an os.execv restart the PID lives on, or against a quickly relaunched instance).
        self._stop_inactive_watchdog()
        try:
            self.set_capturing(False)
        except Exception:
            traceback.print_exc()
        self._shut_down = True
        self._sync_timer.stop()
        self._capture_timer.stop()
        self._retry_timer.stop()
        try:
            self._library.sounds_changed.disconnect(self._schedule_sync)
            self._library.settings_changed.disconnect(self._schedule_sync)
        except Exception:
            pass
        if self._available:
            try:
                for action in self._applied:
                    self._call("setInactive", [self._action_id(action, "")], reply=False)
                self._bus.call(QDBusMessage.createMethodCall(  # flush: wait for the queue
                    self._service, _PATH, "org.freedesktop.DBus.Peer", "Ping"),
                    QDBus.CallMode.Block, CALL_TIMEOUT_MS)
            except Exception:
                traceback.print_exc()
        self._disconnect_signals()
        self._available = False

    # ================================================================ D-Bus plumbing
    def _call(self, member, args, path=_PATH, iface=_IFACE, reply=True):
        """Basic-typed call. Returns the reply arguments, or None on error/no reply."""
        msg = QDBusMessage.createMethodCall(self._service, path, iface, member)
        msg.setArguments(list(args))
        if not reply:
            self._bus.send(msg)
            return None
        if self._skip_blocking():
            return None
        r = self._bus.call(msg, QDBus.CallMode.Block, CALL_TIMEOUT_MS)
        if r.type() != QDBusMessage.MessageType.ReplyMessage:
            if r.errorName() in _TIMEOUT_ERRORS:
                self._stalled = True
            if r.errorName() in ("org.freedesktop.DBus.Error.NoReply",
                                 "org.freedesktop.DBus.Error.ServiceUnknown",
                                 "org.freedesktop.DBus.Error.Disconnected"):
                print(f"soundboard: kglobalaccel {member}: {r.errorMessage()}")
            return None
        return r.arguments()

    def _skip_blocking(self) -> bool:
        """Circuit breaker: once a call of this sync timed out, skip the other blocking calls
        (the sync is retried later) instead of waiting CALL_TIMEOUT_MS on each of them."""
        return self._syncing and self._stalled

    def _set_shortcut(self, action_id: list[str], keys: list[int], flags: int) -> list[int] | None:
        if self._skip_blocking():
            return None
        if self._iface is not None:
            try:
                r = QMetaObject.invokeMethod(
                    self._iface, "setShortcut", Qt.ConnectionType.DirectConnection,
                    Q_RETURN_ARG("QList<int>"), Q_ARG("QStringList", action_id),
                    Q_ARG("QList<int>", [int(k) for k in keys]), Q_ARG("uint", int(flags)))
                err = self._iface.lastError()
                if err.isValid() and err.type() != err.ErrorType.NoError:
                    if err.name() in _TIMEOUT_ERRORS:
                        self._stalled = True
                    print(f"soundboard: setShortcut: {err.message()}")
                    return None
                return [int(k) for k in (r or [])]
            except Exception:
                traceback.print_exc()
        return self._set_shortcut_gdbus(action_id, keys, flags)

    def _set_shortcut_gdbus(self, action_id, keys, flags) -> list[int] | None:
        """Fallback if QtDBus marshalling via the dynamic interface is not usable."""
        gdbus = shutil.which("gdbus")
        if not gdbus:
            return None
        try:
            out = subprocess.run(
                [gdbus, "call", "--session", "--dest", self._service, "--object-path", _PATH,
                 "--method", f"{_IFACE}.setShortcut", repr(list(action_id)),
                 "@ai " + repr([int(k) for k in keys]), f"uint32 {int(flags)}"],
                capture_output=True, text=True, timeout=2)
            if out.returncode != 0:
                return None
            m = re.search(r"\[([0-9,\s]*)\]", out.stdout)
            return [int(x) for x in m.group(1).split(",") if x.strip()] if m else []
        except subprocess.TimeoutExpired:
            self._stalled = True
            return None
        except Exception:
            traceback.print_exc()
            return None

    def _component_path(self) -> str:
        return "/component/" + re.sub(r"[^A-Za-z0-9_]", "_", self._component)

    def _component_actions(self) -> list[str]:
        r = self._call("shortcutNames", [], path=self._component_path(), iface=_COMP_IFACE)
        if not r or not isinstance(r[0], list):
            return []
        return [str(x) for x in r[0]]

    def _key_available(self, key: int) -> bool:
        r = self._call("isGlobalShortcutAvailable", [int(key), self._component])
        return bool(r and r[0])

    def _foreign_owner_via_gdbus(self, key: int) -> str | None:
        """getGlobalShortcutsByKey (a(ssssssaiai): PySide6 can't decode it) via bounded gdbus."""
        gdbus = shutil.which("gdbus")
        if not gdbus or self._skip_blocking():
            return None
        try:
            out = subprocess.run(
                [gdbus, "call", "--session", "--dest", self._service, "--object-path", _PATH,
                 "--method", f"{_IFACE}.getGlobalShortcutsByKey", str(int(key))],
                capture_output=True, text=True, timeout=1.5)
            if out.returncode != 0:
                return None
            text = re.sub(r"@a[a-z()]+ ", "", out.stdout.strip())
            value = ast.literal_eval(text)
            for info in (value[0] if value else []):
                # (actionUnique, actionFriendly, componentUnique, componentFriendly,
                #  contextUnique, contextFriendly, keys, defaultKeys)
                if len(info) >= 4 and info[2] != self._component:
                    return _describe([info[2], info[0], info[3], info[1]])
        except subprocess.TimeoutExpired:
            self._stalled = True
        except Exception:
            traceback.print_exc()
        return None

    def _connect_service(self, initial: bool = False) -> None:
        was = self._available
        self._available = False
        self._iface = None
        try:
            iface = self._bus.interface()
            if iface is None or not self._bus.isConnected():
                raise RuntimeError("no session bus")
            reg = iface.isServiceRegistered(self._service)
            if not (reg.isValid() and reg.value()):
                raise RuntimeError("service not registered")
            # QDBusInterface introspects synchronously with the default 25 s timeout: probe the
            # same call with our short timeout first, so a hung kglobalacceld can't freeze the UI.
            probe = self._bus.call(QDBusMessage.createMethodCall(
                self._service, _PATH, "org.freedesktop.DBus.Introspectable", "Introspect"),
                QDBus.CallMode.Block, CALL_TIMEOUT_MS)
            if probe.type() != QDBusMessage.MessageType.ReplyMessage \
                    and probe.errorName() in _TIMEOUT_ERRORS:
                self._schedule_retry()
                raise RuntimeError(probe.errorMessage() or "no reply")
            gi = QDBusInterface(self._service, _PATH, _IFACE, self._bus, self)
            if not gi.isValid():
                raise RuntimeError(gi.lastError().message())
            gi.setTimeout(CALL_TIMEOUT_MS)
            self._iface = gi
            self._available = True
            self._retry_ms = RETRY_MIN_MS
        except Exception as exc:
            if not initial:
                print(f"soundboard: global shortcuts not available: {exc}")
        if self._available:
            self._connect_signals()
            self._applied.clear()
            self._failed.clear()
            self._failed_key.clear()
            if initial:
                # First event-loop turn: the window is connected to error/status_changed by then.
                QTimer.singleShot(0, self, lambda: self._sync(cleanup_stale=True))
            else:
                self._sync(cleanup_stale=True)
        if was != self._available or (initial and not self._available):
            self.status_changed.emit()

    def _connect_signals(self) -> None:
        if self._signals_connected:
            return
        ok = self._bus.connect(self._service, self._component_path(), _COMP_IFACE,
                               "globalShortcutPressed", self, SLOT("_on_pressed(QDBusMessage)"))
        for sig in ("yourShortcutGotChanged", "yourShortcutsChanged"):
            self._bus.connect(self._service, _PATH, _IFACE, sig, self,
                              SLOT("_on_foreign_change(QDBusMessage)"))
        self._signals_connected = bool(ok)
        if not ok:
            print("soundboard: cannot receive global shortcut signals (D-Bus)")

    def _disconnect_signals(self) -> None:
        if not self._signals_connected:
            return
        self._signals_connected = False
        try:
            self._bus.disconnect(self._service, self._component_path(), _COMP_IFACE,
                                 "globalShortcutPressed", self, SLOT("_on_pressed(QDBusMessage)"))
            for sig in ("yourShortcutGotChanged", "yourShortcutsChanged"):
                self._bus.disconnect(self._service, _PATH, _IFACE, sig, self,
                                     SLOT("_on_foreign_change(QDBusMessage)"))
        except Exception:
            pass

    def _on_service_registered(self, _name: str) -> None:
        if not self._shut_down:
            self._retry_timer.stop()
            self._retry_ms = RETRY_MIN_MS
            self._disconnect_signals()
            self._connect_service()

    def _schedule_retry(self) -> None:
        """kglobalacceld did not answer: try again later, with a growing delay."""
        if self._shut_down or self._retry_timer.isActive():
            return
        print(f"soundboard: kglobalaccel not responding, retrying in {self._retry_ms // 1000} s")
        self._retry_timer.start(self._retry_ms)
        self._retry_ms = min(self._retry_ms * 2, RETRY_MAX_MS)

    def _on_retry(self) -> None:
        if self._shut_down:
            return
        if self._available:
            self._sync()                     # with cleanup: see _need_cleanup
        else:
            self._disconnect_signals()
            self._connect_service()

    def _on_service_unregistered(self, _name: str) -> None:
        if self._shut_down:
            return
        self._disconnect_signals()
        self._available = False
        self._iface = None
        self._applied.clear()
        self._failed.clear()
        self._failed_key.clear()
        self._capturing = False
        self._capture_timer.stop()
        self._retry_timer.stop()
        self._stop_watchdog()
        self._stop_inactive_watchdog()
        self.status_changed.emit()

    # ================================================================ capture watchdog
    def _start_watchdog(self) -> None:
        """If this process dies while shortcuts are blocked, a detached shell unblocks them
        shortly after the safety-net timeout."""
        self._stop_watchdog()
        gdbus = shutil.which("gdbus")
        if not gdbus:
            return
        secs = CAPTURE_TIMEOUT_MS // 1000 + 2
        cmd = (f"exec </dev/null >/dev/null 2>&1; "   # don't hold the caller's stdout/stderr
               f"sleep {secs}; exec timeout 5 {gdbus} call --session --dest {self._service} "
               f"--object-path {_PATH} --method {_IFACE}.blockGlobalShortcuts false")
        try:
            ok, pid = QProcess.startDetached("/bin/sh", ["-c", cmd])
            self._watchdog_pid = int(pid) if ok else 0
        except Exception:
            self._watchdog_pid = 0

    def _stop_watchdog(self) -> None:
        pid, self._watchdog_pid = self._watchdog_pid, 0
        if pid > 0:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass

    # ================================================================ crash watchdog
    def _update_inactive_watchdog(self) -> None:
        """Keys registered with SetPresent stay grabbed by KDE after a crash (kglobalacceld does
        not deactivate a component when its client disappears). One detached shell per process
        waits for this PID to die, then calls setInactive for every active action. Re-spawned
        when the set of active actions changes; killed by shutdown() (clean exit / os.execv)."""
        active: tuple[str, ...] = ()
        if self._available and not self._shut_down:
            active = tuple(sorted(a for a, v in self._applied.items() if v[2]))
        if active == self._inactive_wd_actions and (self._inactive_wd_pid or not active):
            return
        self._stop_inactive_watchdog()
        self._inactive_wd_actions = active
        gdbus, tail = shutil.which("gdbus"), shutil.which("tail")
        if not active or not gdbus or not tail:
            return
        q = shlex.quote
        to = shutil.which("timeout")
        calls = "\n".join(
            (f"{q(to)} 5 " if to else "")
            + f"{q(gdbus)} call --session --timeout 3 --dest {q(self._service)} "
              f"--object-path {_PATH} --method {_IFACE}.setInactive "
              f"{q(repr(self._action_id(a, '')))}"
            for a in active)
        # tail runs in the background so that SIGTERM (trap) also ends it; it exits non-zero
        # without --pid support (non-GNU tail): then do nothing.
        cmd = (f"exec </dev/null >/dev/null 2>&1\ntrap 'kill $w; exit 0' TERM INT HUP\n"
               f"{q(tail)} --pid={os.getpid()} -f /dev/null & w=$!\n"
               f"wait $w || exit 0\n{calls}\n")
        try:
            ok, pid = QProcess.startDetached("/bin/sh", ["-c", cmd])
            self._inactive_wd_pid = int(pid) if ok else 0
        except Exception:
            self._inactive_wd_pid = 0

    def _stop_inactive_watchdog(self) -> None:
        pid, self._inactive_wd_pid = self._inactive_wd_pid, 0
        self._inactive_wd_actions = ()
        if pid > 0:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass

    # ================================================================ syncing
    def _action_id(self, action: str, friendly: str) -> list[str]:
        return [self._component, action, COMPONENT_FRIENDLY, friendly]

    def _desired(self) -> dict[str, tuple[str, str]]:
        """action -> (hotkey, friendly name) from the Library. Friendly names are translated
        here (sync time): after a language change KDE shows the new names on the next start."""
        want: dict[str, tuple[str, str]] = {}
        for s in self._library.sounds:
            if s.hotkey_play:
                want[f"play/{s.id}"] = (s.hotkey_play, tr("Play: {name}", name=s.name))
            if s.hotkey_stop:
                want[f"stop/{s.id}"] = (s.hotkey_stop, tr("Stop: {name}", name=s.name))
        hk = self._library.settings.hotkey_stop_all
        if hk:
            want[STOP_ALL] = (hk, tr("Stop all sounds"))
        hk = self._library.settings.hotkey_pause
        if hk:
            want[PAUSE] = (hk, tr("Pause/resume all sounds"))
        return want

    @Slot()
    def _schedule_sync(self) -> None:
        if not self._shut_down and self._available:
            self._sync_timer.start()

    def _sync(self, cleanup_stale: bool = False) -> None:
        if self._shut_down or not self._available:
            return
        self._syncing, self._stalled = True, False
        try:
            self._do_sync(cleanup_stale or self._need_cleanup)
        except Exception:
            traceback.print_exc()
        finally:
            stalled = self._stalled
            self._syncing = self._stalled = False
        if stalled:
            self._need_cleanup = True
            self._schedule_retry()
        else:
            self._need_cleanup = False
            self._retry_timer.stop()
            self._retry_ms = RETRY_MIN_MS
        try:
            self._update_inactive_watchdog()
        except Exception:
            traceback.print_exc()

    def _do_sync(self, cleanup_stale: bool) -> None:
        enabled = bool(getattr(self._library.settings, "hotkeys_enabled", True))
        want = self._desired()
        before_failed = dict(self._failed)
        new_errors: list[str] = []

        if cleanup_stale:
            for action in self._component_actions():
                if action not in want:
                    self._call("unregister", [self._component, action])

        # 1) removed actions; release keys that change (a key may move between our actions)
        for action in list(self._applied):
            if action not in want:
                self._call("unregister", [self._component, action])
                del self._applied[action]
        for action in list(self._failed):
            if action not in want:
                del self._failed[action]
                self._failed_key.pop(action, None)
        to_bind: list[str] = []
        for action, (hk, friendly) in want.items():
            old = self._applied.get(action)
            if old is not None and old[0] == hk and old[2] == enabled:
                if old[1] != friendly:          # rename only
                    self._call("doRegister", [self._action_id(action, friendly)], reply=False)
                    self._applied[action] = (hk, friendly, enabled)
                continue
            if action in self._failed and old is None and \
                    self._failed_key.get(action) == (hk, enabled):
                continue                        # already failed with this key: retry on resync()
            to_bind.append(action)
            if old is not None and old[0] != hk:
                self._set_shortcut(self._action_id(action, friendly), [], _NO_AUTOLOADING)

        # 2) bind
        for action in to_bind:
            hk, friendly = want[action]
            aid = self._action_id(action, friendly)
            key = hotkey_to_int(hk)
            self._call("doRegister", [aid], reply=False)
            self._applied.pop(action, None)
            self._failed.pop(action, None)
            self._failed_key.pop(action, None)
            # Release our own (possibly persisted) key first, so the check only sees others.
            self._set_shortcut(aid, [], _NO_AUTOLOADING)
            reason = None
            if not key:
                reason = tr("Invalid shortcut")
            elif not self._key_available(key):
                owner = self.system_conflict(hk) or tr("another application or KDE action")
                reason = tr("Already used by {owner}", owner=owner)
            else:
                flags = _NO_AUTOLOADING | (_SET_PRESENT if enabled else 0)
                got = self._set_shortcut(aid, [key], flags)
                if got is None:
                    reason = tr("KDE didn't respond")
                elif key not in got:
                    reason = tr("Rejected by KDE")
                else:
                    owner = self._call("action", [key])
                    owner = owner[0] if owner else []
                    if owner and owner[0] != self._component:   # lost a race: give it back
                        self._set_shortcut(aid, [], _NO_AUTOLOADING)
                        reason = tr("Already used by {owner}", owner=_describe(owner))
            if self._stalled:
                # KDE stopped answering: the verdict for this key is unreliable. Leave it (and
                # the rest) neither applied nor failed: the retry binds them again.
                break
            if reason is None:
                self._applied[action] = (hk, friendly, enabled)
                if not enabled:
                    self._call("setInactive", [aid], reply=False)
            else:
                # Don't leave a key-less entry in System Settings.
                self._call("unregister", [self._component, action])
                self._failed[action] = reason
                self._failed_key[action] = (hk, enabled)
                if before_failed.get(action) != reason:
                    new_errors.append(tr("Shortcut {key} for «{name}» not activated: {reason}",
                                         key=hk, name=_label(friendly),
                                         reason=reason[0].lower() + reason[1:]))

        # 3) enabled -> disabled for unchanged bindings
        for action, (hk, friendly, was_enabled) in list(self._applied.items()):
            if was_enabled and not enabled:
                self._call("setInactive", [self._action_id(action, friendly)], reply=False)
                self._applied[action] = (hk, friendly, False)

        if self._failed != before_failed:
            self.status_changed.emit()
        for msg in new_errors:
            self.error.emit(msg)

    # ================================================================ incoming signals
    @Slot(QDBusMessage)
    def _on_pressed(self, msg: QDBusMessage) -> None:
        try:
            args = msg.arguments()
            if len(args) < 2 or args[0] != self._component or self._shut_down:
                return
            if not getattr(self._library.settings, "hotkeys_enabled", True):
                return
            action = str(args[1])
            self._dispatch(action)
        except Exception:
            traceback.print_exc()

    def _dispatch(self, action: str) -> None:
        engine = self._engine
        if engine is None:
            return
        if action == STOP_ALL:
            self.last_dispatch = (action, time.perf_counter())
            engine.stop_all()
            return
        if action == PAUSE:
            self.last_dispatch = (action, time.perf_counter())
            engine.toggle_pause()
            return
        kind, _, sound_id = action.partition("/")
        if not sound_id or self._library.get(sound_id) is None:
            return
        self.last_dispatch = (action, time.perf_counter())
        if kind == "play":
            engine.trigger(sound_id)
        elif kind == "stop":
            engine.stop(sound_id)

    @Slot(QDBusMessage)
    def _on_foreign_change(self, msg: QDBusMessage) -> None:
        """The user changed one of our keys in System Settings: adopt it into the Library
        (or put ours back if the Library refuses it, e.g. used elsewhere in the app)."""
        try:
            args = msg.arguments()
            if self._shut_down or not args or not isinstance(args[0], list) \
                    or len(args[0]) < 2 or args[0][0] != self._component:
                return
            QTimer.singleShot(0, self, lambda a=str(args[0][1]): self._adopt(a))
        except Exception:
            traceback.print_exc()

    def _adopt(self, action: str) -> None:
        if self._shut_down or not self._available or self._iface is None:
            return
        try:
            r = QMetaObject.invokeMethod(
                self._iface, "shortcut", Qt.ConnectionType.DirectConnection,
                Q_RETURN_ARG("QList<int>"), Q_ARG("QStringList", self._action_id(action, "")))
            keys = [int(k) for k in (r or []) if int(k)]
        except Exception:
            traceback.print_exc()
            return
        new = int_to_hotkey(keys[0]) if keys else None
        cur = self._desired().get(action)
        if (cur[0] if cur else None) == new:
            return
        try:
            if action == STOP_ALL:
                self._library.update_settings(hotkey_stop_all=new)
            elif action == PAUSE:
                self._library.update_settings(hotkey_pause=new)
            else:
                kind, _, sid = action.partition("/")
                if self._library.get(sid) is None:
                    return
                self._library.update_sound(sid, **{f"hotkey_{kind}": new})
        except ValueError as exc:
            self.error.emit(tr("Shortcut changed in System Settings not applied: {error}", error=exc))
            self._applied.pop(action, None)      # put ours back
            self._schedule_sync()


def _describe(owner: list) -> str:
    """"<Component>: <action>" from [compUnique, actionUnique, compFriendly, actionFriendly]."""
    comp = (owner[2] if len(owner) > 2 and owner[2] else owner[0]) or "?"
    act = (owner[3] if len(owner) > 3 and owner[3] else owner[1]) or "?"
    return f"{comp}: {act}"


def _label(friendly: str) -> str:
    return friendly.split(": ", 1)[1] if ": " in friendly else friendly
