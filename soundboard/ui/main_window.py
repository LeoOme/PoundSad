"""Main window: sidebar, sound grid/list with detail panel, settings page, bottom bar."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QByteArray, QEasingCurve, QPoint, QPropertyAnimation, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from .. import APP_NAME
from ..config import SUPPORTED_IMAGE_EXTS, SUPPORTED_MEDIA_EXTS
from ..i18n import tr
from . import theme
from .dialogs import EditSoundDialog, choose_audio_files, choose_image, confirm_delete
from .hotkey_edit import HotkeyBridge, capture_active
from .icons import SoundIconCache, draw_symbol, symbol_icon, symbol_pixmap
from .panels import (
    DetailPanel,
    OutputController,
    SettingsPage,
    other_policy_options,
    same_policy_options,
)
from .sound_views import SoundFilterProxy, SoundModel, SoundView
from .timeline import PlaybackTimeline
from .widgets import (
    DropButton,
    IconToolButton,
    NavButton,
    Segmented,
    StatusLabel,
    ToggleSwitch,
    VolumeSlider,
    vline,
)

PANEL_AUTO_HIDE_WIDTH = 900


# --- Small pieces ---------------------------------------------------------------

class Toast(QFrame):
    """Non-modal message that fades out."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setAttribute(Qt.WA_StyledBackground, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 14, 8)
        lay.setSpacing(10)
        self._dot = QLabel()
        self._dot.setFixedSize(16, 16)
        self._text = QLabel()
        self._text.setWordWrap(True)
        self._text.setMaximumWidth(520)
        lay.addWidget(self._dot, 0, Qt.AlignTop)
        lay.addWidget(self._text, 1)
        self._effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._effect)
        self._anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._anim.setEasingCurve(QEasingCurve.InOutQuad)
        self._anim.finished.connect(self._on_anim_done)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.fade_out)
        self.hide()

    def show_message(self, text: str, level: str = "info") -> None:
        color = {"error": theme.DANGER, "warn": theme.WARNING}.get(level, theme.ACCENT)
        symbol = "warning" if level in ("error", "warn") else "music"
        self._dot.setPixmap(symbol_pixmap(symbol, 16, color, self.devicePixelRatioF()))
        self.setStyleSheet(
            f"Toast {{ background: {theme.SURFACE_3}; border-radius: 10px;"
            f" border: 1px solid {theme.qcolor(color, 0.45).name(QColor.HexArgb)}; }}")
        self._text.setText(text)
        self.adjustSize()
        self.reposition()
        self._anim.stop()
        self._effect.setOpacity(1.0)
        self.show()
        self.raise_()
        self._timer.start(6500 if level == "error" else 4000)

    def reposition(self) -> None:
        p = self.parentWidget()
        if p is None:
            return
        self.adjustSize()
        w = min(self.sizeHint().width(), p.width() - 40)
        self.resize(w, self.heightForWidth(w) if self.hasHeightForWidth() else self.sizeHint().height())
        self.move((p.width() - self.width()) // 2, p.height() - self.height() - 18)

    def fade_out(self) -> None:
        self._anim.stop()
        self._anim.setDuration(450)
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(0.0)
        self._anim.start()

    def _on_anim_done(self) -> None:
        if self._effect.opacity() <= 0.01:
            self.hide()

    def mousePressEvent(self, e):
        self.fade_out()


class _EmptyState(QWidget):
    def __init__(self, on_add, parent=None):
        super().__init__(parent)
        self._drag = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(10)
        lay.addStretch(1)
        self._icon = QLabel()
        self._icon.setAlignment(Qt.AlignCenter)
        self._icon.setFixedHeight(84)
        lay.addWidget(self._icon)
        self._title = QLabel()
        self._title.setObjectName("emptyTitle")
        self._title.setAlignment(Qt.AlignCenter)
        lay.addWidget(self._title)
        self._hint = QLabel()
        self._hint.setObjectName("dim")
        self._hint.setAlignment(Qt.AlignCenter)
        self._hint.setWordWrap(True)
        lay.addWidget(self._hint)
        lay.addSpacing(8)
        self._button = QPushButton(tr("Add sounds"))
        self._button.setObjectName("primary")
        self._button.setIcon(symbol_icon("plus", theme.ACCENT_TEXT))
        self._button.setCursor(Qt.PointingHandCursor)
        self._button.clicked.connect(on_add)
        lay.addWidget(self._button, 0, Qt.AlignHCenter)
        lay.addStretch(2)
        self.set_mode("empty")

    def set_mode(self, mode: str, query: str = "") -> None:
        dpr = self.devicePixelRatioF()
        if mode == "empty":
            self._icon.setPixmap(self._badge("music", dpr))
            self._title.setText(tr("No sounds"))
            self._hint.setText(tr("Drop audio or video files here, or press Add sounds"))
            self._button.show()
        else:
            self._icon.setPixmap(self._badge("search", dpr))
            self._title.setText(tr("No results"))
            self._hint.setText(tr("No sound matches “{query}”", query=query))
            self._button.hide()

    @staticmethod
    def _badge(symbol: str, dpr: float):
        from PySide6.QtGui import QPixmap
        side = 76
        pm = QPixmap(int(side * dpr), int(side * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.SURFACE_2))
        p.drawRoundedRect(QRectF(0, 0, side, side), 22, 22)
        draw_symbol(p, symbol, QRectF(20, 20, 36, 36), QColor(theme.ACCENT))
        p.end()
        return pm

    def set_drag_active(self, on: bool) -> None:
        self._drag = on
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        if self._drag:
            from PySide6.QtGui import QPen
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(theme.ACCENT), 2, Qt.DashLine))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(8, 8, -8, -8), 14, 14)


