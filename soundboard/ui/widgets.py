"""Small custom widgets: toggle switch, segmented control, status label, round icon toggles, ..."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSlider,
    QToolButton,
    QWidget,
)

from . import theme
from .icons import draw_symbol, symbol_icon


class ToggleSwitch(QAbstractButton):
    """Pill-shaped on/off switch with an optional label on its right."""

    TRACK_W = 34
    TRACK_H = 18

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setText(text)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._pos = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._animate)

    def _on_anim(self, v):
        self._pos = float(v)
        self.update()

    def _animate(self, on: bool):
        self._anim.stop()
        if not self.isVisible():
            self._pos = 1.0 if on else 0.0
            self.update()
            return
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def setChecked(self, on: bool) -> None:  # noqa: N802 - Qt API
        super().setChecked(on)
        self._anim.stop()
        self._pos = 1.0 if on else 0.0
        self.update()

    def sizeHint(self):
        fm = QFontMetrics(self.font())
        w = self.TRACK_W + (8 + fm.horizontalAdvance(self.text()) if self.text() else 0)
        return QSize(w + 2, max(self.TRACK_H + 4, fm.height() + 4))

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.height()
        track = QRectF(1, (h - self.TRACK_H) / 2, self.TRACK_W, self.TRACK_H)
        off = QColor(theme.SURFACE_4)
        on = QColor(theme.ACCENT)
        t = self._pos
        col = QColor(
            int(off.red() + (on.red() - off.red()) * t),
            int(off.green() + (on.green() - off.green()) * t),
            int(off.blue() + (on.blue() - off.blue()) * t),
        )
        if not self.isEnabled():
            col.setAlphaF(0.5)
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(track, self.TRACK_H / 2, self.TRACK_H / 2)
        r = self.TRACK_H / 2 - 2.5
        cx = track.left() + 2.5 + r + t * (track.width() - 5 - 2 * r)
        p.setBrush(QColor("#FFFFFF") if self.isEnabled() else QColor(theme.TEXT_FAINT))
        p.drawEllipse(QPointF(cx, track.center().y()), r, r)
        if self.text():
            p.setPen(QColor(theme.TEXT if self.isEnabled() else theme.TEXT_FAINT))
            p.setFont(self.font())
            p.drawText(QRectF(track.right() + 8, 0, self.width() - track.right() - 8, h),
                       Qt.AlignVCenter | Qt.AlignLeft, self.text())


class Segmented(QWidget):
    """Compact segmented control. options = [(value, label, tooltip), ...]."""

    valueChanged = Signal(str)

    def __init__(self, options, parent=None, large: bool = False):
        super().__init__(parent)
        self.setObjectName("segmented")
        self.setProperty("large", "true" if large else "false")
        self.setAttribute(Qt.WA_StyledBackground, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QToolButton] = {}
        for value, label, tip in options:
            b = QToolButton(self)
            b.setObjectName("segment")
            b.setText(label)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolButtonStyle(Qt.ToolButtonTextOnly)
            self._group.addButton(b)
            self._buttons[value] = b
            lay.addWidget(b)
            b.clicked.connect(lambda _=False, v=value: self.valueChanged.emit(v))
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def value(self) -> str | None:
        for v, b in self._buttons.items():
            if b.isChecked():
                return v
        return None

    def set_value(self, value: str) -> None:
        b = self._buttons.get(value)
        if b is not None and not b.isChecked():
            b.setChecked(True)

    def button(self, value: str) -> QToolButton | None:
        return self._buttons.get(value)


class StatusLabel(QWidget):
    """Colored dot + elided text. Shrinks down to the dot only."""

    LEVEL_COLORS = {
        "ok": theme.SUCCESS,
        "idle": theme.TEXT_FAINT,
        "warn": theme.WARNING,
        "error": theme.DANGER,
        "off": None,
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self._level = "off"
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def set_status(self, text: str, level: str = "idle", tooltip: str | None = None) -> None:
        self._text, self._level = text, level
        self.setToolTip(tooltip if tooltip is not None else text)
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return self._text

    def level(self) -> str:
        return self._level

    def _font(self) -> QFont:
        f = QFont(self.font())
        f.setPointSizeF(max(7.5, f.pointSizeF() * 0.92))
        return f

    def sizeHint(self):
        fm = QFontMetrics(self._font())
        return QSize(16 + fm.horizontalAdvance(self._text) + 2, max(18, fm.height() + 2))

    def minimumSizeHint(self):
        return QSize(16, 18)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        color = self.LEVEL_COLORS.get(self._level)
        x = 0.0
        if color:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(5, self.height() / 2), 3.5, 3.5)
            x = 14
        f = self._font()
        p.setFont(f)
        fm = QFontMetrics(f)
        avail = int(self.width() - x)
        if avail > 24:
            text_color = QColor(color) if self._level in ("ok", "warn", "error") else QColor(theme.TEXT_DIM)
            if self._level == "ok":
                text_color = QColor(theme.TEXT_DIM)
            p.setPen(text_color)
            p.drawText(QRectF(x, 0, avail, self.height()), Qt.AlignVCenter | Qt.AlignLeft,
                       fm.elidedText(self._text, Qt.ElideRight, avail))


class RoundToggle(QAbstractButton):
    """Round checkable icon button; checked = filled with the accent."""

    def __init__(self, symbol: str, tooltip: str = "", size: int = 42, parent=None):
        super().__init__(parent)
        self._symbol = symbol
        self._size = size
        self.setCheckable(True)
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WA_Hover, True)

    def sizeHint(self):
        return QSize(self._size, self._size)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        hover = self.underMouse()
        if self.isChecked():
            if hover:
                bg = QColor(theme.ACCENT_HOVER)
            else:
                bg = QColor(theme.ACCENT)
            fg = QColor(theme.ACCENT_TEXT)
        else:
            bg = QColor(theme.SURFACE_4 if hover else theme.SURFACE_3)
            fg = QColor(theme.TEXT if hover else theme.TEXT_DIM)
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawEllipse(r)
        inset = r.width() * 0.25
        draw_symbol(p, self._symbol, r.adjusted(inset, inset, -inset, -inset), fg)


class DropButton(QToolButton):
    """Chip-like button: [symbol] text  v ; opens its menu on click."""

    def __init__(self, text: str = "", symbol: str | None = None, max_text_width: int = 180, parent=None):
        super().__init__(parent)
        self._symbol = symbol
        self._max_text = max_text_width
        self.setText(text)
        self.setPopupMode(QToolButton.InstantPopup)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def _font(self) -> QFont:
        f = QFont(self.font())
        f.setPointSizeF(max(7.5, f.pointSizeF() * 0.92))
        return f

    def sizeHint(self):
        fm = QFontMetrics(self._font())
        tw = min(self._max_text, fm.horizontalAdvance(self.text()))
        w = 10 + (20 if self._symbol else 0) + (tw + 6 if tw else 0) + 12 + 8
        return QSize(w, 26)

    def minimumSizeHint(self):
        if not self.text():
            return self.sizeHint()
        return QSize(10 + (20 if self._symbol else 0) + 40 + 26, 26)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        hover = self.underMouse() or self.isDown()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.SURFACE_3 if hover else theme.SURFACE_2))
        p.drawRoundedRect(r, 7, 7)
        fg = QColor(theme.TEXT if (hover and self.isEnabled()) else theme.TEXT_DIM)
        if not self.isEnabled():
            fg = QColor(theme.TEXT_FAINT)
        x = 9.0
        if self._symbol:
            draw_symbol(p, self._symbol, QRectF(x - 1, (self.height() - 16) / 2, 16, 16), fg)
            x += 20
        chevron = QRectF(self.width() - 20, (self.height() - 14) / 2, 14, 14)
        draw_symbol(p, "chevron-down", chevron, QColor(theme.TEXT_FAINT))
        f = self._font()
        p.setFont(f)
        p.setPen(fg)
        avail = int(chevron.left() - 4 - x)
        p.drawText(QRectF(x, 0, avail, self.height()), Qt.AlignVCenter | Qt.AlignLeft,
                   QFontMetrics(f).elidedText(self.text(), Qt.ElideRight, avail))


class NavButton(QToolButton):
    """Icon-only sidebar navigation button."""

    def __init__(self, symbol: str, tooltip: str, parent=None):
        super().__init__(parent)
        self.setObjectName("navButton")
        self.setIcon(symbol_icon(symbol, theme.TEXT_DIM, active=theme.ACCENT_TEXT))
        self.setIconSize(QSize(22, 22))
        self.setToolTip(tooltip)
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFixedSize(42, 42)
        self.setCursor(Qt.PointingHandCursor)


class IconToolButton(QToolButton):
    """Flat icon button for toolbars (view toggles, panel toggle, ...)."""

    def __init__(self, symbol: str, tooltip: str, checkable: bool = False, size: int = 34, parent=None):
        super().__init__(parent)
        self.setIcon(symbol_icon(symbol, theme.TEXT_DIM, active=theme.ACCENT))
        self.setIconSize(QSize(20, 20))
        self.setToolTip(tooltip)
        self.setCheckable(checkable)
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)


class VolumeSlider(QSlider):
    """0..100 horizontal slider with mouse-wheel steps of 5 and click-to-position."""

    def __init__(self, parent=None, min_width: int = 70, max_width: int | None = None):
        super().__init__(Qt.Horizontal, parent)
        self.setRange(0, 100)
        self.setSingleStep(5)
        self.setPageStep(10)
        self.setMinimumWidth(min_width)
        if max_width:
            self.setMaximumWidth(max_width)
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            handle = 14
            x = e.position().x()
            span = max(1, self.width() - handle)
            val = round((x - handle / 2) / span * 100)
            self.setValue(max(0, min(100, val)))
            self.setSliderDown(True)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.isSliderDown():
            handle = 14
            span = max(1, self.width() - handle)
            val = round((e.position().x() - handle / 2) / span * 100)
            self.setValue(max(0, min(100, val)))
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.isSliderDown():
            self.setSliderDown(False)
            e.accept()
            return
        super().mouseReleaseEvent(e)


def hline(parent=None) -> QWidget:
    from PySide6.QtWidgets import QFrame
    f = QFrame(parent)
    f.setObjectName("hline")
    f.setFrameShape(QFrame.NoFrame)
    return f


def vline(parent=None) -> QWidget:
    from PySide6.QtWidgets import QFrame
    f = QFrame(parent)
    f.setObjectName("vline")
    f.setFrameShape(QFrame.NoFrame)
    f.setFixedHeight(22)
    return f


def label(text: str, object_name: str | None = None, parent=None) -> QLabel:
    lb = QLabel(text, parent)
    if object_name:
        lb.setObjectName(object_name)
    return lb
