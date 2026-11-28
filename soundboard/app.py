"""Application entry point: builds the Qt app and wires library, engine, router and UI.

Command line: ``python3 -m soundboard [--minimized] [soundpad://sound/url/<url> | <http(s) url>]``.
If an instance is already running, the link is forwarded to it (single-instance socket,
newline-delimited ``show`` / ``open <uri>`` / ``ping`` messages) and this process exits.
``--minimized`` (used by the login autostart entry, see autostart.py): with the "start minimized"
setting and a system tray, only the tray icon appears; audio, router and hotkeys start as usual.

Environment (tests): ``SOUNDBOARD_INSTANCE_ID=<id>`` uses the socket
``soundboard-single-instance-<id>`` instead of the default one; ``SOUNDBOARD_NO_ROUTER=1``
does not start the PipeWire router (no internal sink, no links);
``SOUNDBOARD_HOTKEY_COMPONENT=<name>`` registers the global hotkeys under another KGlobalAccel
component (tests: never touch the user's real "soundboard" bindings).
"""
from __future__ import annotations

import os

# Must be set before QtMultimedia initialises (see audio_engine.py for the reasons):
# Qt's native PipeWire backend lets EasyEffects grab every stream, so use pipewire-pulse,
# and skip the slow hardware-decoder probe.
os.environ.setdefault("QT_AUDIO_BACKEND", "pulseaudio")
os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", ",")
os.environ.setdefault("QT_FFMPEG_ENCODING_HW_DEVICE_TYPES", ",")

import re  # noqa: E402
import signal  # noqa: E402
import sys  # noqa: E402
from dataclasses import dataclass  # noqa: E402

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtGui import QKeySequence, QShortcut  # noqa: E402
from PySide6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

APP_ID = "soundboard"
_SOCKET_BASE = "soundboard-single-instance"
_MAX_MESSAGE = 64 * 1024


def socket_name() -> str:
    """Single-instance socket; ``SOUNDBOARD_INSTANCE_ID`` isolates test instances."""
    inst = re.sub(r"[^A-Za-z0-9_.-]", "", os.environ.get("SOUNDBOARD_INSTANCE_ID", ""))[:40]
    return f"{_SOCKET_BASE}-{inst}" if inst else _SOCKET_BASE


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

    _done: bool = False

    def request_quit(self) -> None:
        """Normal quit (tray "Esci", Ctrl+Q, SIGINT/SIGTERM): Qt closes the windows (the tray
        lets them close), then aboutToQuit -> shutdown()."""
        if self.tray is not None:
            self.tray.quitting = True
        app = QApplication.instance()
        if app is not None:
            app.quit()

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
    startup = getattr(window.settings_page, "startup", None)  # "Avvio" card: autostart errors
    if startup is not None:
        startup.message.connect(window.show_message)
    importer = WebImporter(library, window)
    _wire_importer(importer, window)
    return Components(library, engine, router, window, importer, hotkeys)


def _wire_importer(importer, window) -> None:
    """Toasts for web downloads; the new sound is selected and scrolled into view."""
    window.set_web_importer(importer)
    importer.started.connect(lambda name: window.show_message(f"Scaricamento: {name}…", "info"))

    def on_finished(sound_id: str, name: str) -> None:
        window.show_message(f"Aggiunto: {name}", "info")
        window.select_sound(sound_id)

    importer.finished.connect(on_finished)
    importer.failed.connect(lambda msg: window.show_message(msg, "error"))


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


def _listen_for_instances(parts: Components) -> QLocalServer:
    name = socket_name()
    window = parts.window
    QLocalServer.removeServer(name)  # stale socket after a crash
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
        print(f"soundboard: impossibile aprire il socket {name}: {server.errorString()}")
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
    parts.tray = TrayController(parts.library, parts.engine, parts.window, parts.request_quit,
                                available=tray_available)
    QShortcut(QKeySequence("Ctrl+Q"), parts.window,
              activated=lambda: None if capture_active() else parts.request_quit())
    app.aboutToQuit.connect(parts.shutdown)
    parts.tray.start(minimized)
    if uri:
        QTimer.singleShot(0, lambda: parts.importer.import_url(uri))
    return parts


def main() -> int:
    app = QApplication(sys.argv)
    from . import APP_NAME
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setDesktopFileName(APP_ID)  # Wayland app_id -> matches soundboard.desktop (taskbar icon)

    uri, minimized = parse_args(app.arguments()[1:])
    if _notify_running_instance(uri, quiet=minimized and not uri):
        return 0

    parts = launch(app, uri=uri, minimized=minimized,
                   start_router=not _env_flag("SOUNDBOARD_NO_ROUTER"))

    # Ctrl+C / SIGTERM (e.g. logout) -> clean quit, so the internal sink and links are removed.
    signal.signal(signal.SIGINT, lambda *_: parts.request_quit())
    signal.signal(signal.SIGTERM, lambda *_: parts.request_quit())
    tick = QTimer()
    tick.start(250)
    tick.timeout.connect(lambda: None)  # lets the Python interpreter run signal handlers

    try:
        return app.exec()
    finally:
        parts.shutdown()
