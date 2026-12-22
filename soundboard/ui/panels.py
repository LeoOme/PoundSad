"""Right-hand detail panel, Settings page and the controller shared by the output widgets."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QLocale, QObject, QRectF, QSize, Qt, QTimer, QUrl, Signal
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

from .. import APP_NAME, i18n
from ..config import SUPPORTED_IMAGE_EXTS, default_download_dir, effect_label, effective_download_dir
from ..i18n import tr
from . import theme
from .dialogs import choose_image, confirm_delete
from .hotkey_edit import HotkeyBridge, HotkeyRow
from .icons import SoundIconCache, draw_symbol, symbol_icon, symbol_pixmap
from .sound_views import format_duration
from .widgets import RoundToggle, Segmented, StatusLabel, ToggleSwitch, VolumeSlider, hline

try:
    from ..pipewire_router import INJECT_SINK_NAME, inject_sink_description
except Exception:  # pragma: no cover - router module not importable
    INJECT_SINK_NAME = "soundboard_inject"

    def inject_sink_description() -> str:
        return ""

# Texts are translated when used (never at import time: the language is chosen at startup).

def other_policy_options() -> list[tuple[str, str, str]]:
    """Global "other sounds" policy: [(value, label, tooltip), ...]."""
    return [
        ("overlap", tr("Overlap"), tr("The new sound plays together with the ones already playing")),
        ("stop", tr("Stop"), tr("Starting a sound stops all the others")),
    ]


def same_policy_options() -> list[tuple[str, str, str]]:
    """Global "same sound" policy: [(value, label, tooltip), ...]."""
    return [
        ("overlap", tr("Overlap"), tr("Each new play overlaps the one already playing")),
        ("restart", tr("Restart"), tr("Playing it again restarts it from the beginning")),
        ("stop", tr("Stop"), tr("Playing it again while it plays stops it (play/stop)")),
    ]


def play_mode_labels() -> dict[str, str]:
    return {"overlap": tr("Overlap"), "restart": tr("Restart"), "stop": tr("Play/stop")}


def mic_hint(cable_mode: bool = False) -> str:
    if cable_mode:
        return tr("Sounds are played into a virtual audio cable (for example the free VB-CABLE "
                  "on Windows or BlackHole on macOS). In Discord, OBS and similar apps choose the "
                  "cable's recording side (e.g. “CABLE Output”) as the microphone. To keep your "
                  "voice, choose your real microphone under “Your voice”: it is mixed into the "
                  "cable too.")
    return tr("Choose the source your apps record from (Discord, OBS, …), e.g. "
              "“Easy Effects Source” to keep your filters. Sounds are added to the audio "
              "those apps receive, with no virtual microphone to select.")


CABLE_HELP_URL = "https://vb-audio.com/Cable/"
CABLE_HELP_URL_MAC = "https://existential.audio/blackhole/"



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
        if self.is_cable_mode():
            router.passthrough_changed.connect(self.changed)
            self._media.audioInputsChanged.connect(self.devicesChanged)

    @property
    def settings(self):
        return self.library.settings

    def is_cable_mode(self) -> bool:
        """Windows/macOS: the mic output is a virtual cable (device_router.py), not PipeWire."""
        return getattr(self.router, "kind", "") == "device"

    # --- devices
    def output_devices(self) -> list[tuple[str | None, str]]:
        out: list[tuple[str | None, str]] = [(None, tr("System default"))]
        for dev in QMediaDevices.audioOutputs():
            dev_id = bytes(dev.id().data()).decode(errors="replace")
            if INJECT_SINK_NAME in dev_id or INJECT_SINK_NAME in dev.description():
                continue
            # Description check as a fallback (older versions used "Soundboard (interno)").
            if dev.description().strip() in ("Soundboard (interno)", inject_sink_description()):
                continue
            out.append((dev_id, dev.description()))
        return out

    def monitor_device_label(self) -> str:
        cur = self.settings.monitor_device
        for dev_id, desc in self.output_devices():
            if dev_id == cur:
                return desc
        return tr("{name} (unavailable)", name=cur) if cur else tr("System default")

    def sources(self):
        try:
            return list(self.router.list_sources())
        except Exception:
            return []

    def source_label(self, name: str | None = None) -> str:
        name = self.settings.mic_source if name is None else name
        if not name and self.is_cable_mode():
            label = self._router_call("device_label")
            return tr("Automatic ({device})", device=label) if label else tr("No virtual cable")
        if not name:
            return tr("No source")
        for src in self.sources():
            if src.name == name:
                return src.description or src.name
        return tr("{name} (unavailable)", name=name)

    def source_choices(self) -> list[tuple[str | None, str, str]]:
        """(value, label, tooltip) for the source combo and menu, current value included even
        when unavailable. Cable mode starts with "Automatic" (None)."""
        cur = self.settings.mic_source
        out: list[tuple[str | None, str, str]] = []
        if self.is_cable_mode():
            label = self._router_call("device_label") if not cur else None
            out.append((None, tr("Automatic ({device})", device=label) if label else tr("Automatic"),
                        tr("Use the first virtual cable found")))
        names = set()
        for src in self.sources():
            names.add(src.name)
            out.append((src.name, src.description or src.name, src.name))
        if cur and cur not in names:
            out.append((cur, tr("{name} (unavailable)", name=cur), cur))
        return out

    def source_tip(self) -> str:
        if self.is_cable_mode():
            side = self._router_call("recording_side")
            if side:
                return tr("In Discord/OBS choose “{device}” as the microphone", device=side)
            return tr("No virtual cable found: install one (e.g. VB-CABLE or BlackHole)")
        return tr("Tip: choose “Easy Effects Source” to keep your filters")

    def mic_available(self) -> bool:
        """Can "play into microphone" work with the current choice?"""
        if self.is_cable_mode():
            return bool(self._router_call("is_sink_ready"))
        return bool(self.settings.mic_source)

    def passthrough_choices(self) -> list[tuple[str | None, str]]:
        cur = self.settings.mic_passthrough
        out: list[tuple[str | None, str]] = [(None, tr("Don't mix my microphone"))]
        ids = set()
        for src in self._router_call("list_inputs") or []:
            ids.add(src.name)
            out.append((src.name, src.description or src.name))
        if cur and cur not in ids:
            out.append((cur, tr("{name} (unavailable)", name=cur)))
        return out

    def set_mic_passthrough(self, dev_id: str | None) -> None:
        self.library.update_settings(mic_passthrough=dev_id)

    def _router_call(self, name: str, *args):
        try:
            fn = getattr(self.router, name, None)
            return fn(*args) if fn is not None else None
        except Exception:
            return None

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
        if on and not self.settings.mic_source and not self.is_cable_mode():  # cable: automatic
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
            return (tr("Off"), "off",
                    tr("Turn on “Play into microphone” so the people listening to you hear the sounds."))
        if self.is_cable_mode():
            return self._cable_status()
        try:
            ready = self.router.is_sink_ready()
        except Exception:
            ready = False
        if not ready:
            return (tr("Internal sink not ready"), "warn",
                    tr("The connection with PipeWire is not ready yet: sounds don't reach the microphone."))
        if not s.mic_source:
            return (tr("Choose a source"), "warn", tr("Choose the microphone source your apps record from."))
        src = self.source_label()
        try:
            clients = list(self.router.injected_clients())
        except Exception:
            clients = []
        if clients:
            text = tr("Active in: {apps}", apps=", ".join(clients))
            return (text, "ok", text + "\n" + tr("Source: {source}", source=src))
        return (tr("No app is recording"), "idle",
                tr("No app is recording from {source}.\nAs soon as an app (e.g. Discord) uses this source, "
                   "it will receive the sounds too.", source=src))


    def _cable_status(self) -> tuple[str, str, str]:
        s = self.settings
        label = self._router_call("device_label")
        if not label:
            if s.mic_source:
                return (tr("Cable not connected"), "warn",
                        tr("The chosen device ({name}) isn't available. Connect it or choose "
                           "another one.", name=self.source_label()))
            return (tr("No virtual cable"), "warn",
                    tr("Windows and macOS can't add sounds to your microphone by themselves.\n"
                       "Install a free virtual audio cable (VB-CABLE on Windows, BlackHole on "
                       "macOS): it is found automatically.\nOBS doesn't need it: add PoundSad "
                       "with “Application Audio Capture”."))
        side = self._router_call("recording_side") or label
        state = self._router_call("passthrough_state") or (False, None)
        running, error = state
        if s.mic_passthrough and error:
            return (tr("Your voice isn't mixed"), "warn", error)
        voice = (tr("Your voice is mixed in too.") if s.mic_passthrough and running
                 else tr("Your voice is not mixed in (“Your voice”: off)."))
        return (tr("Into: {device}", device=label), "ok",
                tr("In Discord/OBS choose “{device}” as the microphone.", device=side) + "\n" + voice)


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
        self.setToolTip(tr("Click to choose an image (you can also drag it here)"))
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
                       tr("Drop here") if self._drag else tr("Change image"))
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
    """Inline notice line: icon + wrapped text + optional link button (warning or accent color)."""

    def __init__(self, parent=None, color: str | None = None, symbol: str = "warning"):
        super().__init__(parent)
        color = color or theme.WARNING
        self.setObjectName("hotkeyNotice")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QFrame#hotkeyNotice {{ background: {theme.qcolor(color, 0.09).name(QColor.HexArgb)};"
            f" border-radius: 8px; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 8, 7)
        lay.setSpacing(8)
        self.icon = QLabel()
        self.icon.setFixedSize(16, 16)
        self.icon.setPixmap(symbol_pixmap(symbol, 16, color, self.devicePixelRatioF()))
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setStyleSheet(f"color: {color}; font-size: 12px;")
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
        t = QLabel(tr("No sound selected"))
        t.setObjectName("sectionTitle")
        t.setAlignment(Qt.AlignCenter)
        el.addWidget(t)
        h = QLabel(tr("Select a sound to change its icon, volume and play mode."))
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
        self._change_icon = QPushButton(tr("Change icon"))
        self._change_icon.setObjectName("link")
        self._change_icon.setCursor(Qt.PointingHandCursor)
        self._remove_icon = QPushButton(tr("Remove icon"))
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
        self._name.setToolTip(tr("Click to rename"))
        lay.addWidget(self._name)
        self._info = QLabel()
        self._info.setObjectName("hint")
        self._info.setAlignment(Qt.AlignCenter)
        lay.addSpacing(2)
        lay.addWidget(self._info)
        # "Modificato" badge: shown when the sound has non-destructive audio edits
        self._edited_badge = QLabel(tr("Edited"))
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

        self._play = QPushButton(tr("Play"))
        self._play.setObjectName("primary")
        self._play.setIconSize(QSize(16, 16))
        self._play.setCursor(Qt.PointingHandCursor)
        self._play.setMinimumHeight(38)
        self._edit_audio = QPushButton(tr("Edit audio…"))
        self._edit_audio.setIcon(symbol_icon("scissors", theme.TEXT_DIM))
        self._edit_audio.setIconSize(QSize(16, 16))
        self._edit_audio.setCursor(Qt.PointingHandCursor)
        self._edit_audio.setMinimumHeight(38)
        self._edit_audio.setToolTip(tr("Trim, fades, gain and normalization "
                                       "(the original file doesn't change)"))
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
        vlabel = QLabel(tr("Volume"))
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
        lay.addWidget(_section_header("restart", tr("Play mode")))
        lay.addSpacing(12)
        modes = QHBoxLayout()
        modes.setSpacing(0)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_buttons: dict[str | None, RoundToggle] = {}
        mode_defs = [
            (None, "auto", tr("Default: uses the global “Same sound” setting")),
            ("overlap", "overlap", tr("Overlap: each new play overlaps the one already playing")),
            ("restart", "restart", tr("Restart: playing it again restarts it from the beginning")),
            ("stop", "playstop", tr("Play/stop: playing it again while it plays stops it")),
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
        lay.addWidget(_section_header("sliders", tr("Options")))
        lay.addSpacing(12)
        self._stop_others = QCheckBox(tr("Stop other sounds"))
        self._stop_others.setTristate(True)
        self._stop_others.setCursor(Qt.PointingHandCursor)
        self._stop_others.setToolTip(tr(
            "Checked: starting this sound stops the others.\nEmpty: it overlaps the others.\n"
            "Dash: follows the global “Other sounds” setting."))
        lay.addWidget(self._stop_others)
        self._stop_hint = QLabel()
        self._stop_hint.setObjectName("hint")
        self._stop_hint.setContentsMargins(30, 0, 0, 0)
        lay.addWidget(self._stop_hint)
        lay.addSpacing(10)
        self._loop = QCheckBox(tr("Loop"))
        self._loop.setCursor(Qt.PointingHandCursor)
        self._loop.setToolTip(tr("Repeats the sound until you stop it"))
        lay.addWidget(self._loop)
        lay.addSpacing(11)
        lay.addWidget(hline())
        lay.addSpacing(11)

        # global hotkeys
        lay.addWidget(_section_header("keyboard", tr("Shortcuts")))
        lay.addSpacing(10)
        self._hk_rows: dict[str, HotkeyRow] = {}
        for field, caption, tip in (
                ("hotkey_play", tr("Play"), tr("Global shortcut that plays this sound")),
                ("hotkey_stop", tr("Stop"), tr("Global shortcut that stops this sound"))):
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

        self._delete = QPushButton(tr("Delete sound"))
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
                    end = tr("end") if s.trim_end_ms is None else f"{s.trim_end_ms / 1000:.2f} s"
                    tip.append(tr("Trim: {start} s – {end}", start=f"{s.trim_start_ms / 1000:.2f}", end=end))
                if s.fade_in_ms or s.fade_out_ms:
                    tip.append(tr("Fade: {fade_in} ms / {fade_out} ms",
                                  fade_in=s.fade_in_ms, fade_out=s.fade_out_ms))
                if s.gain_db:
                    tip.append(tr("Gain: {gain} dB", gain=f"{s.gain_db:+.1f}"))
                if s.normalize:
                    tip.append(tr("Normalized"))
                if s.pitch_semitones:
                    st = s.pitch_semitones
                    num = QLocale().toString(abs(st), "f", 0 if st == int(st) else 1)
                    tip.append(tr("Pitch: {value} semitones", value=("+" if st > 0 else "−") + num))
                if s.speed != 1.0:
                    num = QLocale().toString(float(s.speed), "f", 2)
                    point = QLocale().decimalPoint()
                    tip.append(tr("Speed: {value}×", value=num.rstrip("0").rstrip(point) if point in num else num))
                if s.reverse:
                    tip.append(tr("Reversed"))
                if s.effect and s.effect_amount:
                    tip.append(tr("Effect: {name} {amount} %", name=effect_label(s.effect),
                                  amount=s.effect_amount))
                tip.append(tr("The original file is not modified."))
                self._edited_badge.setToolTip("\n".join(tip))
            v = round(s.volume * 100)
            self._vol.setValue(v)
            self._vol_spin.setValue(v)
            mode = getattr(s, "play_mode", None)
            btn = self._mode_buttons.get(mode) or self._mode_buttons[None]
            btn.setChecked(True)
            labels = play_mode_labels()
            glob = labels.get(self._library.settings.same_sound_policy, "")
            if mode is None:
                self._mode_caption.setText(tr("Default · now: {mode}", mode=glob))
            else:
                self._mode_caption.setText(tr("{mode} · global: {global_mode}",
                                              mode=labels.get(mode, mode), global_mode=glob))
            so = getattr(s, "stop_others", None)
            self._stop_others.setCheckState(
                Qt.PartiallyChecked if so is None else (Qt.Checked if so else Qt.Unchecked))
            glob_stop = self._library.settings.other_sounds_policy == "stop"
            glob_txt = tr("stop the others") if glob_stop else tr("overlap")
            self._stop_hint.setText(tr("Follows global: {policy}", policy=glob_txt) if so is None
                                    else tr("Custom · global: {policy}", policy=glob_txt))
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
                tr("Global shortcuts are not available on this system"), None,
                tr("The KDE global shortcuts service can't be reached. Assigned shortcuts "
                   "are saved and will work as soon as it's available.") if hk.is_kde()
                else hk.unavailable_text())
        elif not hk.enabled():
            self._hk_notice.set_notice(tr("Global shortcuts are off"), tr("Turn on"),
                                       tr("Global shortcuts are turned off for all sounds."))
        else:
            failed = hk.failed_bindings()
            lines = []
            for action, label in ((f"play/{self._id}", tr("Play")), (f"stop/{self._id}", tr("Stop"))):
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
        self._info.setToolTip(s.path + ("\n" + tr("(file not found)") if missing else ""))
        self._info.setStyleSheet(f"color: {theme.WARNING};" if missing else "")

    def _update_play_button(self) -> None:
        playing = False
        if self._id:
            try:
                playing = self._engine.is_playing(self._id)
            except Exception:
                playing = False
        self._play.setText(tr("Stop") if playing else tr("Play"))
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
            self.message.emit(tr("Couldn't save: {error}", error=exc), "error")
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
            self.message.emit(tr("Invalid icon: {error}", error=exc), "error")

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
    """Settings card "Startup": start at login (XDG autostart file), start minimized, close to tray."""

    message = Signal(str, str)   # text, level (toast)
    _INDENT = ToggleSwitch.TRACK_W + 9   # align hints with the switch labels

    def __init__(self, controller: OutputController, parent=None):
        super().__init__("auto", tr("Startup"),
                         tr("Start the soundboard with your system and keep it ready in the "
                            "notification area."),
                         parent)
        for lb in self.findChildren(QLabel):   # the header icon: use a power symbol
            if not lb.pixmap().isNull():
                lb.setPixmap(_power_pixmap(22, theme.ACCENT, self.devicePixelRatioF()))
                break
        self._c = controller
        self.autostart_switch = ToggleSwitch(tr("Start at login"))
        self.autostart_switch.setToolTip(tr("Start the soundboard when you log in"))
        self.minimized_switch = ToggleSwitch(tr("When started at login, stay in the notification area"))
        self.minimized_switch.setToolTip(tr("At login only the icon appears, without opening the window"))
        self.tray_switch = ToggleSwitch(tr("Keep running in the notification area when the window is closed"))
        self.tray_switch.setToolTip(tr("Closing the window doesn't quit the soundboard: use Quit in the "
                                       "icon menu (or Ctrl+Q)"))
        hint = QLabel(tr("Global shortcuts only work while the soundboard is running. "
                         "To quit it completely, use Quit in the icon menu or Ctrl+Q."))
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        hint.setContentsMargins(self._INDENT, 0, 0, 0)
        self.no_tray = QLabel(tr("The notification area isn't available on this desktop: the soundboard "
                                 "can't keep running without a window, so closing the window "
                                 "quits it."))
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
            self.message.emit(tr("Couldn't change start at login: {error}", error=exc), "error")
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


def _globe_pixmap(size: int, color: str, dpr: float):
    """Globe symbol in the ui/icons.py style (24x24 grid, round 1.9 px strokes)."""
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
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(12, 12), 8.8, 8.8)
    p.drawEllipse(QPointF(12, 12), 3.9, 8.8)
    p.drawLine(QPointF(3.6, 9), QPointF(20.4, 9))
    p.drawLine(QPointF(3.6, 15), QPointF(20.4, 15))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


class LanguageCard(_Card):
    """Settings card "Language": interface language (Settings.language), applied after a restart.

    Changing it shows a notice with "Restart now", which calls the top-level window's
    ``restart_hook`` (set by app.py); without that hook only the notice is shown."""

    def __init__(self, controller: OutputController, parent=None):
        title = tr("Language")
        if title != "Language":   # findable even by someone who can't read the current language
            title = f"{title} · Language"
        super().__init__("auto", title,
                         tr("Language of menus, buttons and messages. It changes when you restart "
                            "the app."), parent)
        for lb in self.findChildren(QLabel):   # the header icon: use a globe
            if not lb.pixmap().isNull():
                lb.setPixmap(_globe_pixmap(22, theme.ACCENT, self.devicePixelRatioF()))
                break
        self._c = controller
        self._changed = False
        self.combo = QComboBox()
        self.combo.setMinimumWidth(200)
        self.combo.setMaximumWidth(320)
        auto_name = i18n.LANGUAGES.get(i18n.system_language(), i18n.LANGUAGES["en"])
        self.combo.addItem(tr("Automatic ({language})", language=auto_name), "auto")
        self.combo.setItemData(0, tr("Follow the language of the desktop"), Qt.ToolTipRole)
        for code, name in i18n.LANGUAGES.items():   # each name in its own language
            self.combo.addItem(name, code)
        row = _row(tr("Interface language"), self.combo)
        row.addStretch(1)
        row.setStretch(1, 0)
        self.body.addLayout(row)

        self.notice = _Notice(color=theme.ACCENT, symbol="restart")
        self.notice.link.clicked.connect(self._restart)
        notice_row = QHBoxLayout()
        notice_row.setContentsMargins(162, 0, 0, 0)
        notice_row.addWidget(self.notice, 1)
        self.body.addLayout(notice_row)

        self.combo.activated.connect(self._on_activated)
        controller.changed.connect(self.sync)
        self.sync()

    @staticmethod
    def _effective(setting: str | None) -> str:
        """Language a Settings.language value gives at the next start (desktop locale for auto)."""
        return setting if setting in i18n.LANGUAGES else i18n.system_language()

    def _restart_hook(self):
        hook = getattr(self.window(), "restart_hook", None)
        return hook if callable(hook) else None

    def _on_activated(self, index: int) -> None:
        value = self.combo.itemData(index)
        if value not in i18n.LANGUAGE_SETTINGS or value == self._c.settings.language:
            return
        self._changed = True
        self._c.library.update_settings(language=value)
        self.sync()

    def _restart(self) -> None:
        hook = self._restart_hook()
        if hook is not None:
            hook()

    def restart_needed(self) -> bool:
        return self._changed and self._effective(self._c.settings.language) != i18n.current()

    def sync(self) -> None:
        value = getattr(self._c.settings, "language", "auto")
        i = self.combo.findData(value if value in i18n.LANGUAGE_SETTINGS else "auto")
        self.combo.blockSignals(True)
        self.combo.setCurrentIndex(max(0, i))
        self.combo.blockSignals(False)
        if self.restart_needed():
            self.notice.set_notice(tr("Restart {app} to apply the new language", app=APP_NAME),
                                   tr("Restart now") if self._restart_hook() else None)
        else:
            self.notice.set_notice(None)

    def showEvent(self, e):
        super().showEvent(e)
        self.sync()   # the restart hook is attached to the window after the page is built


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
        title = QLabel(tr("Settings"))
        title.setObjectName("pageTitle")
        col.addWidget(title)
        col.addSpacing(4)

        # --- Tu
        you = _Card("headphones", tr("You"), tr("Hear the sounds yourself, on the device you prefer."))
        self.monitor_switch = ToggleSwitch(tr("Hear myself"))
        you.body.addWidget(self.monitor_switch)
        self.monitor_combo = QComboBox()
        self.monitor_combo.setMinimumWidth(200)
        you.body.addLayout(_row(tr("Output device"), self.monitor_combo))
        self.monitor_vol = VolumeSlider()
        self.monitor_pct = QLabel()
        self.monitor_pct.setObjectName("percent")
        self.monitor_pct.setFixedWidth(40)
        you.body.addLayout(_row(tr("Volume"), self.monitor_vol, self.monitor_pct))
        col.addWidget(you)

        # --- Mic
        mic = _Card("mic", tr("Microphone"),
                    tr("Let the people listening to you on Discord, OBS and similar apps hear the sounds."))
        self.mic_switch = ToggleSwitch(tr("Play into microphone"))
        mic.body.addWidget(self.mic_switch)
        cable = controller.is_cable_mode()
        self.mic_combo = QComboBox()
        self.mic_combo.setMinimumWidth(200)
        self.mic_combo.setToolTip(mic_hint(cable))
        mic.body.addLayout(_row(tr("Virtual cable") if cable else tr("Recording source"), self.mic_combo))
        self.voice_combo: QComboBox | None = None
        if cable:   # Windows/macOS: the real microphone mixed into the cable
            self.voice_combo = QComboBox()
            self.voice_combo.setMinimumWidth(200)
            self.voice_combo.setToolTip(tr("Your real microphone, mixed into the cable so the apps "
                                           "hear your voice and the sounds together"))
            mic.body.addLayout(_row(tr("Your voice"), self.voice_combo))
        hint = QLabel(mic_hint(cable))
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        hint.setContentsMargins(162, 0, 0, 0)
        mic.body.addWidget(hint)
        if cable:
            url = CABLE_HELP_URL_MAC if sys.platform == "darwin" else CABLE_HELP_URL
            get = QLabel(f'<a href="{url}">{tr("Get a free virtual cable")}</a>')
            get.setObjectName("hint")
            get.setOpenExternalLinks(True)
            get.setContentsMargins(162, 0, 0, 0)
            mic.body.addWidget(get)
        self.mic_vol = VolumeSlider()
        self.mic_pct = QLabel()
        self.mic_pct.setObjectName("percent")
        self.mic_pct.setFixedWidth(40)
        mic.body.addLayout(_row(tr("Volume"), self.mic_vol, self.mic_pct))
        self.mic_status = StatusLabel()
        mic.body.addLayout(_row(tr("Status"), self.mic_status))
        col.addWidget(mic)

        # --- Playback policies
        play = _Card("restart", tr("Playback"),
                     tr("Default behavior; each sound can override it in the details panel."))
        other = other_policy_options()
        self.other_seg = Segmented([("overlap", tr("Overlap"), other[0][2]),
                                    ("stop", tr("Stop others"), other[1][2])], large=True)
        r1 = _row(tr("Starting a sound"), self.other_seg)
        r1.addStretch(1)
        r1.setStretch(1, 0)
        play.body.addLayout(r1)
        h1 = QLabel(tr("What happens to the sounds already playing when you start another one."))
        h1.setObjectName("hint")
        h1.setContentsMargins(162, 0, 0, 4)
        h1.setWordWrap(True)
        play.body.addWidget(h1)
        same = same_policy_options()
        self.same_seg = Segmented([("overlap", tr("Overlap"), same[0][2]),
                                   ("restart", tr("Restart"), same[1][2]),
                                   ("stop", tr("Play/stop"), same[2][2])], large=True)
        r2 = _row(tr("Same sound"), self.same_seg)
        r2.addStretch(1)
        r2.setStretch(1, 0)
        play.body.addLayout(r2)
        h2 = QLabel(tr("What happens when you play a sound that is already playing."))
        h2.setObjectName("hint")
        h2.setContentsMargins(162, 0, 0, 0)
        h2.setWordWrap(True)
        play.body.addWidget(h2)
        col.addWidget(play)

        # --- Global hotkeys
        keys = _Card("keyboard", tr("Shortcuts"),
                     tr("Play and stop sounds with a key. Shortcuts for single sounds are assigned "
                        "in the details panel."))
        self.hk_switch = ToggleSwitch(tr("Global shortcuts on"))
        self.hk_switch.setToolTip(tr("Turn them off to free the keys without losing the assignments"))
        keys.body.addWidget(self.hk_switch)
        self.hk_stop_all = HotkeyRow(tr("Stop all"), self._hk, caption_width=150, spacing=12,
                                     max_edit_width=260)
        self.hk_stop_all.caption.setToolTip(tr("Global shortcut that stops all sounds"))
        self.hk_stop_all.edit.set_checker(
            lambda key: self._hk.check(key, ("settings", "hotkey_stop_all")))
        keys.body.addWidget(self.hk_stop_all)
        self.hk_pause = HotkeyRow(tr("Pause/Resume"), self._hk, caption_width=150, spacing=12,
                                  max_edit_width=260)
        self.hk_pause.caption.setToolTip(
            tr("Global shortcut that pauses the sounds where they are, and resumes them"))
        self.hk_pause.edit.set_checker(
            lambda key: self._hk.check(key, ("settings", "hotkey_pause")))
        keys.body.addWidget(self.hk_pause)
        h4 = QLabel(tr("They also work when the soundboard is not in the foreground (for example "
                       "in a game). You can also find them in System Settings → Shortcuts.")
                    if self._hk.is_kde() else
                    tr("They also work when the soundboard is not in the foreground (for example "
                       "in a game)."))
        h4.setObjectName("hint")
        h4.setContentsMargins(162, 0, 0, 0)
        h4.setWordWrap(True)
        keys.body.addWidget(h4)
        self.hk_status = StatusLabel()
        keys.body.addLayout(_row(tr("Status"), self.hk_status))
        col.addWidget(keys)

        # --- Start at login / tray (soundboard/autostart.py, soundboard/tray.py)
        self.startup = StartupCard(controller)
        col.addWidget(self.startup)

        # --- Downloads from the web
        dl = _Card("folder", tr("Downloads"),
                   tr("Folder where sounds downloaded from the web are saved."))
        self.dl_path = _ElidedLabel()
        dl.body.addLayout(_row(tr("Folder"), self.dl_path))
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.setContentsMargins(162, 0, 0, 0)
        self.dl_change = QPushButton(tr("Change…"))
        self.dl_change.setCursor(Qt.PointingHandCursor)
        self.dl_change.setToolTip(tr("Choose another folder for downloaded sounds"))
        self.dl_open = QPushButton(tr("Open folder"))
        self.dl_open.setIcon(symbol_icon("folder", theme.TEXT))
        self.dl_open.setIconSize(QSize(16, 16))
        self.dl_open.setCursor(Qt.PointingHandCursor)
        self.dl_reset = QPushButton(tr("Default"))
        self.dl_reset.setCursor(Qt.PointingHandCursor)
        self.dl_reset.setToolTip(tr("Go back to the default folder ({path})", path=default_download_dir()))
        btns.addWidget(self.dl_change)
        btns.addWidget(self.dl_open)
        btns.addWidget(self.dl_reset)
        btns.addStretch(1)
        dl.body.addLayout(btns)
        h3 = QLabel(tr("Sounds added from sites like uwupad.me (soundpad:// links) or myinstants.com "
                       "(\"Add to Wave Link\" button), or by dragging a link to an audio file into the "
                       "window, are downloaded to this folder and added to the library."))
        h3.setObjectName("hint")
        h3.setContentsMargins(162, 0, 0, 0)
        h3.setWordWrap(True)
        dl.body.addWidget(h3)
        col.addWidget(dl)

        # --- Interface language (applied at the next start)
        self.language = LanguageCard(controller)
        col.addWidget(self.language)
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
        if self.voice_combo is not None:
            self.voice_combo.activated.connect(
                lambda i: c.set_mic_passthrough(self.voice_combo.itemData(i)))
        self.other_seg.valueChanged.connect(c.set_other_policy)
        self.same_seg.valueChanged.connect(c.set_same_policy)
        self.dl_change.clicked.connect(self._choose_download_dir)
        self.dl_open.clicked.connect(self._open_download_dir)
        self.dl_reset.clicked.connect(lambda: c.set_download_dir(None))
        c.changed.connect(self.sync)
        c.devicesChanged.connect(self._fill_combos)
        self.hk_switch.toggled.connect(self._hk.set_enabled)
        self.hk_stop_all.edit.hotkeyChanged.connect(
            lambda v: self._save_app_hotkey(self.hk_stop_all, "hotkey_stop_all", v))
        self.hk_pause.edit.hotkeyChanged.connect(
            lambda v: self._save_app_hotkey(self.hk_pause, "hotkey_pause", v))
        self._hk.changed.connect(self._sync_hotkeys)
        self._fill_combos()
        self.sync()
        self._sync_hotkeys(reset=True)

    def _save_app_hotkey(self, row, field: str, value) -> None:
        try:
            self._c.library.update_settings(**{field: value})
        except ValueError as exc:
            row.set_hotkey(getattr(self._c.settings, field))
            row.show_message(str(exc), "error")

    def _sync_hotkeys(self, reset: bool = False) -> None:
        s = self._c.settings
        self.hk_switch.blockSignals(True)
        self.hk_switch.setChecked(bool(s.hotkeys_enabled))
        self.hk_switch.blockSignals(False)
        self.hk_stop_all.set_hotkey(s.hotkey_stop_all, reset_message=reset)
        self.hk_pause.set_hotkey(s.hotkey_pause, reset_message=reset)
        text, level, tip = self._hk.status()
        self.hk_status.set_status(text, level, tip)

    def _choose_download_dir(self) -> None:
        start = self._c.download_dir()
        path = QFileDialog.getExistingDirectory(
            self, tr("Downloads folder"), str(start if start.is_dir() else start.parent))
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
            self.monitor_combo.addItem(tr("{name} (unavailable)", name=s.monitor_device), s.monitor_device)
        self.monitor_combo.blockSignals(False)

        self.mic_combo.blockSignals(True)
        self.mic_combo.clear()
        for value, label, tip in self._c.source_choices():
            self.mic_combo.addItem(label, value)
            self.mic_combo.setItemData(self.mic_combo.count() - 1, tip, Qt.ToolTipRole)
        if self.mic_combo.count() == 0:
            self.mic_combo.addItem(tr("No sources found"), None)
        self.mic_combo.blockSignals(False)
        if self.voice_combo is not None:
            self.voice_combo.blockSignals(True)
            self.voice_combo.clear()
            for value, label in self._c.passthrough_choices():
                self.voice_combo.addItem(label, value)
            self.voice_combo.blockSignals(False)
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
        if self.voice_combo is not None:
            i = self.voice_combo.findData(s.mic_passthrough)
            if i >= 0:
                self.voice_combo.blockSignals(True)
                self.voice_combo.setCurrentIndex(i)
                self.voice_combo.blockSignals(False)
        for w in (self.monitor_switch, self.mic_switch, self.monitor_vol, self.mic_vol,
                  self.monitor_combo, self.mic_combo):
            w.blockSignals(False)
        self.other_seg.set_value(s.other_sounds_policy)
        self.same_seg.set_value(s.same_sound_policy)
        text, level, tip = self._c.mic_status()
        self.mic_status.set_status(text, level, tip)
        self.dl_path.set_full_text(str(self._c.download_dir()))
        self.dl_reset.setVisible(not self._c.download_dir_is_default())
