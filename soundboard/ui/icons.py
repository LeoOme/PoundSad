"""Icon rendering.

- Sound icons: the user's image (center-cropped, rounded) or a colored tile with the first letter
  of the sound name. Cached per size / device pixel ratio.
- UI symbols (grid, list, play, stop, headphones, mic, ...) drawn with QPainter, so they look the
  same regardless of the icon theme.
"""
from __future__ import annotations

import hashlib
import math
import os
from collections import OrderedDict

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QIconEngine,
    QImage,
    QImageReader,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)

from . import theme


# --- Letter tiles -------------------------------------------------------------

def tile_color(key: str) -> QColor:
    """Deterministic palette color for a sound (stable across runs)."""
    digest = hashlib.md5((key or "").encode("utf-8")).digest()
    return QColor(theme.TILE_PALETTE[int.from_bytes(digest[:4], "big") % len(theme.TILE_PALETTE)])


def sound_letter(name: str) -> str:
    for ch in (name or "").strip():
        if ch.isalnum():
            return ch.upper()
    return "#"


def _rounded_path(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


def _load_cover_image(path: str, side_px: int) -> QImage | None:
    """Load an image and center-crop/scale it to a square of side_px."""
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    if not reader.canRead():
        return None
    src_size = reader.size()
    if src_size.isValid() and path.lower().endswith((".svg", ".svgz")):
        reader.setScaledSize(src_size.scaled(side_px, side_px, Qt.KeepAspectRatioByExpanding))
    img = reader.read()
    if img.isNull():
        return None
    img = img.scaled(side_px, side_px, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = (img.width() - side_px) // 2
    y = (img.height() - side_px) // 2
    return img.copy(x, y, side_px, side_px)


def paint_letter_tile(p: QPainter, rect: QRectF, letter: str, color: QColor, radius: float) -> None:
    grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    grad.setColorAt(0.0, color.lighter(118))
    grad.setColorAt(1.0, color.darker(112))
    p.fillPath(_rounded_path(rect, radius), QBrush(grad))
    font = QFont(p.font())
    font.setWeight(QFont.DemiBold)
    font.setPixelSize(max(8, int(rect.height() * 0.46)))
    p.setFont(font)
    p.setPen(QColor(255, 255, 255, 240))
    p.drawText(rect, Qt.AlignCenter, letter)


class SoundIconCache:
    """LRU cache of rendered sound icons."""

    def __init__(self, max_entries: int = 800):
        self._cache: OrderedDict[tuple, QPixmap] = OrderedDict()
        self._max = max_entries

    def clear(self) -> None:
        self._cache.clear()

    def pixmap(self, sound_id: str, name: str, icon_path: str | None, size: int,
               radius: float, dpr: float = 1.0) -> QPixmap:
        mtime = None
        if icon_path:
            try:
                mtime = os.path.getmtime(icon_path)
            except OSError:
                mtime = -1
        key = (sound_id, name, icon_path, mtime, size, radius, round(dpr, 2))
        pm = self._cache.get(key)
        if pm is not None:
            self._cache.move_to_end(key)
            return pm
        pm = render_sound_icon(sound_id, name, icon_path, size, radius, dpr)
        self._cache[key] = pm
        if len(self._cache) > self._max:
            self._cache.popitem(last=False)
        return pm


def render_sound_icon(sound_id: str, name: str, icon_path: str | None, size: int,
                      radius: float, dpr: float = 1.0) -> QPixmap:
    side = max(1, int(round(size * dpr)))
    pm = QPixmap(side, side)
    pm.fill(Qt.transparent)
    pm.setDevicePixelRatio(dpr)
    p = QPainter(pm)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
    rect = QRectF(0, 0, size, size)
    img = _load_cover_image(icon_path, side) if icon_path and os.path.exists(icon_path) else None
    if img is not None:
        img.setDevicePixelRatio(dpr)
        p.setClipPath(_rounded_path(rect, radius))
        p.drawImage(rect, img)
        p.setClipping(False)
        # hairline to separate images with dark edges from the background
        p.setPen(QPen(QColor(255, 255, 255, 22), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
    else:
        paint_letter_tile(p, rect, sound_letter(name), tile_color(sound_id or name), radius)
    p.end()
    return pm


def image_preview(path: str | None, size: int, radius: float, fallback_name: str = "",
                  fallback_key: str = "", dpr: float = 1.0) -> QPixmap:
    """Preview for the edit dialog (uncached)."""
    return render_sound_icon(fallback_key or fallback_name, fallback_name, path, size, radius, dpr)


# --- Symbols ----------------------------------------------------------------

def _pen(color: QColor, width: float) -> QPen:
    pen = QPen(color, width)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    return pen


def draw_symbol(p: QPainter, name: str, rect: QRectF, color: QColor) -> None:
    """Draw a symbol designed on a 24x24 grid into rect."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    s = min(rect.width(), rect.height()) / 24.0
    p.translate(rect.center().x() - 12 * s, rect.center().y() - 12 * s)
    p.scale(s, s)
    stroke = _pen(color, 1.9)
    p.setPen(stroke)
    p.setBrush(Qt.NoBrush)

    if name == "grid":
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        for x, y in ((4, 4), (13, 4), (4, 13), (13, 13)):
            p.drawRoundedRect(QRectF(x, y, 7, 7), 1.8, 1.8)
    elif name == "list":
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        for y in (5.5, 11, 16.5):
            p.drawEllipse(QPointF(5, y + 1), 1.6, 1.6)
            p.drawRoundedRect(QRectF(9, y, 11, 2.2), 1.1, 1.1)
    elif name == "plus":
        p.setPen(_pen(color, 2.2))
        p.drawLine(QPointF(12, 5), QPointF(12, 19))
        p.drawLine(QPointF(5, 12), QPointF(19, 12))
    elif name == "stop":
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(6.5, 6.5, 11, 11), 2.2, 2.2)
    elif name == "pause":
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        for x in (7.0, 13.5):
            p.drawRoundedRect(QRectF(x, 6, 3.5, 12), 1.2, 1.2)
    elif name == "play":
        p.setPen(_pen(color, 1.2))
        p.setBrush(color)
        path = QPainterPath()
        path.moveTo(8.5, 6)
        path.lineTo(18.5, 12)
        path.lineTo(8.5, 18)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "fastforward":
        p.setPen(_pen(color, 1.2))
        p.setBrush(color)
        for x in (4.0, 12.0):
            path = QPainterPath()
            path.moveTo(x, 7)
            path.lineTo(x + 8, 12)
            path.lineTo(x, 17)
            path.closeSubpath()
            p.drawPath(path)
    elif name == "search":
        p.setPen(_pen(color, 2.0))
        p.drawEllipse(QPointF(10.5, 10.5), 5.5, 5.5)
        p.drawLine(QPointF(14.6, 14.6), QPointF(19, 19))
    elif name == "headphones":
        p.setPen(_pen(color, 1.9))
        path = QPainterPath()
        path.moveTo(4.5, 15)
        path.lineTo(4.5, 12)
        path.arcTo(QRectF(4.5, 4.5, 15, 15), 180, -180)
        path.lineTo(19.5, 15)
        p.drawPath(path)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(3.8, 13.5, 4.4, 6.5), 1.6, 1.6)
        p.drawRoundedRect(QRectF(15.8, 13.5, 4.4, 6.5), 1.6, 1.6)
    elif name == "mic":
        p.setPen(_pen(color, 1.9))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(9, 3.5, 6, 11), 3, 3)
        path = QPainterPath()
        path.moveTo(6, 11)
        path.arcTo(QRectF(6, 5, 12, 12), 180, 180)
        p.drawPath(path)
        p.drawLine(QPointF(12, 17), QPointF(12, 20.5))
        p.drawLine(QPointF(9, 20.5), QPointF(15, 20.5))
    elif name == "chevron-down":
        p.setPen(_pen(color, 2.0))
        p.drawPolyline([QPointF(7, 10), QPointF(12, 15), QPointF(17, 10)])
    elif name == "music":
        p.setPen(_pen(color, 1.9))
        p.drawLine(QPointF(9, 17), QPointF(9, 5.5))
        p.drawLine(QPointF(9, 5.5), QPointF(19, 3.8))
        p.drawLine(QPointF(19, 3.8), QPointF(19, 15))
        p.setBrush(color)
        p.drawEllipse(QPointF(6.8, 17.2), 2.6, 2.1)
        p.drawEllipse(QPointF(16.8, 15.2), 2.6, 2.1)
    elif name == "image":
        p.setPen(_pen(color, 1.8))
        p.drawRoundedRect(QRectF(3.5, 5, 17, 14), 2.5, 2.5)
        p.drawPolyline([QPointF(4, 17), QPointF(9.5, 11.5), QPointF(13.5, 15.5),
                        QPointF(16, 13), QPointF(20, 17)])
        p.setBrush(color)
        p.drawEllipse(QPointF(15.5, 9.3), 1.4, 1.4)
    elif name == "trash":
        p.setPen(_pen(color, 1.8))
        p.drawLine(QPointF(4.5, 7), QPointF(19.5, 7))
        p.drawPolyline([QPointF(9.5, 7), QPointF(10, 4.5), QPointF(14, 4.5), QPointF(14.5, 7)])
        path = QPainterPath()
        path.moveTo(6.5, 7)
        path.lineTo(7.5, 19.5)
        path.lineTo(16.5, 19.5)
        path.lineTo(17.5, 7)
        p.drawPath(path)
    elif name == "edit":
        p.setPen(_pen(color, 1.8))
        path = QPainterPath()
        path.moveTo(5, 19)
        path.lineTo(5.6, 15.2)
        path.lineTo(15.5, 5.3)
        path.lineTo(18.7, 8.5)
        path.lineTo(8.8, 18.4)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(13.3, 7.5), QPointF(16.5, 10.7))
    elif name == "close":
        p.setPen(_pen(color, 2.0))
        p.drawLine(QPointF(7, 7), QPointF(17, 17))
        p.drawLine(QPointF(17, 7), QPointF(7, 17))
    elif name == "folder":
        p.setPen(_pen(color, 1.8))
        path = QPainterPath()
        path.moveTo(3.5, 18)
        path.lineTo(3.5, 6.5)
        path.lineTo(9, 6.5)
        path.lineTo(11, 8.5)
        path.lineTo(20.5, 8.5)
        path.lineTo(20.5, 18)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "warning":
        p.setPen(_pen(color, 1.8))
        path = QPainterPath()
        path.moveTo(12, 4)
        path.lineTo(21, 19.5)
        path.lineTo(3, 19.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(12, 10), QPointF(12, 14))
        p.setBrush(color)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(12, 17), 1.1, 1.1)
    elif name == "logo":
        # four rounded squares in the accent gradient (app mark)
        grad = QLinearGradient(QPointF(2, 2), QPointF(22, 22))
        grad.setColorAt(0.0, QColor(theme.ACCENT))
        grad.setColorAt(1.0, QColor(theme.ACCENT_2))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(grad))
        for x, y in ((2, 2), (13, 2), (2, 13), (13, 13)):
            p.drawRoundedRect(QRectF(x, y, 9, 9), 2.8, 2.8)
    elif name == "gear":
        p.setPen(_pen(color, 1.8))
        path = QPainterPath()
        teeth = 8
        for i in range(teeth * 2):
            ang = math.pi * 2 * i / (teeth * 2) - math.pi / 2
            r_out = 9.2 if i % 2 == 0 else 7.2
            for da in (-0.17, 0.17):
                x = 12 + r_out * math.cos(ang + da)
                y = 12 + r_out * math.sin(ang + da)
                if path.elementCount() == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
        path.closeSubpath()
        p.drawPath(path)
        p.drawEllipse(QPointF(12, 12), 2.8, 2.8)
    elif name == "speaker":
        p.setPen(_pen(color, 1.8))
        path = QPainterPath()
        path.moveTo(4, 9.5)
        path.lineTo(7.5, 9.5)
        path.lineTo(12, 5.5)
        path.lineTo(12, 18.5)
        path.lineTo(7.5, 14.5)
        path.lineTo(4, 14.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawArc(QRectF(10.5, 8.5, 7, 7), -55 * 16, 110 * 16)
        p.drawArc(QRectF(10, 5, 11, 14), -55 * 16, 110 * 16)
    elif name == "ear":
        p.setPen(_pen(color, 1.8))
        path = QPainterPath()
        path.moveTo(7, 9.5)
        path.cubicTo(7, 5.5, 10, 3.5, 12.5, 3.5)
        path.cubicTo(15.8, 3.5, 18, 6, 18, 9.2)
        path.cubicTo(18, 12.5, 15, 13.5, 14.5, 16)
        path.cubicTo(14, 19, 12.5, 20.5, 10.5, 20.5)
        path.cubicTo(9, 20.5, 8, 19.6, 7.6, 18.4)
        p.drawPath(path)
        path2 = QPainterPath()
        path2.moveTo(10, 9.8)
        path2.cubicTo(10, 7.8, 11.3, 6.8, 12.6, 6.8)
        path2.cubicTo(14, 6.8, 15.2, 8, 15.2, 9.4)
        path2.cubicTo(15.2, 11, 13.6, 11.5, 13, 12.6)
        p.drawPath(path2)
    elif name == "loop":
        p.setPen(_pen(color, 1.8))
        p.drawArc(QRectF(4.5, 6, 15, 12), 30 * 16, 300 * 16)
        p.drawPolyline([QPointF(19.5, 5.5), QPointF(18.8, 9.4), QPointF(15, 8.4)])
    elif name == "restart":
        p.setPen(_pen(color, 1.8))
        p.drawArc(QRectF(4.5, 4.5, 15, 15), 100 * 16, 290 * 16)
        p.drawPolyline([QPointF(6.2, 3.8), QPointF(10.6, 4.6), QPointF(9, 8.6)])
        p.setBrush(color)
        p.setPen(_pen(color, 1.0))
        tri = QPainterPath()
        tri.moveTo(10.6, 9.2)
        tri.lineTo(15, 12)
        tri.lineTo(10.6, 14.8)
        tri.closeSubpath()
        p.drawPath(tri)
    elif name == "overlap":
        p.setPen(_pen(color, 1.6))
        p.setBrush(Qt.NoBrush)
        for dx, fill in ((0, False), (5.5, True)):
            tri = QPainterPath()
            tri.moveTo(4.5 + dx, 6.5)
            tri.lineTo(13.5 + dx, 12)
            tri.lineTo(4.5 + dx, 17.5)
            tri.closeSubpath()
            p.setBrush(color if fill else Qt.NoBrush)
            p.drawPath(tri)
    elif name == "playstop":
        p.setPen(_pen(color, 1.2))
        p.setBrush(color)
        tri = QPainterPath()
        tri.moveTo(3.8, 7)
        tri.lineTo(11.2, 12)
        tri.lineTo(3.8, 17)
        tri.closeSubpath()
        p.drawPath(tri)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(13.2, 7.5, 2.8, 9), 1.2, 1.2)
        p.drawRoundedRect(QRectF(17.6, 7.5, 2.8, 9), 1.2, 1.2)
    elif name == "auto":
        # "follow the global setting": globe-like circle with an A
        p.setPen(_pen(color, 1.8))
        p.drawEllipse(QPointF(12, 12), 8.2, 8.2)
        p.drawPolyline([QPointF(8.6, 16), QPointF(12, 7.6), QPointF(15.4, 16)])
        p.drawLine(QPointF(9.9, 12.9), QPointF(14.1, 12.9))
    elif name == "panel":
        p.setPen(_pen(color, 1.8))
        p.drawRoundedRect(QRectF(3.5, 5, 17, 14), 2.6, 2.6)
        p.drawLine(QPointF(14.5, 5.5), QPointF(14.5, 18.5))
    elif name == "keyboard":
        p.setPen(_pen(color, 1.8))
        p.drawRoundedRect(QRectF(2.8, 6, 18.4, 12.5), 2.6, 2.6)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        for y in (8.9, 11.9):
            for x in (6.4, 9.6, 12.8, 16.0):
                p.drawRoundedRect(QRectF(x - 0.95, y - 0.95, 1.9, 1.9), 0.5, 0.5)
        p.drawRoundedRect(QRectF(7.6, 14.6, 8.8, 1.8), 0.9, 0.9)
    elif name == "sounds":
        p.setPen(_pen(color, 1.9))
        for x, h in ((5, 6), (9.5, 12), (14, 16), (18.5, 9)):
            p.drawLine(QPointF(x, 12 - h / 2), QPointF(x, 12 + h / 2))
    elif name == "sliders":
        p.setPen(_pen(color, 1.8))
        for y, kx in ((7, 15), (12, 8.5), (17, 13)):
            p.drawLine(QPointF(4, y), QPointF(20, y))
        p.setBrush(QColor(theme.CHROME))
        for y, kx in ((7, 15), (12, 8.5), (17, 13)):
            p.drawEllipse(QPointF(kx, y), 2.3, 2.3)
    elif name == "scissors":
        # audio editor: two finger rings, blades crossing towards the top
        p.setPen(_pen(color, 1.8))
        p.drawEllipse(QPointF(7, 17.2), 2.9, 2.9)
        p.drawEllipse(QPointF(17, 17.2), 2.9, 2.9)
        p.drawLine(QPointF(8.9, 15), QPointF(17.2, 3.8))
        p.drawLine(QPointF(15.1, 15), QPointF(6.8, 3.8))
        p.setBrush(color)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(12, 11.2), 1.1, 1.1)
    p.restore()


class _SymbolEngine(QIconEngine):
    def __init__(self, name: str, color: QColor, active: QColor | None = None):
        super().__init__()
        self._name = name
        self._color = QColor(color)
        self._active = QColor(active) if active is not None else None

    def _color_for(self, mode, state) -> QColor:
        if mode == QIcon.Disabled:
            return QColor(theme.TEXT_FAINT)
        if self._active is not None and (mode == QIcon.Active or state == QIcon.On):
            return self._active
        return self._color

    def paint(self, painter, rect, mode, state):
        draw_symbol(painter, self._name, QRectF(rect), self._color_for(mode, state))

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        w = max(1, int(round(size.width() * scale)))
        h = max(1, int(round(size.height() * scale)))
        pm = QPixmap(w, h)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        draw_symbol(p, self._name, QRectF(0, 0, w, h), self._color_for(mode, state))
        p.end()
        pm.setDevicePixelRatio(scale)
        return pm

    def clone(self):
        return _SymbolEngine(self._name, self._color, self._active)


def symbol_icon(name: str, color: str | QColor = theme.TEXT, active: str | QColor | None = None) -> QIcon:
    """Resolution-independent QIcon for a symbol. `active` = color when checked/hovered."""
    return QIcon(_SymbolEngine(name, QColor(color), QColor(active) if active is not None else None))


def symbol_pixmap(name: str, size: int, color: str | QColor = theme.TEXT, dpr: float = 1.0) -> QPixmap:
    side = max(1, int(round(size * dpr)))
    pm = QPixmap(side, side)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    draw_symbol(p, name, QRectF(0, 0, side, side), QColor(color))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm
