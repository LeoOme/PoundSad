"""Playback timeline of the selected sound: name, position, seek bar, length."""
from __future__ import annotations

import html

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget

from ..i18n import tr
from .sound_views import format_duration
from .widgets import VolumeSlider, label

REFRESH_MS = 50
NAME_MAX_WIDTH = 180


def format_position(ms: int) -> str:
    """m:ss, rounded down (a position never runs ahead of the clock)."""
    secs = max(0, int(ms)) // 1000
    return f"{secs // 60}:{secs % 60:02d}"


class _SeekBar(VolumeSlider):
    """Click or drag; the owner seeks at release. No wheel or keyboard: scrolling the board or
    moving in it with the arrows must never move a sound that others are hearing."""

    def __init__(self, parent=None):
        super().__init__(parent, min_width=80)
        self.setFocusPolicy(Qt.NoFocus)
        self.setRange(0, 1)

    def wheelEvent(self, e):
        e.ignore()


class PlaybackTimeline(QWidget):
    """Follows one sound (``set_sound``), whatever else is playing. Enabled only while that sound
    plays or is paused. ``engine``: playback_position(id), seek(id, ms), duration_ms(id)."""

    def __init__(self, library, engine, parent=None):
        super().__init__(parent)
        self.setObjectName("transparent")
        self._library = library
        self._engine = engine
        self._sid: str | None = None
        self._drag_sid: str | None = None       # sound grabbed on the bar, None = no drag

        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 0, 14, 0)
        lay.setSpacing(10)
        self.name = label("", "dim")
        self.name.setTextFormat(Qt.PlainText)   # names can come from the web
        self.position = label("0:00", "dim")
        self.position.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.bar = _SeekBar()
        self.length = label("", "dim")
        for lb in (self.position, self.length):
            lb.setMinimumWidth(QFontMetrics(lb.font()).horizontalAdvance("00:00") + 2)
        lay.addWidget(self.name)
        lay.addWidget(self.position)
        lay.addWidget(self.bar, 1)
        lay.addWidget(self.length)

        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.sync)
        self.bar.sliderPressed.connect(self._on_pressed)
        self.bar.sliderReleased.connect(self._on_released)
        self.bar.valueChanged.connect(self._on_value)
        engine.playing_changed.connect(self.sync)
        library.sounds_changed.connect(self.sync)
        self.sync()

    def set_sound(self, sound_id: str | None) -> None:
        if sound_id != self._sid:
            self._cancel_drag()
            self._sid = sound_id
        self.sync()

    def sync(self, *_) -> None:
        """Show the current state; while the sound plays, called again every REFRESH_MS."""
        sound = self._library.get(self._sid) if self._sid else None
        self._set_name(sound.name if sound is not None else tr("No sound selected"))
        state = self._engine.playback_position(self._sid) if sound is not None else None
        if state is None:
            self._timer.stop()
            self._cancel_drag()
            self.bar.setEnabled(False)
            self.bar.setToolTip(tr("Play this sound to move back and forth in it")
                                if sound is not None else "")
            self.bar.setValue(0)
            self.position.setText(format_position(0))
            self.length.setText(format_duration(self._engine.duration_ms(self._sid))
                                if sound is not None else "")
            return
        pos, length = state
        if not self.bar.isEnabled():
            self.bar.setEnabled(True)
            self.bar.setToolTip(tr("Click or drag to move back and forth in the sound"))
        self.length.setText(format_duration(length))
        if QApplication.activeModalWidget() is not None:
            self._cancel_drag()             # a dialog opened mid-drag swallows the release
        if self._drag_sid is None:
            self.bar.setMaximum(max(1, length))
            self.bar.setValue(pos)
            self.position.setText(format_position(pos))
        if self.isVisible() and not self._timer.isActive():
            self._timer.start()

    def showEvent(self, e):
        super().showEvent(e)
        self.sync()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._cancel_drag()
        self._timer.stop()

    # --- internals
    def _set_name(self, text: str) -> None:
        shown = QFontMetrics(self.name.font()).elidedText(text, Qt.ElideRight, NAME_MAX_WIDTH)
        if shown != self.name.text():
            self.name.setText(shown)
            self.name.setToolTip(html.escape(text) if shown != text else "")

    def _cancel_drag(self) -> None:
        if self._drag_sid is not None:
            self._drag_sid = None           # first: setSliderDown emits sliderReleased
            self.bar.setSliderDown(False)

    def _on_pressed(self) -> None:
        self._drag_sid = self._sid
        self.position.setText(format_position(self.bar.value()))

    def _on_value(self, value: int) -> None:
        if self._drag_sid is not None:
            self.position.setText(format_position(value))

    def _on_released(self) -> None:
        sid, self._drag_sid = self._drag_sid, None
        if sid is not None:
            self._engine.seek(sid, self.bar.value())
            self.sync()