class _AppMark(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(42, 42)
        self.setToolTip(APP_NAME)

    def paintEvent(self, _e):
        p = QPainter(self)
        draw_symbol(p, "logo", QRectF(7, 7, 28, 28), QColor(theme.ACCENT))


class BottomBar(QWidget):
    """Monitor / mic switches with volumes, mic source quick pick + status, global policies."""

    def __init__(self, controller: OutputController, open_settings, parent=None):
        super().__init__(parent)
        self.setObjectName("bottomBar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._c = controller
        self.setFixedHeight(48)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 14, 2)
        lay.setSpacing(10)

        self.monitor_switch = ToggleSwitch(tr("Hear myself"))
        self.monitor_switch.setToolTip(tr("Hear the sounds yourself too (output device in Settings)"))
        self.monitor_vol = VolumeSlider(min_width=56, max_width=110)
        self.monitor_vol.setToolTip(tr("Your volume"))
        lay.addWidget(self.monitor_switch)
        lay.addWidget(self.monitor_vol, 1)
        lay.addSpacing(6)
        lay.addWidget(vline())
        lay.addSpacing(6)

        self.mic_switch = ToggleSwitch(tr("Play into microphone"))
        self.mic_switch.setToolTip(tr("Let the people listening to you hear the sounds (Discord, OBS, …)"))
        self.mic_vol = VolumeSlider(min_width=56, max_width=110)
        self.mic_vol.setToolTip(tr("Microphone volume"))
        self.source_btn = DropButton("", "mic", max_text_width=150)
        self.source_menu = theme.prepare_menu(QMenu(self.source_btn))
        self.source_btn.setMenu(self.source_menu)
        self.source_menu.aboutToShow.connect(self._fill_source_menu)
        self.status = StatusLabel()
        lay.addWidget(self.mic_switch)
        lay.addWidget(self.mic_vol, 1)
        lay.addWidget(self.source_btn)
        lay.addWidget(self.status, 2)

        # global policies (inline or compact popup)
        self.policies = QWidget()
        pl = QHBoxLayout(self.policies)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(8)
        cap1 = QLabel(tr("Other sounds"))
        cap1.setObjectName("caption")
        cap1.setToolTip(tr("What happens to the sounds already playing when you start another one"))
        self.other_seg = Segmented(other_policy_options())
        cap2 = QLabel(tr("Same sound"))
        cap2.setObjectName("caption")
        cap2.setToolTip(tr("What happens when you play a sound that is already playing"))
        self.same_seg = Segmented(same_policy_options())
        pl.addWidget(cap1)
        pl.addWidget(self.other_seg)
        pl.addSpacing(8)
        pl.addWidget(cap2)
        pl.addWidget(self.same_seg)
        lay.addWidget(self.policies)

        self.policy_btn = DropButton(tr("Playback"), "restart", max_text_width=120)
        self.policy_btn.setToolTip(tr("Default playback behavior"))
        menu = theme.prepare_menu(QMenu(self.policy_btn))
        popup = QWidget()
        popup.setObjectName("transparent")
        gl = QVBoxLayout(popup)
        gl.setContentsMargins(10, 8, 10, 8)
        gl.setSpacing(6)
        c1 = QLabel(tr("Other sounds"))
        c1.setObjectName("caption")
        self.other_seg2 = Segmented(other_policy_options())
        c2 = QLabel(tr("Same sound"))
        c2.setObjectName("caption")
        self.same_seg2 = Segmented(same_policy_options())
        gl.addWidget(c1)
        gl.addWidget(self.other_seg2)
        gl.addSpacing(4)
        gl.addWidget(c2)
        gl.addWidget(self.same_seg2)
        wa = QWidgetAction(menu)
        wa.setDefaultWidget(popup)
        menu.addAction(wa)
        self.policy_btn.setMenu(menu)
        lay.addWidget(self.policy_btn)

        self.settings_btn = IconToolButton("gear", tr("Audio settings"), size=30)
        self.settings_btn.clicked.connect(open_settings)
        lay.addWidget(self.settings_btn)

        c = controller
        self.monitor_switch.toggled.connect(c.set_monitor_enabled)
        self.mic_switch.toggled.connect(c.set_mic_enabled)
        self.monitor_vol.valueChanged.connect(c.set_monitor_volume)
        self.mic_vol.valueChanged.connect(c.set_mic_volume)
        for seg in (self.other_seg, self.other_seg2):
            seg.valueChanged.connect(c.set_other_policy)
        for seg in (self.same_seg, self.same_seg2):
            seg.valueChanged.connect(c.set_same_policy)
        c.changed.connect(self.sync)
        c.devicesChanged.connect(self.sync)
        self.sync()

    def _fill_source_menu(self) -> None:
        m = self.source_menu
        m.clear()
        head = m.addAction(tr("Microphone source"))
        head.setEnabled(False)
        cur = self._c.settings.mic_source
        names = {src.name for src in self._c.sources()}
        choices = self._c.source_choices()
        for value, label, tooltip in choices:
            act = m.addAction(label)
            act.setToolTip(tooltip)
            if value is not None and value not in names:   # the chosen one, unavailable now
                act.setEnabled(False)
                continue
            act.setIcon(symbol_icon("play" if value == cur else "mic",
                                    theme.ACCENT if value == cur else theme.TEXT_FAINT))
            act.triggered.connect(lambda _=False, n=value: self._c.set_mic_source(n))
        if not names:
            act = m.addAction(tr("No sources found"))
            act.setEnabled(False)
        m.addSeparator()
        tip = m.addAction(self._c.source_tip())
        tip.setEnabled(False)

    def sync(self) -> None:
        s = self._c.settings
        for w in (self.monitor_switch, self.mic_switch, self.monitor_vol, self.mic_vol):
            w.blockSignals(True)
        self.monitor_switch.setChecked(s.monitor_enabled)
        self.mic_switch.setChecked(s.mic_enabled)
        self.monitor_vol.setValue(round(s.monitor_volume * 100))
        self.mic_vol.setValue(round(s.mic_volume * 100))
        for w in (self.monitor_switch, self.mic_switch, self.monitor_vol, self.mic_vol):
            w.blockSignals(False)
        self.monitor_vol.setEnabled(s.monitor_enabled)
        self.mic_vol.setEnabled(s.mic_enabled)
        self.monitor_vol.setToolTip(tr("Your volume: {percent}%", percent=round(s.monitor_volume * 100)))
        self.mic_vol.setToolTip(tr("Microphone volume: {percent}%", percent=round(s.mic_volume * 100)))
        self.source_btn.setText(self._c.source_label())
        if self._c.is_cable_mode():
            self.source_btn.setToolTip(tr("Virtual cable: {device}", device=self._c.source_label())
                                       + "\n\n" + self._c.source_tip())
        else:
            self.source_btn.setToolTip(tr("Microphone source: {source}\n\nChoose the source your apps record "
                                          "from, e.g. “Easy Effects Source” to keep your filters.",
                                          source=self._c.source_label()))
        self.source_btn.updateGeometry()
        for seg in (self.other_seg, self.other_seg2):
            seg.set_value(s.other_sounds_policy)
        for seg in (self.same_seg, self.same_seg2):
            seg.set_value(s.same_sound_policy)
        text, level, tip = self._c.mic_status()
        self.status.set_status(text, level, tip)
        self._relayout()

    def _relayout(self) -> None:
        fixed = (self.monitor_switch.sizeHint().width() + 56 + 24 + self.mic_switch.sizeHint().width()
                 + 56 + self.source_btn.sizeHint().width() + 120 + 30 + 32 + 10 * 9)
        compact = self.width() < fixed + self.policies.sizeHint().width()
        self.policies.setVisible(not compact)
        self.policy_btn.setVisible(compact)
        self.policy_btn.setText(tr("Playback") if self.width() >= 900 else "")
        self.policy_btn.updateGeometry()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._relayout()


# --- Main window -------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self, library, engine, router, hotkeys=None, parent=None):
        """``hotkeys``: the HotkeyController (soundboard/hotkeys.py), or None. Without it (or when it
        is unavailable) the hotkey controls show a "not available" state but still store keys."""
        super().__init__(parent)
        theme.apply_theme(QApplication.instance())
        self.library = library
        self.engine = engine
        self.router = router
        self.hotkeys = hotkeys
        self.hotkey_bridge = HotkeyBridge(library, hotkeys, self)
        self._icons = SoundIconCache()
        self._panel_pref = {"wide": True, "narrow": False}
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(720, 520)
        self.setAcceptDrops(True)

        self.model = SoundModel(library, engine, self)
        self.proxy = SoundFilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self.controller = OutputController(library, router, self)

        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        body = QHBoxLayout()
        body.setContentsMargins(0, 10, 10, 0)
        body.setSpacing(0)
        root.addLayout(body, 1)

        # sidebar
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(64)
        sl = QVBoxLayout(sidebar)
        sl.setContentsMargins(11, 2, 11, 10)
        sl.setSpacing(8)
        sl.addWidget(_AppMark(), 0, Qt.AlignHCenter)
        sl.addSpacing(14)
        self.nav_sounds = NavButton("music", tr("Sounds"))
        self.nav_settings = NavButton("gear", tr("Settings"))
        self.nav_sounds.setChecked(True)
        sl.addWidget(self.nav_sounds, 0, Qt.AlignHCenter)
        sl.addWidget(self.nav_settings, 0, Qt.AlignHCenter)
        sl.addStretch(1)
        body.addWidget(sidebar)

        self.pages = QStackedWidget()
        self.pages.setObjectName("pages")
        body.addWidget(self.pages, 1)

        # sounds page
        sounds_page = QWidget()
        sounds_page.setObjectName("transparent")
        spl = QHBoxLayout(sounds_page)
        spl.setContentsMargins(0, 0, 0, 0)
        spl.setSpacing(10)
        self.content = QFrame()
        self.content.setObjectName("contentCard")
        cl = QVBoxLayout(self.content)
        cl.setContentsMargins(18, 16, 6, 0)
        cl.setSpacing(10)
        spl.addWidget(self.content, 1)

        top = QGridLayout()
        top.setContentsMargins(0, 0, 12, 0)
        top.setHorizontalSpacing(8)
        top.setVerticalSpacing(10)
        self._top = top
        self._top_narrow = None
        self.actions_bar = QWidget()
        self.actions_bar.setObjectName("transparent")
        ab = QHBoxLayout(self.actions_bar)
        ab.setContentsMargins(0, 0, 0, 0)
        ab.setSpacing(8)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(symbol_icon("search", theme.TEXT_FAINT), QLineEdit.LeadingPosition)
        self.search.setMinimumWidth(150)
        self.stop_btn = QPushButton(tr("Stop all"))
        self.stop_btn.setIcon(symbol_icon("stop", theme.TEXT))
        self.stop_btn.setIconSize(QSize(16, 16))
        self.stop_btn.setToolTip(tr("Stop all sounds (Esc)"))
        self.stop_btn.setCursor(Qt.PointingHandCursor)
        self.pause_btn = QPushButton()
        self.pause_btn.setIconSize(QSize(16, 16))
        self.pause_btn.setCursor(Qt.PointingHandCursor)
        self.add_btn = QPushButton(tr("Add sounds"))
        self.add_btn.setObjectName("primary")
        self.add_btn.setIcon(symbol_icon("plus", theme.ACCENT_TEXT))
        self.add_btn.setIconSize(QSize(16, 16))
        self.add_btn.setToolTip(tr("Add audio or video files (Ctrl+O)"))
        self.add_btn.setCursor(Qt.PointingHandCursor)
        ab.addWidget(self.pause_btn)
        ab.addWidget(self.stop_btn)
        ab.addWidget(self.add_btn)
        self._actions_stretch_index = ab.count()
        ab.addSpacing(4)
        self.hotkeys_btn = IconToolButton("keyboard", tr("Global shortcuts on"), checkable=True)
        ab.addWidget(self.hotkeys_btn)
        self.grid_btn = IconToolButton("grid", tr("Grid view"), checkable=True)
        self.list_btn = IconToolButton("list", tr("List view"), checkable=True)
        self.grid_btn.setAutoExclusive(True)
        self.list_btn.setAutoExclusive(True)
        self.panel_btn = IconToolButton("panel", tr("Show/hide details"), checkable=True)
        ab.addWidget(self.grid_btn)
        ab.addWidget(self.list_btn)
        ab.addWidget(self.panel_btn)
        cl.addLayout(top)
        self.timeline = PlaybackTimeline(library, engine)
        cl.addWidget(self.timeline)
        self.content.installEventFilter(self)

        self.views = QStackedWidget()
        self.views.setObjectName("views")
        self.grid = SoundView("grid", self.proxy, self.model, self._icons)
        self.list = SoundView("list", self.proxy, self.model, self._icons)
        self.empty = _EmptyState(self.add_sounds)
        self.views.addWidget(self.grid)
        self.views.addWidget(self.list)
        self.views.addWidget(self.empty)
        cl.addWidget(self.views, 1)

        self.detail = DetailPanel(library, engine, self._icons, hotkeys=self.hotkey_bridge)
        self.detail.set_duration_provider(self._duration)
        spl.addWidget(self.detail)
        self.pages.addWidget(sounds_page)

        self.settings_page = SettingsPage(self.controller, hotkeys=self.hotkey_bridge)
        self.pages.addWidget(self.settings_page)

        self.bottom = BottomBar(self.controller, lambda: self.show_page(1))
        root.addWidget(self.bottom)

        self.toast = Toast(self.content)

        # --- signals
        self.nav_sounds.clicked.connect(lambda: self.show_page(0))
        self.nav_settings.clicked.connect(lambda: self.show_page(1))
        self.search.textChanged.connect(self._on_search)
        self.stop_btn.clicked.connect(self.stop_all)
        self.pause_btn.clicked.connect(self.engine.toggle_pause)
        self.add_btn.clicked.connect(self.add_sounds)
        self.grid_btn.clicked.connect(lambda: self.set_view_mode("grid"))
        self.list_btn.clicked.connect(lambda: self.set_view_mode("list"))
        self.panel_btn.clicked.connect(self._on_panel_toggle)
        self.hotkeys_btn.clicked.connect(lambda on: self.hotkey_bridge.set_enabled(on))
        self.hotkey_bridge.changed.connect(self._sync_hotkeys_btn)
        if hotkeys is not None:
            try:
                hotkeys.error.connect(lambda msg: self.show_message(msg, "error"))
            except AttributeError:
                pass
        for v in (self.grid, self.list):
            v.triggerRequested.connect(self.trigger)
            v.hotkeyEditRequested.connect(self.edit_hotkey)
            v.stopRequested.connect(self.engine.stop)
            v.contextMenuRequested.connect(self._context_menu)
            v.moveRequested.connect(self._move_sound)
            v.filesDropped.connect(self.handle_dropped_paths)
            v.selectionModel().currentChanged.connect(lambda cur, _prev, view=v: self._on_current(view, cur))
        self.detail.message.connect(self.show_message)
        self.detail.editAudioRequested.connect(self.open_editor)
        engine.playing_changed.connect(self._on_playing_changed)
        engine.playing_changed.connect(self._sync_pause_btn)
        engine.paused_changed.connect(self._sync_pause_btn)
        engine.pause_state_changed.connect(self._on_pause_state)
        library.sounds_changed.connect(self._sync_pause_btn)      # the last sound's name
        self._sync_pause_btn()
        engine.error.connect(self._on_engine_error)
        router.error.connect(lambda msg: self.show_message(msg, "error"))
        library.sounds_changed.connect(self._update_center)
        self.model.dataChanged.connect(self.timeline.sync)      # a duration became known
        library.settings_changed.connect(self._sync_view_mode)
        self.proxy.modelReset.connect(self._update_center)
        self.proxy.rowsInserted.connect(self._update_center)
        self.proxy.rowsRemoved.connect(self._update_center)

        # --- shortcuts (never while a hotkey field is recording a key)
        def unless_capturing(fn):
            return lambda: None if capture_active() else fn()
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=unless_capturing(self.stop_all),
                  context=Qt.WindowShortcut)
        QShortcut(QKeySequence.Find, self, activated=unless_capturing(self.focus_search))
        QShortcut(QKeySequence("Ctrl+O"), self, activated=unless_capturing(self.add_sounds))
        for v in (self.grid, self.list):
            QShortcut(QKeySequence.Delete, v, activated=unless_capturing(self.delete_selected),
                      context=Qt.WidgetWithChildrenShortcut)

        # --- initial state
        self._selected_id: str | None = None
        self._web_importer = None
        self._restore_geometry()
        self._sync_view_mode()
        self._sync_hotkeys_btn()
        self._update_center()
        self._update_panel_visibility()

    # --- geometry
    def _restore_geometry(self) -> None:
        geo = self.library.settings.window_geometry
        ok = False
        if geo:
            try:
                ok = self.restoreGeometry(QByteArray.fromBase64(geo.encode("ascii")))
            except Exception:
                ok = False
        if not ok:
            self.resize(1180, 760)

    def closeEvent(self, e):
        try:
            self.library.update_settings(
                window_geometry=bytes(self.saveGeometry().toBase64()).decode("ascii"))
        except Exception:
            pass
        # Set by the tray (soundboard/tray.py): returns True to keep running in the tray.
        hook = getattr(self, "close_hook", None)
        if hook is not None and hook():
            e.ignore()
            self.hide()
            return
        super().closeEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_panel_visibility()
        self._relayout_top()
        self.toast.reposition()

    def eventFilter(self, obj, ev):
        if obj is self.content and ev.type() == QEvent.Resize:
            self._relayout_top()
        return super().eventFilter(obj, ev)

    def _relayout_top(self) -> None:
        narrow = self.content.width() < 300 + self.actions_bar.sizeHint().width()
        if narrow == self._top_narrow:
            return
        self._top_narrow = narrow
        top = self._top
        top.removeWidget(self.search)
        top.removeWidget(self.actions_bar)
        ab = self.actions_bar.layout()
        item = ab.itemAt(self._actions_stretch_index)
        if narrow:
            top.addWidget(self.search, 0, 0)
            top.addWidget(self.actions_bar, 1, 0)
            if item is not None and item.spacerItem() is not None:
                item.spacerItem().changeSize(4, 0, QSizePolicy.Expanding, QSizePolicy.Minimum)
        else:
            top.addWidget(self.search, 0, 0)
            top.addWidget(self.actions_bar, 0, 1)
            if item is not None and item.spacerItem() is not None:
                item.spacerItem().changeSize(4, 0, QSizePolicy.Fixed, QSizePolicy.Minimum)
        top.setColumnStretch(0, 1)
        top.setColumnStretch(1, 0)
        ab.invalidate()

    # --- pages / views
    def show_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        self.nav_sounds.setChecked(index == 0)
        self.nav_settings.setChecked(index == 1)

    def _regime(self) -> str:
        return "wide" if self.width() >= PANEL_AUTO_HIDE_WIDTH else "narrow"

    def _update_panel_visibility(self) -> None:
        visible = self._panel_pref[self._regime()]
        self.detail.setVisible(visible)
        self.panel_btn.setChecked(visible)

    def _on_panel_toggle(self) -> None:
        self._panel_pref[self._regime()] = self.panel_btn.isChecked()
        self._update_panel_visibility()

    # --- global hotkeys
    def _sync_hotkeys_btn(self) -> None:
        on = self.hotkey_bridge.enabled()
        self.hotkeys_btn.setChecked(on)
        tip = tr("Global shortcuts on") if on else tr("Global shortcuts off")
        if not self.hotkey_bridge.available():
            tip += "\n" + tr("(not available on this system)")
        self.hotkeys_btn.setToolTip(tip)

    def edit_hotkey(self, sound_id: str, field: str = "hotkey_play") -> None:
        """Select ``sound_id`` and start recording its hotkey in the detail panel (shown if hidden)."""
        if self.library.get(sound_id) is None:
            return
        self._selected_id = sound_id
        self.current_view().select_sound(sound_id)
        self._set_selected(sound_id)
        if not self.detail.isVisible():
            self._panel_pref[self._regime()] = True
            self._update_panel_visibility()
            QTimer.singleShot(0, lambda: self.detail.start_hotkey_capture(field))
        else:
            self.detail.start_hotkey_capture(field)

    def current_view(self) -> SoundView:
        return self.list if self.library.settings.view_mode == "list" else self.grid

    def set_view_mode(self, mode: str) -> None:
        if mode != self.library.settings.view_mode:
            self.library.update_settings(view_mode=mode)
        self._sync_view_mode()

    def _sync_view_mode(self) -> None:
        mode = self.library.settings.view_mode
        self.grid_btn.setChecked(mode != "list")
        self.list_btn.setChecked(mode == "list")
        self._update_center()

    def _update_center(self, *_args) -> None:
        total = self.model.sound_count()
        self.timeline.setVisible(total > 0)
        if total == 0:
            self.search.setPlaceholderText(tr("Search sounds…"))
        elif total == 1:
            self.search.setPlaceholderText(tr("Search sounds…  ({n} sound)", n=total))
        else:
            self.search.setPlaceholderText(tr("Search sounds…  ({n} sounds)", n=total))
        if total == 0:
            self.empty.set_mode("empty")
            self.views.setCurrentWidget(self.empty)
        elif self.proxy.rowCount() == 0:
            self.empty.set_mode("nomatch", self.search.text().strip())
            self.views.setCurrentWidget(self.empty)
        else:
            view = self.current_view()
            prev = self.views.currentWidget()
            if self._selected_id and (prev is not view or not view.currentIndex().isValid()):
                # select before showing: a focused view with no current item would pick row 0;
                # a model reset (sound added/removed) also drops the current item, while the
                # detail panel still shows it (Enter/Space/Del would do nothing)
                view.select_sound(self._selected_id)
            self.views.setCurrentWidget(view)
            view.set_animating(self.model.any_animating())
        if self._selected_id and self.library.get(self._selected_id) is None:
            self._set_selected(None)

    def _on_search(self, text: str) -> None:
        self.proxy.set_query(text)
        self._update_center()

    def focus_search(self) -> None:
        self.show_page(0)
        self.search.setFocus(Qt.ShortcutFocusReason)
        self.search.selectAll()

    def _set_selected(self, sound_id: str | None) -> None:
        self._selected_id = sound_id
        self.detail.set_sound(sound_id)
        self.timeline.set_sound(sound_id)

    def _on_current(self, view: SoundView, current) -> None:
        sid = view.sound_id_at(current)
        if sid:
            self._set_selected(sid)

    # --- playback
    def trigger(self, sound_id: str) -> None:
        self._set_selected(sound_id)
        self.engine.trigger(sound_id)

    def stop_all(self) -> None:
        self.engine.stop_all()

    def _on_pause_state(self) -> None:
        self.model.set_paused_ids(self.engine.paused_ids())
        self._sync_animation()
        self._sync_pause_btn()

    def _sync_pause_btn(self, *_) -> None:
        """What toggle_pause will do: "Resume" while paused, "Pause" while sounds play, else
        "Play" (the last sound played); disabled when there is nothing to do."""
        btn, eng = self.pause_btn, self.engine
        last = eng.last_sound_id()
        sound = self.library.get(last) if last else None
        if eng.is_paused():
            btn.setText(tr("Resume"))
            btn.setIcon(symbol_icon("play", theme.TEXT))
            btn.setToolTip(tr("Resume the paused sounds from where they were"))
            btn.setEnabled(True)
        elif eng.can_pause() or sound is None:
            btn.setText(tr("Pause"))
            btn.setIcon(symbol_icon("pause", theme.TEXT))
            btn.setToolTip(tr("Pause the sounds that are playing, where they are"))
            btn.setEnabled(eng.can_pause())
        else:
            btn.setText(tr("Play"))
            btn.setIcon(symbol_icon("play", theme.TEXT))
            btn.setToolTip(tr("Play the last sound again: «{name}»", name=sound.name))
            btn.setEnabled(True)

    def _on_playing_changed(self, sound_id: str, playing: bool) -> None:
        self.model.set_playing(sound_id, playing)
        self._sync_animation()

    def _sync_animation(self) -> None:
        on = self.model.any_animating()      # paused sounds show a still mark
        self.grid.set_animating(on)
        self.list.set_animating(on)

    def _on_engine_error(self, sound_id: str, message: str) -> None:
        s = self.library.get(sound_id) if sound_id else None
        self.show_message(tr("“{name}”: {message}", name=s.name, message=message) if s else message,
                          "error")

    def _duration(self, sound_id: str):
        try:
            return self.engine.duration_ms(sound_id)
        except Exception:
            return None

    def show_message(self, text: str, level: str = "info") -> None:
        self.toast.show_message(text, level)

    def select_sound(self, sound_id: str) -> None:
        """Show the sounds page, select ``sound_id``, scroll to it and show its details."""
        if self.library.get(sound_id) is None:
            return
        self.show_page(0)
        if self.search.text():
            self.search.clear()
        self._selected_id = sound_id
        self._update_center()
        self.current_view().select_sound(sound_id)
        self._set_selected(sound_id)

    def set_web_importer(self, importer) -> None:
        """Object with ``import_url(url)``: http(s) links dropped on the window are passed to it."""
        self._web_importer = importer

    # --- add / drop
    def add_sounds(self) -> None:
        files = choose_audio_files(self)
        if files:
            self.handle_dropped_paths(files, None)

    def handle_dropped_paths(self, paths: list, target_id) -> None:
        audio = [p for p in paths if Path(p).suffix.lower() in SUPPORTED_MEDIA_EXTS]
        images = [p for p in paths if Path(p).suffix.lower() in SUPPORTED_IMAGE_EXTS]
        other = [p for p in paths if p not in audio and p not in images]
        msgs = []
        level = "info"
        if images and not audio:
            if target_id:
                try:
                    self.library.set_icon(target_id, images[0])
                    s = self.library.get(target_id)
                    msgs.append(tr("Icon updated for “{name}”", name=s.name if s else ""))
                except (KeyError, ValueError, OSError) as exc:
                    msgs.append(tr("Invalid image: {error}", error=exc))
                    level = "error"
            else:
                msgs.append(tr("Drop the image onto a sound to use it as its icon"))
                level = "warn"
        elif images:
            other += images
        added, failed = [], []
        for p in audio:
            try:
                s = self.library.add_sound(p)
                added.append(s)
            except (ValueError, OSError) as exc:
                failed.append(f"{Path(p).name} ({exc})")
        if added:
            n = len(added)
            msgs.append(tr("Added {n} sound", n=n) if n == 1 else tr("Added {n} sounds", n=n))
            self.select_sound(added[-1].id)
        if other:
            names = ", ".join(Path(p).name for p in other[:3]) + ("…" if len(other) > 3 else "")
            n = len(other)
            msgs.append(tr("Ignored {n} unsupported file: {names}", n=n, names=names) if n == 1
                        else tr("Ignored {n} unsupported files: {names}", n=n, names=names))
            level = "warn" if level == "info" else level
        if failed:
            msgs.append(tr("Not added: {files}",
                           files="; ".join(failed[:2]) + ("…" if len(failed) > 2 else "")))
            level = "error"
        if msgs:
            self.show_message("\n".join(msgs), level)

    def _web_urls(self, md) -> list[str]:
        """Links dragged from a browser (http(s), soundpad://, wavelink://): non-local
        text/uri-list entries, or text/plain holding a single link. The links are returned as
        given (a wavelink:// one carries the sound's name), one per download URL."""
        if self._web_importer is None:
            return []
        from ..web_import import parse_web_link
        links: dict[str, tuple[str, bool]] = {}   # download URL -> (link, has a title)

        def add(link: str) -> None:
            parsed = parse_web_link(link)
            if parsed and (parsed[0] not in links or (parsed[1] and not links[parsed[0]][1])):
                links[parsed[0]] = (link, bool(parsed[1]))   # a link with a title wins

        if md.hasUrls():
            for u in md.urls():
                if not u.isLocalFile():
                    add(bytes(u.toEncoded()).decode("ascii", errors="replace"))
        if not links and md.hasText():
            text = md.text().strip()
            if text and len(text.split()) == 1:
                add(text)
        return [link for link, _ in links.values()]

    @staticmethod
    def _accept_copy(e) -> None:
        if e.possibleActions() & Qt.CopyAction:
            e.setDropAction(Qt.CopyAction)
            e.accept()
        else:
            e.acceptProposedAction()

    def _accepts_drag(self, md) -> bool:
        return (md.hasUrls() and any(u.isLocalFile() for u in md.urls())) or bool(self._web_urls(md))

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if self._accepts_drag(md):
            self._accept_copy(e)
            if self.views.currentWidget() is self.empty:
                self.empty.set_drag_active(True)
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if self._accepts_drag(e.mimeData()):
            self._accept_copy(e)
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        self.empty.set_drag_active(False)

    def dropEvent(self, e):
        self.empty.set_drag_active(False)
        md = e.mimeData()
        paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()] if md.hasUrls() else []
        if paths:
            self._accept_copy(e)
            self.show_page(0)
            self.handle_dropped_paths(paths, None)
            return
        urls = self._web_urls(md)
        if urls:
            self._accept_copy(e)
            self.show_page(0)
            for url in urls[:10]:
                self._web_importer.import_url(url)
            return
        e.ignore()

    # --- sound actions
    def _move_sound(self, sound_id: str, new_index: int) -> None:
        self.library.move_sound(sound_id, new_index)
        self.current_view().select_sound(sound_id)

    def _context_menu(self, sound_id: str, global_pos: QPoint) -> None:
        menu = theme.prepare_menu(QMenu(self))
        if not sound_id:
            act = menu.addAction(symbol_icon("plus", theme.TEXT_DIM), tr("Add sounds…"))
            act.triggered.connect(self.add_sounds)
            menu.exec(global_pos)
            menu.deleteLater()
            return
        s = self.library.get(sound_id)
        if s is None:
            menu.deleteLater()
            return
        self._set_selected(sound_id)
        playing = self.engine.is_playing(sound_id)
        a = menu.addAction(symbol_icon("stop" if playing else "play", theme.TEXT_DIM),
                           tr("Stop") if playing else tr("Play"))
        a.triggered.connect(lambda: self.engine.stop(sound_id) if playing else self.engine.trigger(sound_id))
        menu.addSeparator()
        a = menu.addAction(symbol_icon("edit", theme.TEXT_DIM), tr("Edit…"))
        a.triggered.connect(lambda: self.edit_sound(sound_id))
        a = menu.addAction(symbol_icon("scissors", theme.TEXT_DIM), tr("Edit audio…"))
        a.triggered.connect(lambda: self.open_editor(sound_id))
        a = menu.addAction(symbol_icon("image", theme.TEXT_DIM), tr("Change icon…"))
        a.triggered.connect(lambda: self.change_icon(sound_id))
        a = menu.addAction(symbol_icon("close", theme.TEXT_DIM), tr("Remove icon"))
        a.setEnabled(bool(s.icon))
        a.triggered.connect(lambda: self._set_icon(sound_id, None))
        menu.addSeparator()
        a = menu.addAction(symbol_icon("trash", theme.DANGER), tr("Delete sound"))
        a.triggered.connect(lambda: self.delete_sound(sound_id))
        menu.exec(global_pos)
        menu.deleteLater()

    def edit_sound(self, sound_id: str) -> None:
        if self.library.get(sound_id) is None:
            return
        dlg = EditSoundDialog(self.library, self.engine, sound_id, self)
        dlg.exec()
        dlg.deleteLater()   # parented to the window: would otherwise live as long as it

    def open_editor(self, sound_id: str) -> None:
        """Audio editor (trim, fades, gain, normalize) for one sound; modal."""
        if self.library.get(sound_id) is None:
            return
        from .editor import AudioEditorDialog
        dlg = AudioEditorDialog(self.library, self.engine, sound_id, self)
        dlg.exec()
        dlg.deleteLater()   # parented to the window: would keep its waveform peaks alive

    def change_icon(self, sound_id: str) -> None:
        path = choose_image(self)
        if path:
            self._set_icon(sound_id, path)

    def _set_icon(self, sound_id: str, path: str | None) -> None:
        try:
            self.library.set_icon(sound_id, path)
        except (KeyError, ValueError, OSError) as exc:
            self.show_message(tr("Invalid image: {error}", error=exc), "error")

    def delete_sound(self, sound_id: str) -> None:
        s = self.library.get(sound_id)
        if s is None:
            return
        if confirm_delete(self, s.name):
            try:
                self.engine.stop(sound_id)
            except Exception:
                pass
            self.library.remove_sound(sound_id)

    def delete_selected(self) -> None:
        sid = self.current_view().current_sound_id()
        if sid:
            self.delete_sound(sid)
