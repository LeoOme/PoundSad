"""Application entry point: builds the Qt app and wires library, engine, router and UI.

Command line: ``python3 -m soundboard [--minimized] [soundpad://sound/url/<url> | <http(s) url>]``.
If an instance is already running, the link is forwarded to it (single-instance socket,
newline-delimited ``show`` / ``open <uri>`` / ``ping`` messages) and this process exits. A lock
file (``$XDG_RUNTIME_DIR/<socket name>.lock``, flock) makes near-simultaneous launches wait for
the instance that is still starting instead of becoming a second instance.
``--minimized`` (used by the login autostart entry, see autostart.py): with the "start minimized"
setting and a system tray, only the tray icon appears; audio, router and hotkeys start as usual.

Environment (tests): ``SOUNDBOARD_INSTANCE_ID=<id>`` uses the socket
``soundboard-single-instance-<id>`` instead of the default one; ``SOUNDBOARD_NO_ROUTER=1``
does not start the PipeWire router (no internal sink, no links);
``SOUNDBOARD_HOTKEY_COMPONENT=<name>`` registers the global hotkeys under another KGlobalAccel
component (tests: never touch the user's real "soundboard" bindings).

Restart (e.g. after a language change): ``Components.request_restart()`` runs the normal clean
shutdown, releases the single-instance socket and re-executes ``python -m soundboard`` in the
same process (same PID, cwd and environment; no ``--minimized``, no link).
"""
from __future__ import annotations

import os

# Must be set before QtMultimedia initialises (see audio_engine.py for the reasons):
# Qt's native PipeWire backend lets EasyEffects grab every stream, so use pipewire-pulse,
# and skip the slow hardware-decoder probe.
os.environ.setdefault("QT_AUDIO_BACKEND", "pulseaudio")
os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", ",")
os.environ.setdefault("QT_FFMPEG_ENCODING_HW_DEVICE_TYPES", ",")

import errno  # noqa: E402
import fcntl  # noqa: E402
import re  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from dataclasses import dataclass  # noqa: E402

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtGui import QKeySequence, QShortcut  # noqa: E402
from PySide6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from .i18n import tr  # noqa: E402

APP_ID = "soundboard"
_SOCKET_BASE = "soundboard-single-instance"
_MAX_MESSAGE = 64 * 1024


def _runtime_dir() -> str | None:
    base = os.environ.get("XDG_RUNTIME_DIR") or ""
    return base if base and os.path.isabs(base) and os.path.isdir(base) else None


