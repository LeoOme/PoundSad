"""Sound model, filter proxy, delegates and the grid/list views."""
from __future__ import annotations

import math
import time
import unicodedata
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QMimeData,
    QModelIndex,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    QSortFilterProxyModel,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QDrag, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
)

from ..i18n import tr
from . import theme
from .hotkey_edit import hotkey_display, hotkey_parts, keycap_font, keycaps_width, paint_keycaps
from .hotkey_edit import placeholder_text as hotkey_placeholder
from .icons import SoundIconCache, draw_symbol

MIME_SOUND_ID = "application/x-soundboard-sound-id"

IdRole = Qt.UserRole + 1
SoundRole = Qt.UserRole + 2
PlayingRole = Qt.UserRole + 3
DurationRole = Qt.UserRole + 4
PausedRole = Qt.UserRole + 5      # playing, but every voice of it is paused (pause_all)


def fold_text(text: str) -> str:
    """Case- and accent-insensitive form used by search."""
    norm = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in norm if not unicodedata.combining(c)).casefold()


def format_duration(ms: int | None) -> str:
    if ms is None or ms < 0:
        return ""
    total = int(round(ms / 1000.0))
    if ms > 0 and total == 0:
        return "0:01"
    return f"{total // 60}:{total % 60:02d}"


# --- Model ------------------------------------------------------------------

def _duration_key(s) -> tuple:
    """What the shown duration depends on: the file, the trim, the speed and an echo tail
    (fades, gain, pitch and the other effects don't change it). Sounds are edited in place, so
    the model keeps these values, not the objects."""
    echo = s.effect == "echo" and s.effect_amount > 0
    return (s.path, s.trim_start_ms, s.trim_end_ms, s.speed, echo)


class SoundModel(QAbstractListModel):
    """Flat list model over library.sounds, plus playing state from the engine."""

    def __init__(self, library, engine, parent=None):
        super().__init__(parent)
        self._library = library
        self._engine = engine
        self._sounds = list(library.sounds)
        self._rows = {s.id: i for i, s in enumerate(self._sounds)}
        try:
            self._playing = set(engine.playing_ids())
        except Exception:
            self._playing = set()
        try:
            self._paused = set(engine.paused_ids())
        except Exception:
            self._paused = set()
        self._durations: dict[str, int] = {}
        self._dur_keys = {s.id: _duration_key(s) for s in self._sounds}
        self._dur_timer = QTimer(self)
        self._dur_timer.setInterval(1500)
        self._dur_timer.timeout.connect(self._poll_durations)
        self._dur_idle_ticks = 0
        library.sounds_changed.connect(self._reload)
        self._poll_durations()

    # Qt API
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._sounds)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._sounds)):
            return None
        s = self._sounds[index.row()]
        if role == Qt.DisplayRole:
            return s.name
        if role == IdRole:
            return s.id
        if role == SoundRole:
            return s
        if role == PlayingRole:
            return s.id in self._playing
        if role == PausedRole:
            return s.id in self._paused and s.id in self._playing
        if role == DurationRole:
            return self._durations.get(s.id)
        if role == Qt.ToolTipRole:
            dur = format_duration(self._durations.get(s.id))
            head = f"{s.name}  ·  {dur}" if dur else s.name
            hk = hotkey_display(getattr(s, "hotkey_play", None))
            if hk:
                head += "\n" + tr("Shortcut: {shortcut}", shortcut=hk)
            return head + "\n" + tr("Double-click to play")
        return None

    def flags(self, index):
        base = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled | Qt.ItemIsDropEnabled
        return base if index.isValid() else Qt.ItemIsDropEnabled

    def mimeTypes(self):
        return [MIME_SOUND_ID, "text/uri-list"]

    def mimeData(self, indexes):
        md = QMimeData()
        if indexes:
            md.setData(MIME_SOUND_ID, self._sounds[indexes[0].row()].id.encode())
        return md

    def supportedDragActions(self):
        return Qt.MoveAction

    def supportedDropActions(self):
        return Qt.MoveAction | Qt.CopyAction

    def canDropMimeData(self, data, action, row, column, parent):
        return True

    def dropMimeData(self, data, action, row, column, parent):
        return False  # drops are handled by SoundView

    # helpers
    def sound_at(self, row: int):
        return self._sounds[row] if 0 <= row < len(self._sounds) else None

    def row_of(self, sound_id: str) -> int:
        return self._rows.get(sound_id, -1)

    def sound_count(self) -> int:
        return len(self._sounds)

    def playing_ids(self) -> set[str]:
        return set(self._playing)

    def any_playing(self) -> bool:
        return bool(self._playing)

    def animating_ids(self) -> set[str]:
        """Playing sounds that are not paused (their equalizer moves)."""
        return self._playing - self._paused

    def any_animating(self) -> bool:
        return bool(self.animating_ids())

    def set_paused_ids(self, ids) -> None:
        ids = set(ids)
        changed, self._paused = self._paused ^ ids, ids
        for sid in changed:
            row = self._rows.get(sid, -1)
            if row >= 0:
                idx = self.index(row)
                self.dataChanged.emit(idx, idx, [PausedRole])

    def set_playing(self, sound_id: str, playing: bool) -> None:
        if playing:
            self._playing.add(sound_id)
        else:
            self._playing.discard(sound_id)
        row = self._rows.get(sound_id, -1)
        if row >= 0:
            idx = self.index(row)
            self.dataChanged.emit(idx, idx, [PlayingRole])
        if playing and sound_id not in self._durations:
            self._dur_idle_ticks = 0
            if not self._dur_timer.isActive():
                self._dur_timer.start()

    def _reload(self) -> None:
        new = list(self._library.sounds)
        if [s.id for s in new] == [s.id for s in self._sounds]:
            self._sounds = new
            if new:
                self.dataChanged.emit(self.index(0), self.index(len(new) - 1))
        else:
            self.beginResetModel()
            self._sounds = new
            self._rows = {s.id: i for i, s in enumerate(new)}
            self._playing &= set(self._rows)
            self.endResetModel()
        # paths may have changed: forget durations of sounds that are gone or edited
        keys = {s.id: _duration_key(s) for s in new}
        self._durations = {k: v for k, v in self._durations.items()
                           if k in keys and keys[k] == self._dur_keys.get(k)}
        self._dur_keys = keys
        self._dur_idle_ticks = 0
        self._poll_durations()

    def invalidate_duration(self, sound_id: str) -> None:
        self._durations.pop(sound_id, None)
        self._dur_idle_ticks = 0
        if not self._dur_timer.isActive():
            self._dur_timer.start()

    def _poll_durations(self) -> None:
        changed = False
        missing = 0
        for row, s in enumerate(self._sounds):
            if s.id in self._durations:
                continue
            try:
                ms = self._engine.duration_ms(s.id)
            except Exception:
                ms = None
            if ms is None:
                missing += 1
                continue
            self._durations[s.id] = int(ms)
            idx = self.index(row)
            self.dataChanged.emit(idx, idx, [DurationRole, Qt.ToolTipRole])
            changed = True
        self._dur_idle_ticks = 0 if changed else self._dur_idle_ticks + 1
        if missing and self._dur_idle_ticks < 40:
            if not self._dur_timer.isActive():
                self._dur_timer.start()
        else:
            self._dur_timer.stop()


