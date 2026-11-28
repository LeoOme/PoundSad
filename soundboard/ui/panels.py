"""Right-hand detail panel, Settings page and the controller shared by the output widgets."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..config import SUPPORTED_IMAGE_EXTS, default_download_dir, effective_download_dir
from . import theme
from .dialogs import choose_image, confirm_delete
from .hotkey_edit import UNAVAILABLE_TEXT, HotkeyBridge, HotkeyRow
from .icons import SoundIconCache, draw_symbol, symbol_icon, symbol_pixmap
from .sound_views import format_duration
from .widgets import RoundToggle, Segmented, StatusLabel, ToggleSwitch, VolumeSlider, hline

try:
    from ..pipewire_router import INJECT_SINK_NAME
except Exception:  # pragma: no cover - router module not importable
    INJECT_SINK_NAME = "soundboard_inject"

OTHER_POLICY_OPTIONS = [
    ("overlap", "Sovrapponi", "Il nuovo suono parte insieme a quelli già in riproduzione"),
    ("stop", "Ferma", "Avviare un suono ferma tutti gli altri"),
]
SAME_POLICY_OPTIONS = [
    ("overlap", "Sovrapponi", "Ogni nuova riproduzione si sovrappone a quella in corso"),
    ("restart", "Riavvia", "Riprodurlo di nuovo lo fa ripartire dall'inizio"),
    ("stop", "Ferma", "Riprodurlo di nuovo mentre suona lo ferma (avvia/ferma)"),
]
PLAY_MODE_LABELS = {"overlap": "Sovrapponi", "restart": "Riavvia", "stop": "Avvia/ferma"}

MIC_HINT = ("Scegli la sorgente da cui registrano le tue app (Discord, OBS, …), ad es. "
            "«Easy Effects Source» per mantenere i filtri. I suoni vengono aggiunti all'audio "
            "che quelle app ricevono, senza un microfono virtuale da selezionare.")


# --- Output controller ----------------------------------------------------------

class OutputController(QObject):
    """Single place that turns UI actions into library settings + router calls."""

    changed = Signal()          # anything shown by output widgets may have changed
    devicesChanged = Signal()   # output devices or mic sources changed

    def __init__(self, library, router, parent=None):
        super().__init__(parent)
        self.library = library
        self.router = router
        self._media = QMediaDevices(self)
        self._media.audioOutputsChanged.connect(self.devicesChanged)
        library.settings_changed.connect(self.changed)
        for sig in ("sources_changed",):
            getattr(router, sig).connect(self.devicesChanged)
            getattr(router, sig).connect(self.changed)
        router.clients_changed.connect(self.changed)
        router.sink_ready_changed.connect(lambda _ok: self.changed.emit())

    @property
    def settings(self):
        return self.library.settings

    # --- devices
    def output_devices(self) -> list[tuple[str | None, str]]:
        out: list[tuple[str | None, str]] = [(None, "Predefinito di sistema")]
        for dev in QMediaDevices.audioOutputs():
            dev_id = bytes(dev.id().data()).decode(errors="replace")
            if INJECT_SINK_NAME in dev_id or INJECT_SINK_NAME in dev.description():
                continue
            if dev.description().strip() == "Soundboard (interno)":
                continue
            out.append((dev_id, dev.description()))
        return out

    def monitor_device_label(self) -> str:
        cur = self.settings.monitor_device
        for dev_id, desc in self.output_devices():
            if dev_id == cur:
                return desc
        return f"{cur} (non disponibile)" if cur else "Predefinito di sistema"

    def sources(self):
        try:
            return list(self.router.list_sources())
        except Exception:
            return []

    def source_label(self, name: str | None = None) -> str:
        name = self.settings.mic_source if name is None else name
        if not name:
            return "Nessuna sorgente"
        for src in self.sources():
            if src.name == name:
                return src.description or src.name
        return f"{name} (non disponibile)"

    # --- actions
    def _sync_router(self) -> None:
        s = self.settings
        target = s.mic_source if (s.mic_enabled and s.mic_source) else None
        try:
            if self.router.target_source() != target:
                self.router.set_target_source(target)
        except Exception:
            pass

    def set_monitor_enabled(self, on: bool) -> None:
        self.library.update_settings(monitor_enabled=bool(on))

    def set_monitor_device(self, dev_id: str | None) -> None:
        self.library.update_settings(monitor_device=dev_id)

    def set_monitor_volume(self, value: int) -> None:
        self.library.update_settings(monitor_volume=value / 100.0)

    def set_mic_enabled(self, on: bool) -> None:
        fields = {"mic_enabled": bool(on)}
        if on and not self.settings.mic_source:
            srcs = self.sources()
            pick = next((s for s in srcs if "easyeffects" in s.name.lower()), None) or (srcs[0] if srcs else None)
            if pick is not None:
                fields["mic_source"] = pick.name
        self.library.update_settings(**fields)
        self._sync_router()

    def set_mic_source(self, name: str | None) -> None:
        self.library.update_settings(mic_source=name)
        self._sync_router()

    def set_mic_volume(self, value: int) -> None:
        self.library.update_settings(mic_volume=value / 100.0)

    def set_other_policy(self, value: str) -> None:
        self.library.update_settings(other_sounds_policy=value)

    def set_same_policy(self, value: str) -> None:
        self.library.update_settings(same_sound_policy=value)

    # --- downloads
    def download_dir(self) -> Path:
        return effective_download_dir(self.settings)

    def download_dir_is_default(self) -> bool:
        return not (self.settings.download_dir or "").strip()

    def set_download_dir(self, path: str | None) -> None:
        """None (or the default folder itself) -> follow the default."""
        if path and Path(path) == default_download_dir():
            path = None
        self.library.update_settings(download_dir=path or None)

    # --- status
    def mic_status(self) -> tuple[str, str, str]:
        """(text, level, tooltip) for the injection status."""
        s = self.settings
        if not s.mic_enabled:
            return ("Disattivato", "off",
                    "Attiva «Suona nel microfono» per far sentire i suoni a chi ti ascolta.")
        try:
            ready = self.router.is_sink_ready()
        except Exception:
            ready = False
        if not ready:
            return ("Sink interno non pronto", "warn",
                    "Il collegamento con PipeWire non è ancora pronto: i suoni non arrivano al microfono.")
        if not s.mic_source:
            return ("Scegli una sorgente", "warn", "Scegli la sorgente microfono da cui registrano le tue app.")
        src = self.source_label()
        try:
            clients = list(self.router.injected_clients())
        except Exception:
            clients = []
        if clients:
            text = "Attivo su: " + ", ".join(clients)
            return (text, "ok", f"{text}\nSorgente: {src}")
        return ("Nessuna app sta registrando", "idle",
                f"Nessuna app sta registrando da {src}.\nAppena un'app (es. Discord) usa questa sorgente, "
                "riceverà anche i suoni.")


# --- Detail panel --------------------------------------------------------------

class _IconButton(QAbstractButton):
    """Large sound icon; click to choose an image, drop an image file to set it."""

    imageDropped = Signal(str)

    def __init__(self, icons: SoundIconCache, size: int = 172, parent=None):
        super().__init__(parent)
        self._icons = icons
        self._sound = None
        self._side = size
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setAcceptDrops(True)
        self.setToolTip("Clic per scegliere un'immagine (puoi anche trascinarla qui)")
        self._drag = False

    def set_sound(self, sound) -> None:
        self._sound = sound
        self.update()

    def set_side(self, side: int) -> None:
        if side != self._side:
            self._side = side
            self.setFixedSize(side, side)
            self.update()

    def side(self) -> int:
        return self._side

    def sizeHint(self):
        return QSize(self._side, self._side)

    def paintEvent(self, _e):
        if self._sound is None:
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        s = self._sound
        r = QRectF(self.rect())
        p.drawPixmap(0, 0, self._icons.pixmap(s.id, s.name, s.icon, self._side, 16, self.devicePixelRatioF()))
        if self.underMouse() or self._drag:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 120))
            p.drawRoundedRect(r, 16, 16)
            draw_symbol(p, "image", QRectF(r.center().x() - 14, r.center().y() - 24, 28, 28), QColor("#FFFFFF"))
            f = QFont(self.font())
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            p.setPen(QColor("#FFFFFF"))
            p.drawText(QRectF(0, r.center().y() + 8, r.width(), 22), Qt.AlignCenter,
                       "Rilascia qui" if self._drag else "Cambia immagine")
        if self._drag:
            from PySide6.QtGui import QPen
            p.setPen(QPen(QColor(theme.ACCENT), 2, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 15, 15)

    def _image_path(self, md) -> str | None:
        for u in md.urls():
            if u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in SUPPORTED_IMAGE_EXTS:
                return u.toLocalFile()
        return None

    def dragEnterEvent(self, e):
        if self._sound is not None and self._image_path(e.mimeData()):
            self._drag = True
            self.update()
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        self._drag = False
        self.update()

    def dropEvent(self, e):
        self._drag = False
        self.update()
        path = self._image_path(e.mimeData())
        if path:
            e.acceptProposedAction()
            self.imageDropped.emit(path)


class _Notice(QFrame):
    """Inline warning line: icon + wrapped text + optional link button."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("hotkeyNotice")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QFrame#hotkeyNotice {{ background: {theme.qcolor(theme.WARNING, 0.09).name(QColor.HexArgb)};"
            f" border-radius: 8px; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 8, 7)
        lay.setSpacing(8)
        self.icon = QLabel()
        self.icon.setFixedSize(16, 16)
        self.icon.setPixmap(symbol_pixmap("warning", 16, theme.WARNING, self.devicePixelRatioF()))
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setStyleSheet(f"color: {theme.WARNING}; font-size: 12px;")
        self.link = QPushButton()
        self.link.setObjectName("link")
        self.link.setCursor(Qt.PointingHandCursor)
        self.link.setStyleSheet(f"color: {theme.ACCENT}; font-weight: 600;")
        lay.addWidget(self.icon, 0, Qt.AlignTop)
        lay.addWidget(self.text, 1)
        lay.addWidget(self.link, 0, Qt.AlignVCenter)

    def set_notice(self, text: str | None, link: str | None = None, tooltip: str = "") -> None:
        self.setVisible(bool(text))
        self.text.setText(text or "")
        self.setToolTip(tooltip)
        self.link.setVisible(bool(link))
        self.link.setText(link or "")


def _section_header(symbol: str, text: str) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    ic = QLabel()
    ic.setPixmap(symbol_pixmap(symbol, 18, theme.TEXT_DIM, w.devicePixelRatioF()))
    ic.setFixedSize(18, 18)
    lb = QLabel(text)
    lb.setObjectName("sectionTitle")
    lay.addWidget(ic)
    lay.addWidget(lb)
    lay.addStretch(1)
    return w


class DetailPanel(QFrame):
    """Shows and edits the selected sound."""

    message = Signal(str, str)   # text, level ("info" | "error")
    editAudioRequested = Signal(str)   # sound_id: open the audio editor
    WIDTH = 304

    def __init__(self, library, engine, icons: SoundIconCache, parent=None,
                 hotkeys: HotkeyBridge | None = None):
        super().__init__(parent)
        self.setObjectName("detailPanel")
        self.setFixedWidth(self.WIDTH)
        self._library = library
        self._engine = engine
        self._hk = hotkeys if hotkeys is not None else HotkeyBridge(library, None, self)
        self._id: str | None = None
        self._duration_fn = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._stack = QStackedWidget()
        self._stack.setObjectName("transparent")
        outer.addWidget(self._stack)

        # empty page
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.setContentsMargins(28, 0, 28, 0)
        el.addStretch(1)
        ic = QLabel()
        ic.setPixmap(symbol_pixmap("music", 40, theme.TEXT_FAINT, self.devicePixelRatioF()))
        ic.setAlignment(Qt.AlignCenter)
        el.addWidget(ic)
        t = QLabel("Nessun suono selezionato")
        t.setObjectName("sectionTitle")
        t.setAlignment(Qt.AlignCenter)
        el.addWidget(t)
        h = QLabel("Seleziona un suono per modificarne icona, volume e modalità di riproduzione.")
        h.setObjectName("hint")
        h.setWordWrap(True)
        h.setAlignment(Qt.AlignCenter)
        el.addWidget(h)
        el.addStretch(1)
        self._stack.addWidget(empty)

        # content page (scrollable)
        content = QWidget()
        content.setObjectName("transparent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("transparent")
        scroll.setWidget(body)
        scroll.viewport().setAutoFillBackground(False)
        self._scroll = scroll
        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 20, 20, 4)
        lay.setSpacing(0)
        content_layout.addWidget(scroll, 1)
        self._stack.addWidget(content)

        self._icon = _IconButton(icons, 160)
        lay.addWidget(self._icon, 0, Qt.AlignHCenter)
        links = QHBoxLayout()
        links.setSpacing(0)
        links.addStretch(1)
        self._change_icon = QPushButton("Cambia icona")
        self._change_icon.setObjectName("link")
        self._change_icon.setCursor(Qt.PointingHandCursor)
        self._remove_icon = QPushButton("Rimuovi icona")
        self._remove_icon.setObjectName("link")
        self._remove_icon.setCursor(Qt.PointingHandCursor)
        links.addWidget(self._change_icon)
        links.addWidget(self._remove_icon)
        links.addStretch(1)
        lay.addSpacing(6)
        lay.addLayout(links)
        lay.addSpacing(8)

        self._name = QLineEdit()
        self._name.setObjectName("nameEdit")
        self._name.setAlignment(Qt.AlignCenter)
        self._name.setToolTip("Clic per rinominare")
        lay.addWidget(self._name)
        self._info = QLabel()
        self._info.setObjectName("hint")
        self._info.setAlignment(Qt.AlignCenter)
        lay.addSpacing(2)
        lay.addWidget(self._info)
        # "Modificato" badge: shown when the sound has non-destructive audio edits
        self._edited_badge = QLabel("Modificato")
        self._edited_badge.setStyleSheet(
            f"color: {theme.ACCENT}; background: {theme.qcolor(theme.ACCENT, 0.14).name(QColor.HexArgb)};"
            " border-radius: 7px; padding: 1px 8px; font-size: 11px; font-weight: 600;")
        badge_row = QHBoxLayout()
        badge_row.setContentsMargins(0, 6, 0, 0)
        badge_row.addStretch(1)
        badge_row.addWidget(self._edited_badge)
        badge_row.addStretch(1)
        lay.addLayout(badge_row)
        lay.addSpacing(14)

        self._play = QPushButton("Riproduci")
        self._play.setObjectName("primary")
        self._play.setIconSize(QSize(16, 16))
        self._play.setCursor(Qt.PointingHandCursor)
        self._play.setMinimumHeight(38)
        self._edit_audio = QPushButton("Modifica audio…")
        self._edit_audio.setIcon(symbol_icon("scissors", theme.TEXT_DIM))
        self._edit_audio.setIconSize(QSize(16, 16))
        self._edit_audio.setCursor(Qt.PointingHandCursor)
        self._edit_audio.setMinimumHeight(38)
        self._edit_audio.setToolTip("Taglio, dissolvenze, amplificazione e normalizzazione "
                                    "(il file originale non cambia)")
        self._edit_audio.clicked.connect(lambda: self._id and self.editAudioRequested.emit(self._id))
        play_row = QHBoxLayout()
        play_row.setSpacing(8)
        play_row.addWidget(self._play, 1)
        play_row.addWidget(self._edit_audio)
        lay.addLayout(play_row)
        lay.addSpacing(12)
        lay.addWidget(hline())
        lay.addSpacing(11)

        # volume
        vol_row = QHBoxLayout()
        vol_row.setSpacing(10)
        spk = QLabel()
        spk.setPixmap(symbol_pixmap("speaker", 18, theme.TEXT_DIM, self.devicePixelRatioF()))
        spk.setFixedSize(18, 18)
        vlabel = QLabel("Volume")
        vlabel.setObjectName("sectionTitle")
        self._vol = VolumeSlider(min_width=60)
        self._vol_spin = QSpinBox()
        self._vol_spin.setRange(0, 100)
        self._vol_spin.setFixedWidth(54)
        self._vol_spin.setAlignment(Qt.AlignCenter)
        self._vol_spin.setButtonSymbols(QSpinBox.NoButtons)
        vol_row.addWidget(spk)
        vol_row.addWidget(vlabel)
        vol_row.addWidget(self._vol, 1)
        vol_row.addWidget(self._vol_spin)
        lay.addLayout(vol_row)
        lay.addSpacing(11)
        lay.addWidget(hline())
        lay.addSpacing(11)

        # play mode
        lay.addWidget(_section_header("restart", "Modalità di riproduzione"))
        lay.addSpacing(12)
        modes = QHBoxLayout()
        modes.setSpacing(0)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_buttons: dict[str | None, RoundToggle] = {}
        mode_defs = [
            (None, "auto", "Predefinita: usa l'impostazione globale «Stesso suono»"),
            ("overlap", "overlap", "Sovrapponi: ogni nuova riproduzione si sovrappone a quella in corso"),
            ("restart", "restart", "Riavvia: riprodurlo di nuovo lo fa ripartire dall'inizio"),
            ("stop", "playstop", "Avvia/ferma: riprodurlo di nuovo mentre suona lo ferma"),
        ]
        for i, (value, sym, tip) in enumerate(mode_defs):
            b = RoundToggle(sym, tip, 44)
            self._mode_group.addButton(b, i)
            self._mode_buttons[value] = b
            if i:
                modes.addStretch(1)
            modes.addWidget(b)
            b.clicked.connect(lambda _=False, v=value: self._set_field(play_mode=v))
        lay.addLayout(modes)
        lay.addSpacing(8)
        self._mode_caption = QLabel()
        self._mode_caption.setObjectName("hint")
        lay.addWidget(self._mode_caption)
        lay.addSpacing(11)
        lay.addWidget(hline())
        lay.addSpacing(11)

        # options
        lay.addWidget(_section_header("sliders", "Opzioni"))
        lay.addSpacing(12)
        self._stop_others = QCheckBox("Ferma gli altri suoni")
        self._stop_others.setTristate(True)
        self._stop_others.setCursor(Qt.PointingHandCursor)
        self._stop_others.setToolTip(
            "Spuntato: avviare questo suono ferma gli altri.\nVuoto: si sovrappone agli altri.\n"
            "Trattino: segue l'impostazione globale «Altri suoni».")
        lay.addWidget(self._stop_others)
        self._stop_hint = QLabel()
        self._stop_hint.setObjectName("hint")
        self._stop_hint.setContentsMargins(30, 0, 0, 0)
        lay.addWidget(self._stop_hint)
        lay.addSpacing(10)
        self._loop = QCheckBox("Loop")
        self._loop.setCursor(Qt.PointingHandCursor)
        self._loop.setToolTip("Ripete il suono finché non lo fermi")
        lay.addWidget(self._loop)
        lay.addSpacing(11)
        lay.addWidget(hline())
        lay.addSpacing(11)

        # global hotkeys
        lay.addWidget(_section_header("keyboard", "Scorciatoie"))
        lay.addSpacing(10)
        self._hk_rows: dict[str, HotkeyRow] = {}
        for field, caption, tip in (
                ("hotkey_play", "Riproduci", "Tasto globale che riproduce questo suono"),
                ("hotkey_stop", "Ferma", "Tasto globale che ferma questo suono")):
            row = HotkeyRow(caption, self._hk, caption_width=62, full_width_message=True)
            row.caption.setToolTip(tip)
            row.edit.set_checker(lambda key, f=field: self._hk.check(key, (self._id, f)))
            row.edit.hotkeyChanged.connect(lambda value, f=field: self._save_hotkey(f, value))
            row.edit.feedback.connect(lambda *_a, r=row: self._reveal(r))
            row.edit.captureChanged.connect(lambda *_a, r=row: self._reveal(r))
            self._hk_rows[field] = row
            if field == "hotkey_stop":
                lay.addSpacing(6)
            lay.addWidget(row)
        self._hk_notice = _Notice()
        self._hk_notice.link.clicked.connect(lambda: self._hk.set_enabled(True))
        lay.addSpacing(10)
        lay.addWidget(self._hk_notice)
        lay.addStretch(1)

        self._delete = QPushButton("Elimina suono")
        self._delete.setObjectName("dangerOutline")
        self._delete.setIcon(symbol_icon("trash", theme.DANGER))
        self._delete.setIconSize(QSize(16, 16))
        self._delete.setCursor(Qt.PointingHandCursor)
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 10, 20, 18)
        foot.addWidget(self._delete)
        content_layout.addLayout(foot)

        # wiring
        self._icon.clicked.connect(self._choose_icon)
        self._icon.imageDropped.connect(self._apply_icon)
        self._change_icon.clicked.connect(self._choose_icon)
        self._remove_icon.clicked.connect(lambda: self._apply_icon(None))
        self._name.editingFinished.connect(self._commit_name)
        self._play.clicked.connect(self._toggle_play)
        self._vol.valueChanged.connect(self._vol_spin.setValue)
        self._vol_spin.valueChanged.connect(self._vol.setValue)
        self._vol.valueChanged.connect(lambda v: self._set_field(volume=v / 100.0))
        self._stop_others.stateChanged.connect(self._on_stop_others)
        self._loop.toggled.connect(lambda on: self._set_field(loop=bool(on)))
        self._delete.clicked.connect(self._delete_sound)
        library.sounds_changed.connect(self.refresh)
        library.settings_changed.connect(self.refresh)
        engine.playing_changed.connect(self._on_playing_changed)
        self._hk.changed.connect(self._refresh_hotkey_notice)
        self.refresh()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_icon()

    def showEvent(self, e):
        super().showEvent(e)
        self._fit_icon()

    def _fit_icon(self) -> None:
        """Shrink the big icon on short windows so the whole panel fits without scrolling."""
        body = self._scroll.widget()
        if body is None or self._stack.currentIndex() != 1:
            return
        lay = body.layout()
        lay.invalidate()  # drop cached heights: the notice / icon size may have just changed
        width = self._scroll.viewport().width() if self._scroll.isVisible() else self.WIDTH
        sb = self._scroll.verticalScrollBar()
        if not sb.isVisible():  # measure as if it were shown, or it would just appear and re-wrap
            width -= sb.sizeHint().width()
        # height for the real width: wrapped labels (hotkey notice) need more than sizeHint says
        needed = lay.totalHeightForWidth(width) if lay.hasHeightForWidth() else body.sizeHint().height()
        rest = needed - self._icon.side()
        avail = self._scroll.viewport().height() if self._scroll.isVisible() else self.height() - 70
        side = max(72, min(160, avail - rest))
        self._icon.set_side(side)

    # --- public
    def sound_id(self) -> str | None:
        return self._id

    def set_duration_provider(self, fn) -> None:
        self._duration_fn = fn

    def set_sound(self, sound_id: str | None) -> None:
        if sound_id == self._id:
            return
        if self._name.hasFocus():
            self._commit_name()
        for row in self._hk_rows.values():
            row.edit.cancel_capture()
        self._id = sound_id
        self.refresh(force_name=True)

    def hotkey_edit(self, field: str = "hotkey_play"):
        return self._hk_rows[field].edit

    def start_hotkey_capture(self, field: str = "hotkey_play") -> None:
        """Scroll to the hotkey field of the shown sound and start recording a key."""
        if not self._id or field not in self._hk_rows:
            return
        row = self._hk_rows[field]
        self._scroll.ensureWidgetVisible(row, 0, 60)
        row.edit.start_capture()

    def refresh(self, force_name: bool = False) -> None:
        s = self._library.get(self._id) if self._id else None
        if s is None:
            self._id = None
            for row in self._hk_rows.values():
                row.edit.cancel_capture()
            self._stack.setCurrentIndex(0)
            return
        if self._stack.currentIndex() != 1:
            self._stack.setCurrentIndex(1)
            self._fit_icon()
        widgets = (self._vol, self._vol_spin, self._stop_others, self._loop, self._name)
        for w in widgets:
            w.blockSignals(True)
        try:
            self._icon.set_sound(s)
            self._remove_icon.setVisible(bool(s.icon))
            if force_name or not self._name.hasFocus():
                self._name.setText(s.name)
                self._name.setCursorPosition(0)
            self._update_info(s)
            edited = s.has_edits()
            self._edited_badge.setVisible(edited)
            if edited:
                tip = []
                if s.trim_start_ms or s.trim_end_ms is not None:
                    end = "fine" if s.trim_end_ms is None else f"{s.trim_end_ms / 1000:.2f} s"
                    tip.append(f"Taglio: {s.trim_start_ms / 1000:.2f} s – {end}")
                if s.fade_in_ms or s.fade_out_ms:
                    tip.append(f"Dissolvenza: {s.fade_in_ms} ms / {s.fade_out_ms} ms")
                if s.gain_db:
                    tip.append(f"Amplificazione: {s.gain_db:+.1f} dB")
                if s.normalize:
                    tip.append("Normalizzato")
                self._edited_badge.setToolTip("\n".join(tip) + "\nIl file originale non viene modificato.")
            v = round(s.volume * 100)
            self._vol.setValue(v)
            self._vol_spin.setValue(v)
            mode = getattr(s, "play_mode", None)
            btn = self._mode_buttons.get(mode) or self._mode_buttons[None]
            btn.setChecked(True)
            glob = PLAY_MODE_LABELS.get(self._library.settings.same_sound_policy, "")
            if mode is None:
                self._mode_caption.setText(f"Predefinita · ora: {glob}")
            else:
                self._mode_caption.setText(f"{PLAY_MODE_LABELS.get(mode, mode)} · globale: {glob}")
            so = getattr(s, "stop_others", None)
            self._stop_others.setCheckState(
                Qt.PartiallyChecked if so is None else (Qt.Checked if so else Qt.Unchecked))
            glob_stop = self._library.settings.other_sounds_policy == "stop"
            glob_txt = "ferma gli altri" if glob_stop else "sovrapponi"
            self._stop_hint.setText(f"Segue il globale: {glob_txt}" if so is None
                                    else f"Personalizzato · globale: {glob_txt}")
            self._loop.setChecked(bool(getattr(s, "loop", False)))
            for field, row in self._hk_rows.items():
                row.set_hotkey(getattr(s, field, None), reset_message=force_name)
        finally:
            for w in widgets:
                w.blockSignals(False)
        self._update_play_button()
        self._refresh_hotkey_notice()

    def _refresh_hotkey_notice(self) -> None:
        if not self._id:
            return
        hk = self._hk
        if not hk.available():
            self._hk_notice.set_notice(
                UNAVAILABLE_TEXT, None,
                "Il servizio delle scorciatoie globali di KDE non è raggiungibile. I tasti assegnati "
                "vengono salvati e si attiveranno quando sarà disponibile.")
        elif not hk.enabled():
            self._hk_notice.set_notice("Scorciatoie disattivate", "Attiva",
                                       "Le scorciatoie globali sono disattivate per tutti i suoni.")
        else:
            failed = hk.failed_bindings()
            lines = []
            for action, label in ((f"play/{self._id}", "Riproduci"), (f"stop/{self._id}", "Ferma")):
                reason = failed.get(action)
                if reason:
                    lines.append(f"{label}: {reason}")
            self._hk_notice.set_notice("\n".join(lines) or None)
        self._fit_icon()

    def _reveal(self, widget) -> None:
        """Keep a hotkey row (and its message line) visible in the scroll area."""
        QTimer.singleShot(0, lambda: self._scroll.ensureWidgetVisible(widget, 0, 12)
                          if widget.isVisible() else None)

    def _save_hotkey(self, field: str, value) -> None:
        if not self._id:
            return
        row = self._hk_rows[field]
        try:
            self._library.update_sound(self._id, **{field: value})
        except (KeyError, ValueError) as exc:
            s = self._library.get(self._id)
            row.set_hotkey(getattr(s, field, None) if s else None)
            row.show_message(str(exc), "error")

    # --- internals
    def _update_info(self, s) -> None:
        parts = []
        dur = None
        if self._duration_fn is not None:
            dur = self._duration_fn(s.id)
        if dur:
            parts.append(format_duration(dur))
        fname = Path(s.path).name
        parts.append(fname)
        text = "  ·  ".join(parts)
        fm = self._info.fontMetrics()
        self._info.setText(fm.elidedText(text, Qt.ElideMiddle, self.WIDTH - 48))
        missing = not os.path.isfile(s.path)
        self._info.setToolTip(s.path + ("\n(file non trovato)" if missing else ""))
        self._info.setStyleSheet(f"color: {theme.WARNING};" if missing else "")

    def _update_play_button(self) -> None:
        playing = False
        if self._id:
            try:
                playing = self._engine.is_playing(self._id)
            except Exception:
                playing = False
        self._play.setText("Ferma" if playing else "Riproduci")
        self._play.setIcon(symbol_icon("stop" if playing else "play", theme.ACCENT_TEXT))

    def _on_playing_changed(self, sound_id: str, _playing: bool) -> None:
        if sound_id == self._id:
            self._update_play_button()
            s = self._library.get(sound_id)
            if s is not None:
                self._update_info(s)

    def _set_field(self, **fields) -> None:
        if not self._id:
            return
        try:
            self._library.update_sound(self._id, **fields)
        except (KeyError, ValueError, TypeError) as exc:
            self.message.emit(f"Impossibile salvare: {exc}", "error")
            self.refresh()

    def _on_stop_others(self, state) -> None:
        state = Qt.CheckState(state)
        value = None if state == Qt.PartiallyChecked else (state == Qt.Checked)
        self._set_field(stop_others=value)

    def _commit_name(self) -> None:
        if not self._id:
            return
        s = self._library.get(self._id)
        name = self._name.text().strip()
        if s is None:
            return
        if not name:
            self._name.setText(s.name)
            return
        if name != s.name:
            self._set_field(name=name)

    def _toggle_play(self) -> None:
        if not self._id:
            return
        if self._engine.is_playing(self._id):
            self._engine.stop(self._id)
        else:
            self._engine.trigger(self._id)
        self._update_play_button()

    def _choose_icon(self) -> None:
        if not self._id:
            return
        path = choose_image(self.window())
        if path:
            self._apply_icon(path)

    def _apply_icon(self, path: str | None) -> None:
        if not self._id:
            return
        try:
            self._library.set_icon(self._id, path)
        except (KeyError, ValueError, OSError) as exc:
            self.message.emit(f"Icona non valida: {exc}", "error")

    def _delete_sound(self) -> None:
        s = self._library.get(self._id) if self._id else None
        if s is None:
            return
        if confirm_delete(self.window(), s.name):
            try:
                self._engine.stop(s.id)
            except Exception:
                pass
            self._library.remove_sound(s.id)