def socket_name() -> str:
    """Single-instance socket; ``SOUNDBOARD_INSTANCE_ID`` isolates test instances. A full path
    in ``$XDG_RUNTIME_DIR`` (per user, mode 0700: no other user can pre-create or reach it)
    when available, else the bare name (Qt puts it in the temp dir)."""
    inst = re.sub(r"[^A-Za-z0-9_.-]", "", os.environ.get("SOUNDBOARD_INSTANCE_ID", ""))[:40]
    name = f"{_SOCKET_BASE}-{inst}" if inst else _SOCKET_BASE
    base = _runtime_dir()
    path = os.path.join(base, name) if base else name
    return path if len(os.fsencode(path)) < 108 else name   # sun_path limit


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Components:
    library: object
    engine: object
    router: object
    window: object
    importer: object = None
    hotkeys: object = None
    tray: object = None
    server: object = None
    import_server: object = None   # local import socket (import_server.py), started by launch()

    _done: bool = False

    def request_quit(self) -> None:
        """Normal quit (tray "Quit", Ctrl+Q): Qt closes the windows (the tray lets them close),
        then aboutToQuit -> shutdown(). A window may refuse (editor with unsaved edits asks)."""
        if self.tray is not None:
            self.tray.quitting = True
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def force_quit(self) -> None:
        """Non-cancellable quit (SIGTERM/SIGHUP/SIGQUIT/SIGINT: logout, terminal closed, Ctrl+C):
        no window is asked to close (a refusing window would cancel app.quit()), every event
        loop just exits; then aboutToQuit and main()'s finally -> shutdown() (idempotent)."""
        if self.tray is not None:
            self.tray.quitting = True
        try:
            window = self.window
            if window is not None and window.isVisible():   # as MainWindow.closeEvent does
                self.library.update_settings(
                    window_geometry=bytes(window.saveGeometry().toBase64()).decode("ascii"))
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None:
            app.exit(0)

    def request_restart(self) -> None:
        """Restart the app (settings: language change). Clean shutdown first (tray icon hidden,
        downloads aborted, hotkeys inactive, audio stopped, internal sink removed, config
        saved), then the single-instance socket is released, so the new image does not find
        a "running instance", and the process re-executes itself with ``-m soundboard``."""
        if self.tray is not None:
            self.tray.quitting = True
        try:
            window = self.window
            if window is not None:
                window.hide()
        except Exception:
            pass
        try:
            self.shutdown()
        except Exception:
            import traceback
            traceback.print_exc()
        self.release_instance_socket()
        argv = restart_argv()
        _ensure_importable()
        print("soundboard: restarting", flush=True)
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except Exception:
                pass
        try:
            os.execv(argv[0], argv)
        except OSError as exc:
            # exec failed (should not happen): start a fresh process instead, then quit.
            print(f"soundboard: restart via exec failed ({exc}); spawning a new process", flush=True)
            try:
                subprocess.Popen(argv, start_new_session=True, close_fds=True)
            finally:
                app = QApplication.instance()
                if app is not None:
                    app.quit()

    def release_instance_socket(self) -> None:
        """Stop listening on the single-instance socket and remove its file (idempotent)."""
        server, self.server = self.server, None
        if server is not None:
            try:
                server.close()
            except Exception:
                pass
        QLocalServer.removeServer(socket_name())

    def shutdown(self) -> None:
        """Idempotent: stop audio, remove PipeWire links and the internal sink, save config."""
        if self._done:
            return
        self._done = True
        try:
            if self.tray is not None:
                self.tray.shutdown()  # icon gone right away
        except Exception:
            pass
        try:
            if self.importer is not None:
                self.importer.abort_all()  # removes partial downloads
        except Exception:
            pass
        try:
            if self.import_server is not None:
                self.import_server.shutdown()  # socket removed, copy in progress aborted
        except Exception:
            pass
        try:
            if self.hotkeys is not None:
                # unblocks global shortcuts; keeps the bindings but marks them inactive
                self.hotkeys.shutdown()
        except Exception:
            pass
        try:
            self.engine.shutdown()
        finally:
            try:
                self.router.shutdown()
            finally:
                self.library.flush()


def restart_argv() -> list[str]:
    """Command line of a restart: the plain app (never ``--minimized`` nor a link). Installed
    from a package: its launcher (which sets the module path itself)."""
    from .autostart import packaged_launcher
    launcher = packaged_launcher()
    if launcher:
        return [launcher]
    return [sys.executable, "-m", "soundboard"]


def _ensure_importable() -> None:
    """The re-executed ``-m soundboard`` keeps the cwd; if the package is not importable from
    there (started from elsewhere with sys.path tweaks), add its parent folder to PYTHONPATH."""
    parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        if os.path.samefile(os.getcwd(), parent):
            return
    except OSError:
        pass
    paths = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    if parent not in paths:
        os.environ["PYTHONPATH"] = os.pathsep.join([parent, *paths])


def build(config_path=None, start_router: bool = True) -> Components:
    """Create and wire every component. Requires an existing QApplication."""
    from .audio_engine import AudioEngine
    from .config import Library
    from .hotkeys import HotkeyController
    from .pipewire_router import PipeWireRouter
    from .ui.main_window import MainWindow
    from .web_import import WebImporter

    library = Library(config_path)
    # Language must be chosen before any UI text is created (changing it needs a restart).
    from . import i18n
    i18n.init(library.settings.language)
    router = PipeWireRouter()
    engine = AudioEngine(library)

    # The engine must never play the "mic copy" while the internal sink is missing:
    # Qt would silently fall back to the default output (the user's headphones).
    router.sink_ready_changed.connect(engine.set_inject_sink_ready)
    engine.set_inject_sink_ready(router.is_sink_ready())

    def sync_router_target() -> None:
        s = library.settings
        target = s.mic_source if (s.mic_enabled and s.mic_source) else None
        if router.target_source() != target:
            router.set_target_source(target)

    library.settings_changed.connect(sync_router_target)
    if start_router:
        router.start()
    sync_router_target()

    # Global hotkeys (KDE KGlobalAccel); degrades to "not available" without it.
    hotkeys = HotkeyController(library, engine)

    window = MainWindow(library, engine, router, hotkeys=hotkeys)
    startup = getattr(window.settings_page, "startup", None)  # startup card: autostart errors
    if startup is not None:
        startup.message.connect(window.show_message)
    importer = WebImporter(library, window)
    _wire_importer(importer, window)
    parts = Components(library, engine, router, window, importer, hotkeys)
    window.restart_hook = parts.request_restart   # settings: "restart now" after a language change
    return parts