class SoundFilterProxy(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._needle = ""

    def set_query(self, text: str) -> None:
        needle = fold_text(text.strip())
        if needle == self._needle:
            return
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self._needle = needle
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:  # pragma: no cover - older Qt
            self._needle = needle
            self.invalidateFilter()

    def query(self) -> str:
        return self._needle

    def filterAcceptsRow(self, source_row, source_parent):
        if not self._needle:
            return True
        idx = self.sourceModel().index(source_row, 0, source_parent)
        return self._needle in fold_text(idx.data(Qt.DisplayRole) or "")


# --- Painting helpers ---------------------------------------------------------

def _eq_bars(p: QPainter, rect: QRectF, phase: float, color: QColor, bars: int = 3) -> None:
    """Small animated equalizer indicator."""
    gap = rect.width() / (bars * 2.2)
    bw = (rect.width() - gap * (bars - 1)) / bars
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    for i in range(bars):
        k = 0.30 + 0.70 * abs(math.sin(phase * (5.2 + i * 1.7) + i * 1.3))
        h = max(bw, rect.height() * k)
        x = rect.left() + i * (bw + gap)
        p.drawRoundedRect(QRectF(x, rect.bottom() - h, bw, h), bw / 2, bw / 2)


def _pause_mark(p: QPainter, rect: QRectF, color: QColor) -> None:
    """Static pause symbol in place of the equalizer of a paused sound."""
    side = min(rect.width(), rect.height()) * 2     # the symbol's bars are half its grid
    draw_symbol(p, "pause", QRectF(rect.center().x() - side / 2, rect.center().y() - side / 2,
                                   side, side), color)


def _rounded(rect: QRectF, r: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, r, r)
    return path


# --- Delegates ----------------------------------------------------------------

class GridDelegate(QStyledItemDelegate):
    ICON = 92
    ICON_RADIUS = 11
    TILE_W = 120            # hover/selection area width
    TOP = 10
    NAME_H = 18
    SUB_H = 16
    TILE_H = TOP + ICON + 8 + NAME_H + SUB_H + 8   # 152
    MIN_CELL_W = 132
    CELL_H = TILE_H + 8

    def __init__(self, view: "SoundView", icons: SoundIconCache):
        super().__init__(view)
        self._view = view
        self._icons = icons

    def sizeHint(self, option, index):
        return self._view.cell_size()

    def tile_rect(self, cell: QRect) -> QRectF:
        w = min(cell.width() - 8, self.TILE_W)
        x = cell.left() + (cell.width() - w) / 2.0
        y = cell.top() + (cell.height() - self.TILE_H) / 2.0
        return QRectF(x, y, w, self.TILE_H)

    def card_rect(self, cell: QRect) -> QRectF:  # used by the drop indicator
        return self.tile_rect(cell)

    def icon_rect(self, cell: QRect, lift: float = 0.0) -> QRectF:
        t = self.tile_rect(cell)
        return QRectF(t.center().x() - self.ICON / 2.0, t.top() + self.TOP - lift, self.ICON, self.ICON)

    def secondary_text(self, index) -> tuple[str, bool]:
        """(text, is_placeholder): the play hotkey, or the "add a hotkey" placeholder."""
        sound = index.data(SoundRole)
        hk = hotkey_display(getattr(sound, "hotkey_play", None)) if sound is not None else ""
        return (hk, False) if hk else (hotkey_placeholder(), True)

    @staticmethod
    def sub_font(base: QFont) -> QFont:
        small = QFont(base)
        small.setPointSizeF(max(7.0, base.pointSizeF() * 0.85))
        small.setWeight(QFont.DemiBold)
        return small

    def sub_rect(self, cell: QRect) -> QRectF:
        tile = self.tile_rect(cell)
        y = tile.top() + self.TOP + self.ICON + 8 + self.NAME_H
        return QRectF(tile.left() + 4, y, tile.width() - 8, self.SUB_H)

    def hotkey_hit_rect(self, cell: QRect, index, font: QFont) -> QRectF:
        """Clickable area of the hotkey line (the text plus a little padding)."""
        sub = self.sub_rect(cell)
        text, _ = self.secondary_text(index)
        w = min(sub.width(), QFontMetrics(self.sub_font(font)).horizontalAdvance(text) + 12)
        w = max(w, 44.0)
        return QRectF(sub.center().x() - w / 2, sub.top() - 1, w, sub.height() + 3)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index):
        sound = index.data(SoundRole)
        if sound is None:
            return
        playing = bool(index.data(PlayingRole))
        hover = bool(option.state & QStyle.State_MouseOver)
        selected = bool(option.state & QStyle.State_Selected)
        drop_target = self._view.drop_target_id() == sound.id
        tile = self.tile_rect(option.rect)
        lift = 2.0 if hover else 0.0
        icon_rect = self.icon_rect(option.rect, lift)
        accent = QColor(theme.ACCENT)

        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        p.setPen(Qt.NoPen)
        if hover:
            p.setBrush(QColor(255, 255, 255, 12))
            p.drawRoundedRect(tile, 12, 12)
            # soft shadow under the lifted icon
            for i, a in enumerate((60, 35, 18)):
                p.setBrush(QColor(0, 0, 0, a))
                d = 1 + i * 1.5
                p.drawRoundedRect(icon_rect.translated(0, 3).adjusted(-d, -d + 2, d, d),
                                  self.ICON_RADIUS + d, self.ICON_RADIUS + d)
        if playing:  # accent glow
            for i, a in enumerate((0.30, 0.16, 0.08, 0.04)):
                g = QColor(accent)
                g.setAlphaF(a)
                d = 2 + i * 2.5
                p.setBrush(g)
                p.drawRoundedRect(icon_rect.adjusted(-d, -d, d, d), self.ICON_RADIUS + d, self.ICON_RADIUS + d)

        dpr = self._view.devicePixelRatioF()
        pm = self._icons.pixmap(sound.id, sound.name, sound.icon, self.ICON, self.ICON_RADIUS, dpr)
        p.drawPixmap(icon_rect.topLeft(), pm)
        if hover and not playing:
            p.setBrush(QColor(255, 255, 255, 14))
            p.drawRoundedRect(icon_rect, self.ICON_RADIUS, self.ICON_RADIUS)

        if playing:
            p.setPen(QPen(accent, 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(icon_rect.adjusted(-1, -1, 1, 1), self.ICON_RADIUS + 1, self.ICON_RADIUS + 1)
            pill = QRectF(icon_rect.right() - 33, icon_rect.bottom() - 25, 27, 19)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(8, 10, 12, 190))
            p.drawRoundedRect(pill, 7, 7)
            if index.data(PausedRole):
                _pause_mark(p, pill.adjusted(8, 5, -8, -5), accent)
            else:
                _eq_bars(p, pill.adjusted(8, 5, -8, -5), self._view.anim_phase(), accent)

        if selected or drop_target:
            pen = QPen(accent, 2, Qt.DashLine if drop_target else Qt.SolidLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            ring = icon_rect.adjusted(-5, -5, 5, 5)
            p.drawRoundedRect(ring, self.ICON_RADIUS + 4, self.ICON_RADIUS + 4)

        # name + secondary line
        text_w = int(tile.width() - 8)
        y = tile.top() + self.TOP + self.ICON + 8
        font = QFont(option.font)
        font.setWeight(QFont.Bold)
        p.setFont(font)
        fm = QFontMetrics(font)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(tile.left() + 4, y, text_w, self.NAME_H), Qt.AlignHCenter | Qt.AlignVCenter,
                   fm.elidedText(sound.name, Qt.ElideRight, text_w))
        sub, placeholder = self.secondary_text(index)
        if sub:
            small = self.sub_font(option.font)
            p.setFont(small)
            line_hover = self._view.hotkey_hover_id() == sound.id
            if line_hover:
                hit = self.hotkey_hit_rect(option.rect, index, option.font)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 16))
                p.drawRoundedRect(hit, 5, 5)
                color = QColor(theme.ACCENT)
            elif placeholder:
                color = QColor(theme.TEXT_FAINT)
                color.setAlphaF(0.95 if hover or selected else 0.6)
            else:
                color = QColor(theme.TEXT_DIM)
            p.setPen(color)
            p.drawText(self.sub_rect(option.rect), Qt.AlignHCenter | Qt.AlignVCenter,
                       QFontMetrics(small).elidedText(sub, Qt.ElideRight, text_w))
        p.restore()

    def paint_drag_pixmap(self, index, dpr: float) -> QPixmap:
        sound = index.data(SoundRole)
        side = self.ICON
        pm = QPixmap(int(side * dpr), int(side * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setOpacity(0.85)
        p.drawPixmap(QPointF(0, 0), self._icons.pixmap(sound.id, sound.name, sound.icon, side,
                                                       self.ICON_RADIUS, dpr))
        p.end()
        return pm


class ListDelegate(QStyledItemDelegate):
    ROW_H = 46
    ICON = 28
    BTN = 28

    def __init__(self, view: "SoundView", icons: SoundIconCache):
        super().__init__(view)
        self._view = view
        self._icons = icons

    def sizeHint(self, option, index):
        return QSize(max(200, self._view.viewport().width()), self.ROW_H)

    @staticmethod
    def row_rect(cell: QRect) -> QRectF:
        return QRectF(cell).adjusted(0, 2, 0, -2)

    def button_rect(self, cell: QRect) -> QRectF:
        r = self.row_rect(cell)
        return QRectF(r.right() - 10 - self.BTN, r.center().y() - self.BTN / 2, self.BTN, self.BTN)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index):
        sound = index.data(SoundRole)
        if sound is None:
            return
        playing = bool(index.data(PlayingRole))
        hover = bool(option.state & QStyle.State_MouseOver)
        selected = bool(option.state & QStyle.State_Selected)
        drop_target = self._view.drop_target_id() == sound.id
        row = self.row_rect(option.rect)
        accent = QColor(theme.ACCENT)

        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)

        if playing:
            bg = QColor(accent)
            bg.setAlphaF(0.16)
        elif selected:
            bg = QColor(accent)
            bg.setAlphaF(0.09)
        elif hover:
            bg = QColor(255, 255, 255, 12)
        else:
            bg = None
        if bg is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(row, 9, 9)
        if playing:
            p.setBrush(accent)
            p.drawRoundedRect(QRectF(row.left() + 1, row.top() + 9, 3, row.height() - 18), 1.5, 1.5)
        if drop_target or (selected and not playing):
            c = QColor(accent)
            if not drop_target:
                c.setAlphaF(0.55)
            p.setPen(QPen(c, 1.2, Qt.DashLine if drop_target else Qt.SolidLine))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(row.adjusted(0.6, 0.6, -0.6, -0.6), 9, 9)

        # icon
        icon_rect = QRectF(row.left() + 12, row.center().y() - self.ICON / 2, self.ICON, self.ICON)
        dpr = self._view.devicePixelRatioF()
        p.drawPixmap(icon_rect.topLeft(), self._icons.pixmap(sound.id, sound.name, sound.icon,
                                                             self.ICON, 7, dpr))

        # right side: button, duration, play hotkey
        btn = self.button_rect(option.rect)
        right = btn.left() - 8
        dur = format_duration(index.data(DurationRole))
        small = QFont(option.font)
        small.setPointSizeF(max(7.5, option.font.pointSizeF() * 0.9))
        parts = hotkey_parts(getattr(sound, "hotkey_play", None))
        dw = QFontMetrics(small).horizontalAdvance("00:00")
        if dur:
            p.setFont(small)
            p.setPen(QColor(theme.TEXT_FAINT if not playing else theme.TEXT_DIM))
            p.drawText(QRectF(right - dw, row.top(), dw, row.height()), Qt.AlignVCenter | Qt.AlignRight, dur)
        if dur or parts:  # keep the keycaps in one column even when a duration is unknown
            right -= dw + 12
        if parts:
            kf = keycap_font(option.font, 0.8)
            kw = keycaps_width(parts, kf)
            x0 = icon_rect.right() + 12
            if right - kw > x0 + 60:
                paint_keycaps(p, right - kw, row.center().y(), parts, kf, height=19,
                              fill=theme.SURFACE_3, text=theme.TEXT_DIM, edge="#141518")
                right -= kw + 12

        if hover or playing:
            p.setPen(Qt.NoPen)
            p.setBrush(accent if playing else QColor(theme.SURFACE_4))
            p.drawEllipse(btn)
            draw_symbol(p, "stop" if playing else "play", btn.adjusted(6, 6, -6, -6),
                        QColor(theme.ACCENT_TEXT if playing else theme.TEXT))

        # name (+ eq indicator)
        font = QFont(option.font)
        font.setWeight(QFont.Medium if playing else QFont.Normal)
        p.setFont(font)
        fm = QFontMetrics(font)
        x = icon_rect.right() + 12
        avail = right - x - (22 if playing else 0)
        text = fm.elidedText(sound.name, Qt.ElideRight, int(max(10, avail)))
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(x, row.top(), avail, row.height()), Qt.AlignVCenter | Qt.AlignLeft, text)
        if playing:
            tw = fm.horizontalAdvance(text)
            eq = QRectF(x + tw + 9, row.center().y() - 6, 12, 12)
            if index.data(PausedRole):
                _pause_mark(p, eq, accent)
            else:
                _eq_bars(p, eq, self._view.anim_phase(), accent)
        p.restore()

    def paint_drag_pixmap(self, index, dpr: float) -> QPixmap:
        sound = index.data(SoundRole)
        w = min(360, max(220, self._view.viewport().width() // 2))
        h = self.ROW_H - 4
        pm = QPixmap(int(w * dpr), int(h * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        p.setOpacity(0.92)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.SURFACE_3))
        p.drawRoundedRect(QRectF(0, 0, w, h), 9, 9)
        p.drawPixmap(QPointF(12, (h - self.ICON) / 2),
                     self._icons.pixmap(sound.id, sound.name, sound.icon, self.ICON, 7, dpr))
        p.setPen(QColor(theme.TEXT))
        fm = QFontMetrics(p.font())
        p.drawText(QRectF(52, 0, w - 64, h), Qt.AlignVCenter | Qt.AlignLeft,
                   fm.elidedText(sound.name, Qt.ElideRight, w - 64))
        p.end()
        return pm


# --- View ---------------------------------------------------------------------

class SoundView(QListView):
    """Grid ("grid") or list ("list") view over the shared filter proxy."""

    triggerRequested = Signal(str)            # double-click / Enter (single click only selects)
    hotkeyEditRequested = Signal(str)         # click on a grid tile's hotkey line
    stopRequested = Signal(str)               # list row stop button
    contextMenuRequested = Signal(str, QPoint)  # sound id ("" = empty area), global pos
    moveRequested = Signal(str, int)          # sound id, new index in the full library list
    filesDropped = Signal(list, object)       # local paths, target sound id or None

    def __init__(self, mode: str, proxy: SoundFilterProxy, source: SoundModel,
                 icons: SoundIconCache, parent=None):
        super().__init__(parent)
        self._mode = mode
        self._proxy = proxy
        self._source = source
        self._cell = QSize(GridDelegate.MIN_CELL_W, GridDelegate.CELL_H)
        self._press_index = QModelIndex()
        self._press_pos = QPoint()
        self._drop_insert: int | None = None  # proxy insert position while reordering
        self._drop_target: str | None = None  # sound id under an image drag
        self._drag_files = False
        self._hk_hover: str | None = None     # sound id whose hotkey line is under the mouse
        self._t0 = time.monotonic()

        self.setModel(proxy)
        self.setObjectName("soundGrid" if mode == "grid" else "soundList")
        self.setFrameShape(QListView.NoFrame)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_Hover, True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(24)
        self.setUniformItemSizes(True)
        self.setAutoScroll(True)
        self.setAutoScrollMargin(28)

        if mode == "grid":
            self._delegate = GridDelegate(self, icons)
            self.setViewMode(QListView.IconMode)
            self.setMovement(QListView.Static)
            self.setFlow(QListView.LeftToRight)
            self.setWrapping(True)
            self.setResizeMode(QListView.Adjust)
            self.setSpacing(0)
            self.setViewportMargins(14, 10, 14, 10)
            self.setGridSize(self._cell)
        else:
            self._delegate = ListDelegate(self, icons)
            self.setViewMode(QListView.ListMode)
            self.setFlow(QListView.TopToBottom)
            self.setWrapping(False)
            self.setResizeMode(QListView.Adjust)
            self.setSpacing(0)
            self.setViewportMargins(14, 8, 14, 8)
        self.setItemDelegate(self._delegate)

        self._anim = QTimer(self)
        self._anim.setInterval(40)
        self._anim.timeout.connect(self._tick)

    # --- geometry
    def mode(self) -> str:
        return self._mode

    def cell_size(self) -> QSize:
        return self._cell

    def _update_cell(self) -> None:
        if self._mode != "grid":
            return
        # QListView wraps a little before the exact viewport width; keep a few px of slack
        # same bounds QListView uses for its layout: always reserve room for the scroll bar
        avail = max(1, self.maximumViewportSize().width() - self.verticalScrollBar().sizeHint().width() - 8)
        min_w = GridDelegate.MIN_CELL_W
        cols = max(1, avail // min_w)
        w = avail // cols
        cell = QSize(w, GridDelegate.CELL_H)
        if cell != self._cell:
            self._cell = cell
            self.setGridSize(cell)
            self._delegate.sizeHintChanged.emit(QModelIndex())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_cell()
        if self._mode == "list":
            self.scheduleDelayedItemsLayout()

    # --- animation
    def anim_phase(self) -> float:
        return time.monotonic() - self._t0

    def drop_target_id(self) -> str | None:
        return self._drop_target

    def hotkey_hover_id(self) -> str | None:
        return self._hk_hover

    def hotkey_line_at(self, pos: QPoint) -> str | None:
        """Sound id when pos is on a grid tile's hotkey line, else None."""
        if self._mode != "grid":
            return None
        idx = self.indexAt(pos)
        if not idx.isValid():
            return None
        if self._delegate.hotkey_hit_rect(self.visualRect(idx), idx, self.font()).contains(QPointF(pos)):
            return self.sound_id_at(idx)
        return None

    def _set_hotkey_hover(self, sid: str | None) -> None:
        if sid == self._hk_hover:
            return
        old, self._hk_hover = self._hk_hover, sid
        for s in (old, sid):
            if s:
                row = self._source.row_of(s)
                pidx = self._proxy.mapFromSource(self._source.index(row)) if row >= 0 else QModelIndex()
                if pidx.isValid():
                    self.viewport().update(self.visualRect(pidx))
        if sid:
            self.viewport().setCursor(Qt.PointingHandCursor)
        else:
            self.viewport().unsetCursor()

    def set_animating(self, on: bool) -> None:
        if on and self.isVisible():
            if not self._anim.isActive():
                self._anim.start()
        else:
            self._anim.stop()
            self.viewport().update()

    def showEvent(self, e):
        super().showEvent(e)
        self._update_cell()
        self.set_animating(self._source.any_animating())

    def hideEvent(self, e):
        super().hideEvent(e)
        self._anim.stop()

    def _tick(self) -> None:
        ids = self._source.animating_ids()
        if not ids:
            self._anim.stop()
            return
        vp = self.viewport().rect()
        for sid in ids:
            row = self._source.row_of(sid)
            if row < 0:
                continue
            pidx = self._proxy.mapFromSource(self._source.index(row))
            if pidx.isValid():
                r = self.visualRect(pidx)
                if r.intersects(vp):
                    self.viewport().update(r)

    # --- selection helpers
    def sound_id_at(self, index) -> str | None:
        return index.data(IdRole) if index.isValid() else None

    def current_sound_id(self) -> str | None:
        idx = self.currentIndex()
        if not idx.isValid() or not self.selectionModel().isSelected(idx):
            sel = self.selectionModel().selectedIndexes()
            idx = sel[0] if sel else idx
        return self.sound_id_at(idx)

    def select_sound(self, sound_id: str) -> None:
        row = self._source.row_of(sound_id)
        if row < 0:
            return
        pidx = self._proxy.mapFromSource(self._source.index(row))
        if pidx.isValid():
            self.setCurrentIndex(pidx)
            self.scrollTo(pidx)

    # --- mouse / keyboard
    def mousePressEvent(self, e):
        self._press_pos = e.position().toPoint()
        self._press_index = self.indexAt(self._press_pos) if e.button() == Qt.LeftButton else QModelIndex()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if e.buttons() == Qt.NoButton:
            self._set_hotkey_hover(self.hotkey_line_at(e.position().toPoint()))
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        self._set_hotkey_hover(None)
        super().leaveEvent(e)

    def viewportEvent(self, e):
        if e.type() == QEvent.ToolTip and self._mode == "grid":
            sid = self.hotkey_line_at(e.pos())
            if sid:
                s = self._source.sound_at(self._source.row_of(sid))
                has = bool(s is not None and getattr(s, "hotkey_play", None))
                QToolTip.showText(e.globalPos(), tr("Click to change the shortcut") if has
                                  else tr("Click to assign a shortcut"), self.viewport())
                return True
        return super().viewportEvent(e)

    def mouseDoubleClickEvent(self, e):
        # Single click only selects (so settings can be changed without playing); a double
        # click plays, right on the second press for the lowest latency.
        pos = e.position().toPoint()
        idx = self.indexAt(pos)
        self._press_pos = pos
        self._press_index = QModelIndex()  # the matching release must not act again
        hk_sid = self.hotkey_line_at(pos) if e.button() == Qt.LeftButton else None
        if hk_sid:
            # the hotkey line never plays; the second press stole the focus from the
            # capture started by the first click, so start it again
            e.accept()
            self.hotkeyEditRequested.emit(hk_sid)
            return
        super().mousePressEvent(e)         # keep normal selection behaviour
        if e.button() != Qt.LeftButton or not idx.isValid():
            return
        sid = self.sound_id_at(idx)
        if not sid:
            return
        if self._mode == "list" and self._delegate.button_rect(self.visualRect(idx)).contains(QPointF(pos)):
            return  # the row's play/stop button already acted on the first click
        self.triggerRequested.emit(sid)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        pos = e.position().toPoint()
        if e.button() != Qt.LeftButton or not self._press_index.isValid():
            return
        idx = self.indexAt(pos)
        moved = (pos - self._press_pos).manhattanLength() >= QApplication.startDragDistance()
        if idx != self._press_index or moved:
            self._press_index = QModelIndex()
            return
        self._press_index = QModelIndex()
        sid = self.sound_id_at(idx)
        if not sid:
            return
        if self.hotkey_line_at(pos) == sid:
            self.hotkeyEditRequested.emit(sid)
            return
        # A single click only selects; the one exception is the list row's play/stop button,
        # an explicit control that acts on a single click.
        if self._mode == "list" and self._delegate.button_rect(self.visualRect(idx)).contains(QPointF(pos)):
            if idx.data(PlayingRole):
                self.stopRequested.emit(sid)
            else:
                self.triggerRequested.emit(sid)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and not e.modifiers() & ~Qt.KeypadModifier:
            sid = self.current_sound_id()
            if sid:
                self.triggerRequested.emit(sid)
                e.accept()
                return
        super().keyPressEvent(e)

    def contextMenuEvent(self, e):
        idx = self.indexAt(e.pos())
        if idx.isValid():
            self.setCurrentIndex(idx)
        self.contextMenuRequested.emit(self.sound_id_at(idx) or "", e.globalPos())
        e.accept()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.viewport().update()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.viewport().update()

    # --- drag source
    def startDrag(self, supported_actions):
        idx = self.currentIndex()
        sel = self.selectionModel().selectedIndexes()
        if sel:
            idx = sel[0]
        if not idx.isValid() or self._proxy.rowCount() < 2:
            return
        sid = self.sound_id_at(idx)
        md = QMimeData()
        md.setData(MIME_SOUND_ID, sid.encode())
        drag = QDrag(self)
        drag.setMimeData(md)
        dpr = self.devicePixelRatioF()
        pm = self._delegate.paint_drag_pixmap(idx, dpr)
        drag.setPixmap(pm)
        size = pm.deviceIndependentSize()
        drag.setHotSpot(QPoint(int(size.width() / 2), int(size.height() / 2)))
        drag.exec(Qt.MoveAction)
        self._clear_drop_state()

    # --- drop target
    def _local_paths(self, md) -> list[str]:
        return [u.toLocalFile() for u in md.urls() if u.isLocalFile() and u.toLocalFile()]

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasFormat(MIME_SOUND_ID) and e.source() is self:
            self._drag_files = False
            e.setDropAction(Qt.MoveAction)
            e.accept()
            self.setState(QAbstractItemView.DraggingState)
        elif md.hasUrls() and self._local_paths(md):
            self._drag_files = True
            e.setDropAction(Qt.CopyAction)
            e.accept()
            self.setState(QAbstractItemView.DraggingState)
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        md = e.mimeData()
        pos = e.position().toPoint()
        # base implementation drives auto-scrolling near the edges
        super().dragMoveEvent(e)
        if md.hasFormat(MIME_SOUND_ID) and e.source() is self:
            self._drop_insert = self._insert_position(pos)
            self._drop_target = None
            e.setDropAction(Qt.MoveAction)
            e.accept()
        elif md.hasUrls():
            self._drop_insert = None
            paths = self._local_paths(md)
            from ..config import SUPPORTED_IMAGE_EXTS
            has_image = any(Path(p).suffix.lower() in SUPPORTED_IMAGE_EXTS for p in paths)
            idx = self.indexAt(pos)
            self._drop_target = self.sound_id_at(idx) if (has_image and idx.isValid()) else None
            e.setDropAction(Qt.CopyAction)
            e.accept()
        else:
            e.ignore()
        self.viewport().update()

    def dragLeaveEvent(self, e):
        super().dragLeaveEvent(e)
        self._clear_drop_state()

    def dropEvent(self, e):
        md = e.mimeData()
        pos = e.position().toPoint()
        if md.hasFormat(MIME_SOUND_ID) and e.source() is self:
            sid = bytes(md.data(MIME_SOUND_ID)).decode()
            insert = self._insert_position(pos)
            new_index = self._source_index_for_insert(sid, insert)
            e.setDropAction(Qt.MoveAction)
            e.accept()
            self._clear_drop_state()
            if new_index is not None:
                self.moveRequested.emit(sid, new_index)
            return
        if md.hasUrls():
            paths = self._local_paths(md)
            idx = self.indexAt(pos)
            target = self.sound_id_at(idx) if idx.isValid() else None
            e.setDropAction(Qt.CopyAction)
            e.accept()
            self._clear_drop_state()
            if paths:
                self.filesDropped.emit(paths, target)
            return
        e.ignore()
        self._clear_drop_state()

    def _clear_drop_state(self) -> None:
        self._drop_insert = None
        self._drop_target = None
        self._drag_files = False
        self.stopAutoScroll()
        self.setState(QAbstractItemView.NoState)
        self.viewport().update()

    def _insert_position(self, pos: QPoint) -> int:
        """Proxy row before which the dragged item would be inserted (0..rowCount)."""
        n = self._proxy.rowCount()
        if n == 0:
            return 0
        best_row, best_d, best_rect = 0, None, None
        for row in range(n):
            r = self.visualRect(self._proxy.index(row, 0))
            if r.contains(pos):
                best_row, best_rect = row, r
                break
            c = r.center()
            d = (c.x() - pos.x()) ** 2 + (c.y() - pos.y()) ** 2
            if best_d is None or d < best_d:
                best_row, best_d, best_rect = row, d, r
        c = best_rect.center()
        after = (pos.x() > c.x()) if self._mode == "grid" else (pos.y() > c.y())
        self._drop_anchor = (best_row, after)
        return best_row + (1 if after else 0)

    def _source_index_for_insert(self, sound_id: str, insert: int) -> int | None:
        cur = self._source.row_of(sound_id)
        if cur < 0:
            return None
        n = self._proxy.rowCount()
        if insert < n:
            t = self._proxy.mapToSource(self._proxy.index(insert, 0)).row()
        else:
            t = self._proxy.mapToSource(self._proxy.index(n - 1, 0)).row() + 1
        new_index = t - 1 if cur < t else t
        return None if new_index == cur else new_index

    # --- painting extras (drop indicator, file-drop frame)
    def paintEvent(self, e):
        super().paintEvent(e)
        if self._drop_insert is None and not self._drag_files:
            return
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        accent = QColor(theme.ACCENT)
        if self._drag_files and self._drop_target is None:
            pen = QPen(accent, 2, Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.viewport().rect()).adjusted(2, 2, -2, -2), 12, 12)
        if self._drop_insert is not None:
            n = self._proxy.rowCount()
            row, after = getattr(self, "_drop_anchor", (min(self._drop_insert, n - 1), False))
            if n and 0 <= row < n:
                r = self.visualRect(self._proxy.index(row, 0))
                p.setPen(Qt.NoPen)
                p.setBrush(accent)
                if self._mode == "grid":
                    x = r.right() + 1 if after else r.left()
                    x = max(2, min(self.viewport().width() - 2, x))
                    icon = self._delegate.icon_rect(r)
                    p.drawRoundedRect(QRectF(x - 2, icon.top() - 4, 4, icon.height() + 8), 2, 2)
                else:
                    y = r.bottom() + 1 if after else r.top()
                    y = max(2, y)
                    p.drawRoundedRect(QRectF(r.left() + 6, y - 1.5, r.width() - 12, 3), 1.5, 1.5)
                    p.drawEllipse(QPointF(r.left() + 6, y), 4, 4)
        p.end()