# --- Settings page -----------------------------------------------------------------

class _Card(QFrame):
    def __init__(self, symbol: str, title: str, subtitle: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("settingsCard")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(22, 18, 22, 20)
        self.body.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(12)
        ic = QLabel()
        ic.setPixmap(symbol_pixmap(symbol, 22, theme.ACCENT, self.devicePixelRatioF()))
        ic.setFixedSize(22, 22)
        col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("cardTitle")
        col.addWidget(t)
        if subtitle:
            st = QLabel(subtitle)
            st.setObjectName("hint")
            st.setWordWrap(True)
            col.addWidget(st)
        head.addWidget(ic, 0, Qt.AlignTop)
        head.addLayout(col, 1)
        self.body.addLayout(head)


def _row(label_text: str, widget: QWidget, trailing: QWidget | None = None) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(12)
    lb = QLabel(label_text)
    lb.setObjectName("caption")
    lb.setFixedWidth(150)
    row.addWidget(lb)
    row.addWidget(widget, 1)
    if trailing is not None:
        row.addWidget(trailing)
    return row


class _ElidedLabel(QLabel):
    """Single-line label that elides its text in the middle (long folder paths)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._full = ""
        self.setMinimumWidth(80)
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)

    def set_full_text(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self._elide()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()

    def _elide(self) -> None:
        super().setText(self.fontMetrics().elidedText(self._full, Qt.ElideMiddle, max(20, self.width())))


def _power_pixmap(size: int, color: str, dpr: float):
    """Power symbol in the ui/icons.py style (24x24 grid, round 1.9 px strokes)."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPen, QPixmap
    side = max(1, int(round(size * dpr)))
    pm = QPixmap(side, side)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(side / 24.0, side / 24.0)
    pen = QPen(QColor(color), 1.9)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.drawArc(QRectF(4.5, 5, 15, 15), 130 * 16, 280 * 16)
    p.drawLine(QPointF(12, 3.5), QPointF(12, 11))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


class StartupCard(_Card):
    """Settings card "Avvio": start at login (XDG autostart file), start minimized, close to tray."""

    message = Signal(str, str)   # text, level (toast)
    _INDENT = ToggleSwitch.TRACK_W + 9   # align hints with the switch labels

    def __init__(self, controller: OutputController, parent=None):
        super().__init__("auto", "Avvio",
                         "Avvia la soundboard insieme al sistema e tienila pronta nell'area di notifica.",
                         parent)
        for lb in self.findChildren(QLabel):   # the header icon: use a power symbol
            if not lb.pixmap().isNull():
                lb.setPixmap(_power_pixmap(22, theme.ACCENT, self.devicePixelRatioF()))
                break
        self._c = controller
        self.autostart_switch = ToggleSwitch("Avvia all'accesso")
        self.autostart_switch.setToolTip("Avvia la soundboard quando accedi al computer")
        self.minimized_switch = ToggleSwitch("All'avvio automatico resta nell'area di notifica")
        self.minimized_switch.setToolTip("All'accesso compare solo l'icona, senza aprire la finestra")
        self.tray_switch = ToggleSwitch("Chiudendo la finestra resta attiva nell'area di notifica")
        self.tray_switch.setToolTip("Chiudere la finestra non chiude la soundboard: usa Esci dal menu "
                                    "dell'icona (o Ctrl+Q)")
        hint = QLabel("Le scorciatoie globali funzionano solo mentre la soundboard è in esecuzione. "
                      "Per chiuderla del tutto usa Esci dal menu dell'icona o Ctrl+Q.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        hint.setContentsMargins(self._INDENT, 0, 0, 0)
        self.no_tray = QLabel("L'area di notifica non è disponibile su questo desktop: la soundboard "
                              "non può restare attiva senza finestra, quindi chiudendo la finestra "
                              "si chiude.")
        self.no_tray.setObjectName("hint")
        self.no_tray.setStyleSheet(f"color: {theme.WARNING};")
        self.no_tray.setWordWrap(True)
        self.no_tray.setContentsMargins(self._INDENT, 0, 0, 0)
        for w in (self.autostart_switch, self.minimized_switch, self.tray_switch, hint, self.no_tray):
            self.body.addWidget(w)

        self.autostart_switch.toggled.connect(self._set_autostart)
        self.minimized_switch.toggled.connect(
            lambda on: self._c.library.update_settings(start_minimized=bool(on)))
        self.tray_switch.toggled.connect(
            lambda on: self._c.library.update_settings(close_to_tray=bool(on)))
        controller.changed.connect(self.sync)
        try:
            from PySide6.QtWidgets import QSystemTrayIcon
            available = bool(QSystemTrayIcon.isSystemTrayAvailable())
        except Exception:
            available = False
        self.set_tray_available(available)   # the TrayController overrides this

    def set_tray_available(self, on: bool) -> None:
        self._tray = bool(on)
        self.minimized_switch.setEnabled(self._tray)
        self.tray_switch.setEnabled(self._tray)
        self.no_tray.setVisible(not self._tray)
        self.sync()

    def _set_autostart(self, on: bool) -> None:
        from .. import autostart
        try:
            autostart.set_enabled(on)
        except OSError as exc:
            self.message.emit(f"Impossibile modificare l'avvio automatico: {exc}", "error")
        self.sync()

    def sync(self) -> None:
        from .. import autostart
        s = self._c.settings
        for sw, value in ((self.autostart_switch, autostart.is_enabled()),
                          (self.minimized_switch, s.start_minimized),
                          (self.tray_switch, s.close_to_tray)):
            sw.blockSignals(True)
            sw.setChecked(bool(value))
            sw.blockSignals(False)

    def showEvent(self, e):
        super().showEvent(e)
        self.sync()   # the autostart file may have changed outside the app


class SettingsPage(QFrame):
    def __init__(self, controller: OutputController, parent=None, hotkeys: HotkeyBridge | None = None):
        super().__init__(parent)
        self.setObjectName("contentCard")
        self._c = controller
        self._hk = hotkeys if hotkeys is not None else HotkeyBridge(controller.library, None, self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        outer.addWidget(scroll)
        body = QWidget()
        body.setObjectName("settingsBody")
        scroll.setWidget(body)
        center = QHBoxLayout(body)
        center.setContentsMargins(28, 26, 28, 28)
        col_w = QWidget()
        col_w.setObjectName("transparent")
        col_w.setMaximumWidth(760)
        center.addStretch(1)
        center.addWidget(col_w, 100)
        center.addStretch(1)
        col = QVBoxLayout(col_w)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)
        title = QLabel("Impostazioni")
        title.setObjectName("pageTitle")
        col.addWidget(title)
        col.addSpacing(4)

        # --- Tu
        you = _Card("headphones", "Tu", "Senti i suoni anche tu, sul dispositivo che preferisci.")
        self.monitor_switch = ToggleSwitch("Ascoltami")
        you.body.addWidget(self.monitor_switch)
        self.monitor_combo = QComboBox()
        self.monitor_combo.setMinimumWidth(200)
        you.body.addLayout(_row("Dispositivo di uscita", self.monitor_combo))
        self.monitor_vol = VolumeSlider()
        self.monitor_pct = QLabel()
        self.monitor_pct.setObjectName("percent")
        self.monitor_pct.setFixedWidth(40)
        you.body.addLayout(_row("Volume", self.monitor_vol, self.monitor_pct))
        col.addWidget(you)

        # --- Mic
        mic = _Card("mic", "Microfono", "Fai sentire i suoni a chi ti ascolta su Discord, OBS e simili.")
        self.mic_switch = ToggleSwitch("Suona nel microfono")
        mic.body.addWidget(self.mic_switch)
        self.mic_combo = QComboBox()
        self.mic_combo.setMinimumWidth(200)
        self.mic_combo.setToolTip(MIC_HINT)
        mic.body.addLayout(_row("Sorgente microfono", self.mic_combo))
        hint = QLabel(MIC_HINT)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        hint.setContentsMargins(162, 0, 0, 0)
        mic.body.addWidget(hint)
        self.mic_vol = VolumeSlider()
        self.mic_pct = QLabel()
        self.mic_pct.setObjectName("percent")
        self.mic_pct.setFixedWidth(40)
        mic.body.addLayout(_row("Volume", self.mic_vol, self.mic_pct))
        self.mic_status = StatusLabel()
        mic.body.addLayout(_row("Stato", self.mic_status))
        col.addWidget(mic)

        # --- Playback policies
        play = _Card("restart", "Riproduzione",
                     "Comportamento predefinito; ogni suono può sovrascriverlo nel pannello dei dettagli.")
        self.other_seg = Segmented([("overlap", "Sovrapponi", OTHER_POLICY_OPTIONS[0][2]),
                                    ("stop", "Ferma gli altri", OTHER_POLICY_OPTIONS[1][2])], large=True)
        r1 = _row("Avviando un suono", self.other_seg)
        r1.addStretch(1)
        r1.setStretch(1, 0)
        play.body.addLayout(r1)
        h1 = QLabel("Cosa succede ai suoni già in riproduzione quando ne avvii un altro.")
        h1.setObjectName("hint")
        h1.setContentsMargins(162, 0, 0, 4)
        h1.setWordWrap(True)
        play.body.addWidget(h1)
        self.same_seg = Segmented([("overlap", "Sovrapponi", SAME_POLICY_OPTIONS[0][2]),
                                   ("restart", "Riavvia", SAME_POLICY_OPTIONS[1][2]),
                                   ("stop", "Avvia/ferma", SAME_POLICY_OPTIONS[2][2])], large=True)
        r2 = _row("Stesso suono", self.same_seg)
        r2.addStretch(1)
        r2.setStretch(1, 0)
        play.body.addLayout(r2)
        h2 = QLabel("Cosa succede riproducendo un suono che sta già suonando.")
        h2.setObjectName("hint")
        h2.setContentsMargins(162, 0, 0, 0)
        h2.setWordWrap(True)
        play.body.addWidget(h2)
        col.addWidget(play)

        # --- Global hotkeys
        keys = _Card("keyboard", "Scorciatoie",
                     "Riproduci e ferma i suoni con un tasto. I tasti dei singoli suoni si assegnano "
                     "nel pannello dei dettagli.")
        self.hk_switch = ToggleSwitch("Scorciatoie globali attive")
        self.hk_switch.setToolTip("Disattivale per liberare i tasti senza perdere le assegnazioni")
        keys.body.addWidget(self.hk_switch)
        self.hk_stop_all = HotkeyRow("Ferma tutto", self._hk, caption_width=150, spacing=12,
                                     max_edit_width=260)
        self.hk_stop_all.caption.setToolTip("Tasto globale che ferma tutti i suoni")
        self.hk_stop_all.edit.set_checker(
            lambda key: self._hk.check(key, ("settings", "hotkey_stop_all")))
        keys.body.addWidget(self.hk_stop_all)
        h4 = QLabel("Funzionano anche quando la soundboard non è in primo piano (ad esempio in gioco). "
                    "Le trovi anche in Impostazioni di sistema → Scorciatoie.")
        h4.setObjectName("hint")
        h4.setContentsMargins(162, 0, 0, 0)
        h4.setWordWrap(True)
        keys.body.addWidget(h4)
        self.hk_status = StatusLabel()
        keys.body.addLayout(_row("Stato", self.hk_status))
        col.addWidget(keys)

        # --- Start at login / tray (soundboard/autostart.py, soundboard/tray.py)
        self.startup = StartupCard(controller)
        col.addWidget(self.startup)

        # --- Downloads from the web
        dl = _Card("folder", "Download",
                   "Cartella in cui vengono salvati i suoni scaricati dal web.")
        self.dl_path = _ElidedLabel()
        dl.body.addLayout(_row("Cartella", self.dl_path))
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.setContentsMargins(162, 0, 0, 0)
        self.dl_change = QPushButton("Cambia…")
        self.dl_change.setCursor(Qt.PointingHandCursor)
        self.dl_change.setToolTip("Scegli un'altra cartella per i suoni scaricati")
        self.dl_open = QPushButton("Apri cartella")
        self.dl_open.setIcon(symbol_icon("folder", theme.TEXT))
        self.dl_open.setIconSize(QSize(16, 16))
        self.dl_open.setCursor(Qt.PointingHandCursor)
        self.dl_reset = QPushButton("Predefinita")
        self.dl_reset.setCursor(Qt.PointingHandCursor)
        self.dl_reset.setToolTip(f"Torna alla cartella predefinita ({default_download_dir()})")
        btns.addWidget(self.dl_change)
        btns.addWidget(self.dl_open)
        btns.addWidget(self.dl_reset)
        btns.addStretch(1)
        dl.body.addLayout(btns)
        h3 = QLabel("I suoni aggiunti con «Aggiungi a Soundpad» su siti come uwupad.me, o trascinando "
                    "nella finestra un link a un file audio, vengono scaricati in questa cartella e "
                    "aggiunti alla libreria.")
        h3.setObjectName("hint")
        h3.setContentsMargins(162, 0, 0, 0)
        h3.setWordWrap(True)
        dl.body.addWidget(h3)
        col.addWidget(dl)
        col.addStretch(1)

        # wiring
        c = controller
        self.monitor_switch.toggled.connect(c.set_monitor_enabled)
        self.mic_switch.toggled.connect(c.set_mic_enabled)
        self.monitor_vol.valueChanged.connect(c.set_monitor_volume)
        self.mic_vol.valueChanged.connect(c.set_mic_volume)
        self.monitor_combo.activated.connect(
            lambda i: c.set_monitor_device(self.monitor_combo.itemData(i)))
        self.mic_combo.activated.connect(lambda i: c.set_mic_source(self.mic_combo.itemData(i)))
        self.other_seg.valueChanged.connect(c.set_other_policy)
        self.same_seg.valueChanged.connect(c.set_same_policy)
        self.dl_change.clicked.connect(self._choose_download_dir)
        self.dl_open.clicked.connect(self._open_download_dir)
        self.dl_reset.clicked.connect(lambda: c.set_download_dir(None))
        c.changed.connect(self.sync)
        c.devicesChanged.connect(self._fill_combos)
        self.hk_switch.toggled.connect(self._hk.set_enabled)
        self.hk_stop_all.edit.hotkeyChanged.connect(self._save_stop_all)
        self._hk.changed.connect(self._sync_hotkeys)
        self._fill_combos()
        self.sync()
        self._sync_hotkeys(reset=True)

    def _save_stop_all(self, value) -> None:
        try:
            self._c.library.update_settings(hotkey_stop_all=value)
        except ValueError as exc:
            self.hk_stop_all.set_hotkey(self._c.settings.hotkey_stop_all)
            self.hk_stop_all.show_message(str(exc), "error")

    def _sync_hotkeys(self, reset: bool = False) -> None:
        s = self._c.settings
        self.hk_switch.blockSignals(True)
        self.hk_switch.setChecked(bool(s.hotkeys_enabled))
        self.hk_switch.blockSignals(False)
        self.hk_stop_all.set_hotkey(s.hotkey_stop_all, reset_message=reset)
        text, level, tip = self._hk.status()
        self.hk_status.set_status(text, level, tip)

    def _choose_download_dir(self) -> None:
        start = self._c.download_dir()
        path = QFileDialog.getExistingDirectory(
            self, "Cartella dei download", str(start if start.is_dir() else start.parent))
        if path:
            self._c.set_download_dir(path)

    def _open_download_dir(self) -> None:
        d = self._c.download_dir()
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _fill_combos(self) -> None:
        s = self._c.settings
        self.monitor_combo.blockSignals(True)
        self.monitor_combo.clear()
        found = False
        for dev_id, desc in self._c.output_devices():
            self.monitor_combo.addItem(desc, dev_id)
            found = found or dev_id == s.monitor_device
        if not found and s.monitor_device:
            self.monitor_combo.addItem(f"{s.monitor_device} (non disponibile)", s.monitor_device)
        self.monitor_combo.blockSignals(False)

        self.mic_combo.blockSignals(True)
        self.mic_combo.clear()
        found = False
        for src in self._c.sources():
            self.mic_combo.addItem(src.description or src.name, src.name)
            self.mic_combo.setItemData(self.mic_combo.count() - 1, src.name, Qt.ToolTipRole)
            found = found or src.name == s.mic_source
        if not found and s.mic_source:
            self.mic_combo.addItem(f"{s.mic_source} (non disponibile)", s.mic_source)
        if self.mic_combo.count() == 0:
            self.mic_combo.addItem("Nessuna sorgente trovata", None)
        self.mic_combo.blockSignals(False)
        self.sync()

    def sync(self) -> None:
        s = self._c.settings
        for w in (self.monitor_switch, self.mic_switch, self.monitor_vol, self.mic_vol,
                  self.monitor_combo, self.mic_combo):
            w.blockSignals(True)
        self.monitor_switch.setChecked(s.monitor_enabled)
        self.mic_switch.setChecked(s.mic_enabled)
        self.monitor_vol.setValue(round(s.monitor_volume * 100))
        self.mic_vol.setValue(round(s.mic_volume * 100))
        self.monitor_pct.setText(f"{round(s.monitor_volume * 100)}%")
        self.mic_pct.setText(f"{round(s.mic_volume * 100)}%")
        i = self.monitor_combo.findData(s.monitor_device)
        if i >= 0:
            self.monitor_combo.setCurrentIndex(i)
        i = self.mic_combo.findData(s.mic_source)
        if i >= 0:
            self.mic_combo.setCurrentIndex(i)
        for w in (self.monitor_switch, self.mic_switch, self.monitor_vol, self.mic_vol,
                  self.monitor_combo, self.mic_combo):
            w.blockSignals(False)
        self.other_seg.set_value(s.other_sounds_policy)
        self.same_seg.set_value(s.same_sound_policy)
        text, level, tip = self._c.mic_status()
        self.mic_status.set_status(text, level, tip)
        self.dl_path.set_full_text(str(self._c.download_dir()))
        self.dl_reset.setVisible(not self._c.download_dir_is_default())