def _wire_importer(importer, window) -> None:
    """Toasts for web downloads; the new sound is selected and scrolled into view."""
    window.set_web_importer(importer)
    importer.started.connect(
        lambda name: window.show_message(tr("Downloading: {name}…", name=name), "info"))

    def on_finished(sound_id: str, name: str) -> None:
        window.show_message(tr("Added: {name}", name=name), "info")
        window.select_sound(sound_id)

    importer.finished.connect(on_finished)
    importer.failed.connect(lambda msg: window.show_message(msg, "error"))


def _start_import_server(parts: Components):
    """Local import socket for other apps (Nagare...): docs/IMPORT_PROTOCOL.md."""
    from .import_server import ImportServer
    srv = ImportServer(parts.library, parts.window)
    window = parts.window

    def on_imported(sound_id: str, name: str, source: str, show: bool) -> None:
        if source:
            window.show_message(tr("Added from {source}: {name}", source=source, name=name), "info")
        else:
            window.show_message(tr("Added: {name}", name=name), "info")
        window.select_sound(sound_id)
        if show:
            if parts.tray is not None:
                parts.tray.show_window()
            else:
                _raise_window(window)

    srv.imported.connect(on_imported)
    srv.failed.connect(lambda msg: window.show_message(msg, "error"))
    srv.start()
    return srv


def _raise_window(window) -> None:
    if window.isMinimized():
        window.showNormal()  # keep a maximized window maximized otherwise
    else:
        window.show()
    window.raise_()
    window.activateWindow()


def _notify_running_instance(uri: str | None = None, quiet: bool = False) -> bool:
    """Return True if another instance is running; ask it to show its window and, with
    ``uri``, to import that link. ``quiet`` (no uri): only check, don't show anything."""
    sock = QLocalSocket()
    sock.connectToServer(socket_name())
    if not sock.waitForConnected(300):
        return False
    line = f"open {uri}" if uri else ("ping" if quiet else "show")
    sock.write(line.replace("\n", " ").replace("\r", " ").encode("utf-8") + b"\n")
    sock.flush()
    sock.waitForBytesWritten(1000)
    sock.disconnectFromServer()
    if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
        sock.waitForDisconnected(1000)
    return True


def _handle_message(parts: Components, line: str) -> None:
    line = line.strip()
    if line == "ping":
        return
    if parts.tray is not None:
        parts.tray.show_window()  # also when the window is hidden in the tray
    else:
        _raise_window(parts.window)
    if line.startswith("open "):
        uri = line[5:].strip()
        if uri and parts.importer is not None:
            parts.importer.import_url(uri)


_instance_lock_fd: int | None = None  # held for the process lifetime (released at exit / exec)


def _instance_lock_path() -> str:
    """Lock file next to the socket: ``$XDG_RUNTIME_DIR`` (else the config dir), same suffix."""
    base = _runtime_dir()
    if base is None:
        from .config import config_dir
        base = str(config_dir())
    return os.path.join(base, os.path.basename(socket_name()) + ".lock")


def _try_instance_lock() -> bool:
    """Take the single-instance lock (non-blocking). False: another process holds it (an
    instance is starting up). On I/O errors the lock is skipped (True: start anyway)."""
    global _instance_lock_fd
    if _instance_lock_fd is not None:
        return True
    path = _instance_lock_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)  # non-inheritable: freed at exec
    except OSError as exc:
        print(f"soundboard: cannot open the instance lock {path}: {exc}", flush=True)
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return False
        print(f"soundboard: cannot lock {path}: {exc}", flush=True)
        return True
    _instance_lock_fd = fd
    return True


