"""System tray icon: keeps the soundboard (and its global hotkeys) running without a window.

``TrayController`` owns the ``QSystemTrayIcon``, its menu, the close-to-tray behaviour and the
``--minimized`` start. Tray availability is injectable (``available=True/False`` or a callable), so
the logic can be tested offscreen, where ``QSystemTrayIcon`` usually reports "not available".
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import APP_NAME
from .i18n import tr
from .ui import theme

TRAY_WAIT_MS = 15_000      # --minimized at login: how long to wait for the panel's tray to appear
TRAY_POLL_MS = 500


def close_notice() -> str:
    """One-time notification shown the first time closing the window keeps the app running."""
    return tr("{app} keeps running in the notification area: shortcuts keep working. "
              "To quit it, use Quit in the icon menu.", app=APP_NAME)


def system_tray_available() -> bool:
    try:
        return bool(QSystemTrayIcon.isSystemTrayAvailable())
    except Exception:
        return False


def _paint_mark(p: QPainter, side: float) -> None:
    """The app mark (four rounded squares in the accent gradient), like ui/icons.py "logo",
    with slightly bigger squares so it stays readable at 16-22 px."""
    p.setRenderHint(QPainter.Antialiasing, True)
    grad = QLinearGradient(QPointF(0, 0), QPointF(side, side))
    grad.setColorAt(0.0, QColor(theme.ACCENT))
    grad.setColorAt(1.0, QColor(theme.ACCENT_2))
    p.setPen(Qt.NoPen)
    p.setBrush(grad)
    pad, gap = side * 0.06, side * 0.08
    cell = (side - 2 * pad - gap) / 2
    radius = cell * 0.3
    for cx in (0, 1):
        for cy in (0, 1):
            p.drawRoundedRect(QRectF(pad + cx * (cell + gap), pad + cy * (cell + gap), cell, cell),
                              radius, radius)
    # play triangle in the top-left square, cut out of the gradient
    c = QRectF(pad, pad, cell, cell).center()
    t = cell * 0.22
    p.setBrush(QColor(theme.CHROME))
    p.drawPolygon([QPointF(c.x() - t * 0.8, c.y() - t), QPointF(c.x() - t * 0.8, c.y() + t),
                   QPointF(c.x() + t * 1.1, c.y())])


def tray_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 22, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        _paint_mark(p, size)
        p.end()
        icon.addPixmap(pm)
    return icon


class TrayController(QObject):
    """Tray icon + menu, close-to-tray and the hidden (``--minimized``) start.

    ``quit_fn`` must run the app's normal clean quit (``QApplication.quit()`` -> ``aboutToQuit`` ->
    ``Components.shutdown``). ``available``: None = ask Qt; bool or callable = test hook.
    """

    notified = Signal(str)          # a tray notification was shown (text); used by tests

    def __init__(self, library, engine, window, quit_fn, available=None, parent=None):
        super().__init__(parent if parent is not None else window)
        self.library = library
        self.engine = engine
        self.window = window
        self._quit_fn = quit_fn
        if available is None:
            self._probe = system_tray_available
        elif callable(available):
            self._probe = available
        else:
            self._probe = lambda v=bool(available): v
        self.quitting = False
        self.icon: QSystemTrayIcon | None = None
        self._wait_timer: QTimer | None = None
        self._wait_left = 0

        self.menu = QMenu()
        self.menu.setObjectName("trayMenu")
        self.act_toggle = QAction(tr("Show {app}", app=APP_NAME), self.menu)
        self.act_pause = QAction(tr("Pause"), self.menu)
        self.act_stop = QAction(tr("Stop all"), self.menu)
        self.act_monitor = QAction(tr("Hear myself"), self.menu, checkable=True)
        self.act_mic = QAction(tr("Play into microphone"), self.menu, checkable=True)
        self.act_hotkeys = QAction(tr("Shortcuts on"), self.menu, checkable=True)
        self.act_quit = QAction(tr("Quit"), self.menu)
        for a in (self.act_toggle, self.act_pause, self.act_stop):
            self.menu.addAction(a)
        self.menu.addSeparator()
        for a in (self.act_monitor, self.act_mic, self.act_hotkeys):
            self.menu.addAction(a)
        self.menu.addSeparator()
        self.menu.addAction(self.act_quit)

        self.act_toggle.triggered.connect(self.toggle_window)
        self.act_pause.triggered.connect(self.engine.toggle_pause)
        self.act_stop.triggered.connect(self.engine.stop_all)
        self.act_monitor.triggered.connect(self._set_monitor)
        self.act_mic.triggered.connect(self._set_mic)
        self.act_hotkeys.triggered.connect(self._set_hotkeys)
        self.act_quit.triggered.connect(self.quit)
        self.menu.aboutToShow.connect(self.sync)

        self._controller = getattr(window, "controller", None)
        if self._controller is not None:   # settings + router state (injected apps, sink)
            self._controller.changed.connect(self.sync)
        else:
            library.settings_changed.connect(self.sync)
        hk = getattr(window, "hotkey_bridge", None)
        if hk is not None:
            hk.changed.connect(self.sync)
        window.installEventFilter(self)
        window.close_hook = self.handle_close   # see MainWindow.closeEvent

        if self._probe():
            self._create_icon()
        self._update_settings_page()
        self.sync()

    # --- availability
    def is_available(self) -> bool:
        return self.icon is not None

    def _create_icon(self) -> None:
        if self.icon is not None:
            return
        self.icon = QSystemTrayIcon(tray_icon(), self)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._on_activated)
        QApplication.instance().setQuitOnLastWindowClosed(False)
        self._update_settings_page()
        self.sync()
        self.icon.show()

    def _update_settings_page(self) -> None:
        page = getattr(self.window, "settings_page", None)
        card = getattr(page, "startup", None)
        if card is not None:
            card.set_tray_available(self.is_available())

    def start(self, minimized: bool) -> None:
        """Show the window, or (``--minimized`` + "start minimized" setting) only the tray icon.
        At login the panel may not be ready yet: wait up to TRAY_WAIT_MS for it, then fall back
        to showing the window. Audio, router and hotkeys are already running either way."""
        if not (minimized and getattr(self.library.settings, "start_minimized", True)):
            self.show_window()
            return
        if self.is_available():
            return
        self._wait_left = TRAY_WAIT_MS
        self._wait_timer = QTimer(self)
        self._wait_timer.setInterval(TRAY_POLL_MS)
        self._wait_timer.timeout.connect(self._poll_tray)
        self._wait_timer.start()

    def _poll_tray(self) -> None:
        self._wait_left -= TRAY_POLL_MS
        if self._probe():
            self._wait_timer.stop()
            self._create_icon()
        elif self._wait_left <= 0:
            self._wait_timer.stop()
            if not self.window.isVisible():
                self.show_window()   # no tray: the window is the only way to reach the app

    def waiting_for_tray(self) -> bool:
        return self._wait_timer is not None and self._wait_timer.isActive()

    # --- window
    def window_shown(self) -> bool:
        w = self.window
        return w.isVisible() and not w.isMinimized()

    def show_window(self) -> None:
        w = self.window
        if w.isMinimized():
            w.showNormal()
        else:
            w.show()
        w.raise_()
        w.activateWindow()

    def hide_window(self) -> None:
        self._save_geometry()
        self.window.hide()

    def toggle_window(self) -> None:
        if self.window_shown():
            self.hide_window()
        else:
            self.show_window()

    def _save_geometry(self) -> None:
        try:
            self.library.update_settings(
                window_geometry=bytes(self.window.saveGeometry().toBase64()).decode("ascii"))
        except Exception:
            pass

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_window()

    def eventFilter(self, obj, ev):
        if obj is self.window and ev.type() in (QEvent.Show, QEvent.Hide, QEvent.WindowStateChange):
            QTimer.singleShot(0, self.sync)
        return False

    # --- close / quit
    def handle_close(self) -> bool:
        """Called by MainWindow.closeEvent (geometry already saved). True = just hide the window."""
        if self.quitting:
            return False
        if self.is_available() and self.library.settings.close_to_tray:
            if not self.library.settings.tray_notice_shown:
                try:
                    self.library.update_settings(tray_notice_shown=True)
                except Exception:
                    pass
                self.notify(close_notice())
            return True
        if self.is_available():
            # quitOnLastWindowClosed is off while the tray exists: quit explicitly
            QTimer.singleShot(0, self.quit)
        return False

    def notify(self, text: str) -> None:
        if self.icon is not None:
            self.icon.showMessage(APP_NAME, text, self.icon.icon(), 10_000)
        self.notified.emit(text)

    def quit(self) -> None:
        """Normal clean exit (router sink removed, hotkeys inactive, config flushed)."""
        self.quitting = True
        self._quit_fn()

    def shutdown(self) -> None:
        if self._wait_timer is not None:
            self._wait_timer.stop()
        if self.icon is not None:
            self.icon.hide()

    # --- menu actions
    def _set_monitor(self, on: bool) -> None:
        if self._controller is not None:
            self._controller.set_monitor_enabled(on)
        else:
            self.library.update_settings(monitor_enabled=bool(on))

    def _set_mic(self, on: bool) -> None:
        if self._controller is not None:
            self._controller.set_mic_enabled(on)   # also retargets the router
        else:
            self.library.update_settings(mic_enabled=bool(on))

    def _set_hotkeys(self, on: bool) -> None:
        self.library.update_settings(hotkeys_enabled=bool(on))

    # --- state
    def _cable_mode(self) -> bool:
        """Windows/macOS virtual-cable mode (see device_router.py)."""
        try:
            return bool(self._controller is not None and self._controller.is_cable_mode())
        except AttributeError:
            return False

    def status_lines(self) -> list[str]:
        s = self.library.settings
        if not s.mic_enabled:
            mic = tr("Microphone: off")
        elif self._cable_mode() and not self._controller.mic_available():
            mic = tr("Microphone: no virtual cable")
        elif not s.mic_source and not self._cable_mode():
            mic = tr("Microphone: choose a source")
        else:
            text = tr("active")
            if self._controller is not None:
                try:
                    text = self._controller.mic_status()[0]
                    text = text[:1].lower() + text[1:]
                except Exception:
                    pass
            mic = tr("Microphone: {status}", status=text)
        keys = tr("Shortcuts: on") if s.hotkeys_enabled else tr("Shortcuts: off")
        return [mic, keys]

    def tooltip(self) -> str:
        return APP_NAME + "\n" + "\n".join(self.status_lines())

    def sync(self) -> None:
        s = self.library.settings
        self.act_toggle.setText(tr("Hide") if self.window_shown() else tr("Show {app}", app=APP_NAME))
        eng = self.engine
        last = eng.last_sound_id()
        sound = self.library.get(last) if last else None
        if eng.is_paused():
            self.act_pause.setText(tr("Resume"))
            self.act_pause.setEnabled(True)
        elif eng.can_pause() or sound is None:
            self.act_pause.setText(tr("Pause"))
            self.act_pause.setEnabled(eng.can_pause())
        else:
            self.act_pause.setText(tr("Play «{name}»", name=sound.name))
            self.act_pause.setEnabled(True)
        for act, value in ((self.act_monitor, s.monitor_enabled), (self.act_mic, s.mic_enabled),
                           (self.act_hotkeys, s.hotkeys_enabled)):
            if act.isChecked() != bool(value):
                act.setChecked(bool(value))   # actions are wired to triggered(): no feedback loop
        if self._cable_mode():
            self.act_mic.setEnabled(self._controller.mic_available() or s.mic_enabled)
        else:
            self.act_mic.setEnabled(bool(s.mic_source))
        if self.icon is not None:
            tip = self.tooltip()
            if self.icon.toolTip() != tip:
                self.icon.setToolTip(tip)