def _listen_for_instances(parts: Components) -> QLocalServer:
    name = socket_name()
    window = parts.window
    QLocalServer.removeServer(name)  # stale socket after a crash (main() holds the instance lock)
    server = QLocalServer(window)

    def on_connection():
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            if conn is None:
                return
            buf = bytearray()
            state = {"handled": False}

            def drain(conn=conn, buf=buf, state=state, final=False):
                buf.extend(bytes(conn.readAll()))
                while b"\n" in buf:
                    raw, _, rest = bytes(buf).partition(b"\n")
                    buf[:] = rest
                    state["handled"] = True
                    _handle_message(parts, raw.decode("utf-8", errors="replace"))
                if len(buf) > _MAX_MESSAGE:
                    buf.clear()
                    conn.abort()
                    return
                if final:
                    tail = bytes(buf).strip()
                    buf.clear()
                    if tail or not state["handled"]:
                        # old clients / no newline: treat as a message (or a plain "show")
                        _handle_message(parts, tail.decode("utf-8", errors="replace") or "show")

            conn.readyRead.connect(drain)
            conn.disconnected.connect(lambda c=conn, d=drain: (d(final=True), c.deleteLater()))
            if conn.bytesAvailable():
                drain()

    server.newConnection.connect(on_connection)
    if not server.listen(name):
        print(f"soundboard: cannot listen on socket {name}: {server.errorString()}")
    return server


def _uri_from_args(args: list[str]) -> str | None:
    for a in args:
        if a and not a.startswith("-"):
            return a
    return None


def parse_args(args: list[str]) -> tuple[str | None, bool]:
    """-> (uri or None, --minimized)."""
    return _uri_from_args(args), "--minimized" in args


def launch(app: QApplication, *, uri: str | None = None, minimized: bool = False, config_path=None,
           start_router: bool = True, tray_available=None) -> Components:
    """Build everything, listen for other instances, set up the tray and show the window (or,
    with ``minimized`` + settings.start_minimized + a tray, only the tray icon).
    ``tray_available``: None = ask Qt; bool/callable = test hook (see tray.TrayController)."""
    from .tray import TrayController
    from .ui.hotkey_edit import capture_active

    parts = build(config_path, start_router=start_router)
    parts.server = _listen_for_instances(parts)  # parented to the window
    if not _env_flag("SOUNDBOARD_NO_IMPORT_SERVER"):
        parts.import_server = _start_import_server(parts)
    parts.tray = TrayController(parts.library, parts.engine, parts.window, parts.request_quit,
                                available=tray_available)
    QShortcut(QKeySequence("Ctrl+Q"), parts.window,
              activated=lambda: None if capture_active() else parts.request_quit())
    app.aboutToQuit.connect(parts.shutdown)
    parts.tray.start(minimized)
    if uri:
        QTimer.singleShot(0, lambda: parts.importer.import_url(uri))
    return parts


_INSTANCE_WAIT_S = 15.0
_QUIT_SIGNALS = ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT")


def install_signal_handlers(parts: Components) -> None:
    """Ctrl+C / SIGTERM (logout) / SIGHUP (terminal closed) / SIGQUIT -> non-cancellable clean
    quit, so the internal sink, links and active shortcuts are always removed."""
    for name in _QUIT_SIGNALS:
        signal.signal(getattr(signal, name), lambda *_: parts.force_quit())


def main() -> int:
    app = QApplication(sys.argv)
    from . import APP_NAME
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setDesktopFileName(APP_ID)  # Wayland app_id -> matches soundboard.desktop (taskbar icon)

    uri, minimized = parse_args(app.arguments()[1:])
    quiet = minimized and not uri
    if _notify_running_instance(uri, quiet=quiet):
        return 0
    # No instance listening. Two near-simultaneous launches: the loser of the lock waits for
    # the winner to listen (it is still building) and forwards its request there.
    deadline = time.monotonic() + _INSTANCE_WAIT_S
    while not _try_instance_lock():
        if _notify_running_instance(uri, quiet=quiet):
            return 0
        if time.monotonic() > deadline:
            print("soundboard: another instance is starting but does not answer; giving up",
                  file=sys.stderr, flush=True)
            return 1
        time.sleep(0.2)

    parts = launch(app, uri=uri, minimized=minimized,
                   start_router=not _env_flag("SOUNDBOARD_NO_ROUTER"))

    install_signal_handlers(parts)
    tick = QTimer()
    tick.start(250)
    tick.timeout.connect(lambda: None)  # lets the Python interpreter run signal handlers

    try:
        return app.exec()
    finally:
        parts.shutdown()
