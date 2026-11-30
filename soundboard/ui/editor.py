"""In-app audio editor: non-destructive trim, fades, gain and normalize ("Base" tab) and pitch,
speed, reverse and one effect ("Effects" tab), with a live preview.

Nothing is written to the library until "Save"; the audio file on disk is never modified.
Times are always in the ORIGINAL file's timeline, except `engine.preview(start_ms)`, which takes a
position in the EDITED result, and `preview_position`, which reports trim start + a position in
the result. `_result_offset()` / `_orig_ms()` convert between the two (speed, reverse; see
docs/ARCHITECTURE.md).
"""
from __future__ import annotations

import math
import os
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QPolygonF, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..config import (
    EDIT_DEFAULTS,
    EDIT_FIELDS,
    EFFECTS,
    FX_FIELDS,
    EDIT_GAIN_RANGE,
    PITCH_RANGE,
    SPEED_RANGE,
    _edit_value,
    effect_label,
    effective_edits,
    result_length_ms,
    MAX_FADE_MS,
    NORMALIZE_PEAK_DB,
    SUPPORTED_AUDIO_EXTS,
    SUPPORTED_VIDEO_EXTS,
)
from ..i18n import tr
from . import theme
from .icons import draw_symbol, render_sound_icon, symbol_icon, symbol_pixmap
from .widgets import Segmented

MIN_SELECTION_MS = 50          # same rule as Library.update_sound
ZOOM_LEVELS = (1, 2, 4, 8, 16, 32)
PREVIEW_RESTART_MS = 150       # debounce: an edit while previewing restarts the preview
DEFAULT_EFFECT_AMOUNT = 50     # intensity given to an effect picked while the intensity is 0
EXPORT_FORMATS = (             # (extension, filter label)
    ("mp3", "MP3"),
    ("ogg", "Ogg Vorbis"),
    ("opus", "Opus"),
    ("wav", "WAV"),
    ("flac", "FLAC"),
    ("m4a", "M4A (AAC)"),
)


def loading_text() -> str:
    return tr("Loading waveform…")


def video_note() -> str:
    return tr("Video: only the audio track is used")


def format_time(ms: float, decimals: int = 1) -> str:
    """m:ss.d (decimals=1), m:ss.cc (2) or m:ss.mmm (3)."""
    unit = 10 ** decimals
    q = int(round(max(0.0, float(ms)) / 1000.0 * unit))
    minutes, rest = divmod(q, 60 * unit)
    secs, frac = divmod(rest, unit)
    return f"{minutes}:{secs:02d}.{frac:0{decimals}d}"


def is_video(path: str) -> bool:
    ext = Path(path).suffix.lower()
    return ext in SUPPORTED_VIDEO_EXTS and ext not in SUPPORTED_AUDIO_EXTS


def db_to_linear(db: float) -> float:
    return 10.0 ** (db / 20.0)


# --- Waveform loading -------------------------------------------------------------

_PEAK_CACHE: dict[tuple, tuple[list, int]] = {}   # (path, mtime, size) -> (peaks, duration_ms)
_PEAK_CACHE_MAX = 16


def _cache_key(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (os.path.abspath(path), st.st_mtime_ns, st.st_size)


def clear_waveform_cache() -> None:
    _PEAK_CACHE.clear()


def make_waveform_loader(parent=None):
    """The real soundboard.waveform.WaveformLoader (tests replace this function)."""
    from ..waveform import WaveformLoader
    return WaveformLoader(parent)


# --- Waveform widget ----------------------------------------------------------------

class WaveformView(QWidget):
    """Peaks of the original file with trim handles, fade knobs, playhead, ruler and zoom.

    All times are in ms of the original timeline. The view applies the drag constraints itself
    and reports user edits through signals; the owner pushes the final values back with
    set_edits()."""

    selectionEdited = Signal(int, int)   # start_ms, end_ms (user dragged a handle)
    fadesEdited = Signal(int, int)       # fade_in_ms, fade_out_ms (user dragged a fade knob)
    seekRequested = Signal(int)          # user clicked the waveform at this time
    viewChanged = Signal()               # zoom level or scroll position changed

    RULER_H = 24
    PAD_X = 12
    PAD_BOTTOM = 10
    BAR_PITCH = 3
    BAR_W = 2
    HANDLE_HIT = 7
    KNOB_HIT = 10

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumHeight(150)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._state = "loading"            # loading | error | ready
        self._message = ""
        self._amps: list[float] = []
        self._duration = 0
        self._start = 0
        self._end = 0
        self._fade_in = 0
        self._fade_out = 0
        self._gain = 1.0                   # linear (normalize factor * gain)
        self._playhead: int | None = None
        self._playing = False
        self._zoom = 1
        self._view_start = 0.0
        self._wheel_acc = 0
        self._drag: str | None = None      # start | end | fade_in | fade_out | click | pan
        self._press_x = 0.0
        self._press_view = 0.0
        self._hover: str | None = None

    # --- state
    def state(self) -> str:
        return self._state

    def set_loading(self) -> None:
        self._state, self._message = "loading", ""
        self.update()

    def set_error(self, message: str) -> None:
        self._state, self._message = "error", message or ""
        self._drag = None
        self.unsetCursor()
        self.update()

    def set_peaks(self, peaks, duration_ms: int) -> None:
        amps = []
        for pair in peaks:
            try:
                lo, hi = pair
                amps.append(min(1.0, max(abs(float(lo)), abs(float(hi)))))
            except (TypeError, ValueError):
                amps.append(0.0)
        self._amps = amps
        self._duration = max(1, int(duration_ms))
        self._state = "ready"
        self._zoom, self._view_start = 1, 0.0
        self.viewChanged.emit()
        self.update()

    def duration(self) -> int:
        return self._duration if self._state == "ready" else 0

    def set_edits(self, start: int, end: int, fade_in: int, fade_out: int) -> None:
        vals = (int(start), int(end), int(fade_in), int(fade_out))
        if vals != (self._start, self._end, self._fade_in, self._fade_out):
            self._start, self._end, self._fade_in, self._fade_out = vals
            self.update()

    def set_gain_linear(self, gain: float) -> None:
        if abs(gain - self._gain) > 1e-9:
            self._gain = gain
            self.update()

    def set_playhead(self, ms: int | None, playing: bool = False) -> None:
        self._playhead = None if ms is None else int(ms)
        self._playing = bool(playing)
        if playing and ms is not None and self._zoom > 1 and self._state == "ready":
            view_len = self.view_length()
            if not (self._view_start <= ms <= self._view_start + view_len):
                self.set_view_start(ms - view_len * 0.1)   # follow the playhead page by page
        self.update()

    def playhead(self) -> int | None:
        return self._playhead

    def peak_between(self, start: int, end: int) -> float:
        """Highest absolute peak in [start, end) of the original file (0..1)."""
        n = len(self._amps)
        if not n or self._duration <= 0:
            return 0.0
        i0 = max(0, min(n - 1, int(start / self._duration * n)))
        i1 = max(i0 + 1, min(n, int(math.ceil(end / self._duration * n))))
        return max(self._amps[i0:i1])

    # --- zoom / scroll
    def zoom(self) -> int:
        return self._zoom

    def view_start(self) -> float:
        return self._view_start

    def view_length(self) -> float:
        return self._duration / self._zoom if self._duration else 0.0

    def set_view_start(self, ms: float) -> None:
        ms = max(0.0, min(float(ms), self._duration - self.view_length()))
        if abs(ms - self._view_start) > 1e-6:
            self._view_start = ms
            self.viewChanged.emit()
            self.update()

    def set_zoom(self, level: int, anchor_ms: float | None = None, anchor_x: float | None = None) -> None:
        if self._state != "ready":
            return
        level = max(ZOOM_LEVELS[0], min(ZOOM_LEVELS[-1], int(level)))
        if level == self._zoom:
            return
        area = self._wave_rect()
        if anchor_ms is None:
            anchor_ms = self._view_start + self.view_length() / 2
            anchor_x = area.center().x()
        elif anchor_x is None:
            anchor_x = self.time_to_x(anchor_ms)
        frac = (anchor_x - area.left()) / max(1.0, area.width())
        self._zoom = level
        self._view_start = max(0.0, min(anchor_ms - frac * self.view_length(),
                                        self._duration - self.view_length()))
        self.viewChanged.emit()
        self.update()

    def zoom_in(self, anchor_ms=None, anchor_x=None) -> None:
        self.set_zoom(self._zoom * 2, anchor_ms, anchor_x)

    def zoom_out(self, anchor_ms=None, anchor_x=None) -> None:
        self.set_zoom(self._zoom // 2, anchor_ms, anchor_x)

    # --- geometry
    def _wave_rect(self) -> QRectF:
        return QRectF(self.PAD_X, self.RULER_H + 6, max(10, self.width() - 2 * self.PAD_X),
                      max(10, self.height() - self.RULER_H - 6 - self.PAD_BOTTOM))

    def time_to_x(self, ms: float) -> float:
        area = self._wave_rect()
        vl = self.view_length() or 1.0
        return area.left() + (ms - self._view_start) / vl * area.width()

    def x_to_time(self, x: float) -> float:
        area = self._wave_rect()
        return self._view_start + (x - area.left()) / max(1.0, area.width()) * self.view_length()

    def handle_pos(self, which: str) -> QPointF:
        """Widget position of a handle grip (start/end) or a fade knob (fade_in/fade_out)."""
        area = self._wave_rect()
        if which == "start":
            return QPointF(self.time_to_x(self._start), area.center().y())
        if which == "end":
            return QPointF(self.time_to_x(self._end), area.center().y())
        if which == "fade_in":
            return QPointF(self.time_to_x(self._start + self._fade_in), area.top())
        return QPointF(self.time_to_x(self._end - self._fade_out), area.top())

    def _hit(self, pos: QPointF) -> str | None:
        if self._state != "ready":
            return None
        area = self._wave_rect()
        x, y = pos.x(), pos.y()
        if y < area.top() - 12 or y > area.bottom() + self.PAD_BOTTOM:
            return None
        if abs(y - area.top()) <= self.KNOB_HIT:
            best = None
            for which in ("fade_in", "fade_out"):
                d = abs(self.handle_pos(which).x() - x)
                if d <= self.KNOB_HIT and (best is None or d < best[0]):
                    best = (d, which)
            if best:
                return best[1]
        xs, xe = self.time_to_x(self._start), self.time_to_x(self._end)
        ds, de = abs(x - xs), abs(x - xe)
        if min(ds, de) <= self.HANDLE_HIT:
            if abs(ds - de) < 0.5:          # overlapping on screen: pick by side
                return "start" if x < xs else "end"
            return "start" if ds < de else "end"
        return None

    # --- constraints (shared with the dialog)
    @staticmethod
    def clamp_fades(start: int, end: int, fade_in: int, fade_out: int) -> tuple[int, int]:
        half = min((end - start) // 2, MAX_FADE_MS)
        return max(0, min(int(fade_in), half)), max(0, min(int(fade_out), half))

    def _drag_to(self, x: float) -> None:
        ms = int(round(self.x_to_time(x)))
        if self._drag == "start":
            start = max(0, min(ms, self._end - MIN_SELECTION_MS))
            if start != self._start:
                self._start = start
                self._fade_in, self._fade_out = self.clamp_fades(start, self._end, self._fade_in,
                                                                 self._fade_out)
                self.selectionEdited.emit(self._start, self._end)
        elif self._drag == "end":
            end = min(self._duration, max(ms, self._start + MIN_SELECTION_MS))
            if end != self._end:
                self._end = end
                self._fade_in, self._fade_out = self.clamp_fades(self._start, end, self._fade_in,
                                                                 self._fade_out)
                self.selectionEdited.emit(self._start, self._end)
        elif self._drag == "fade_in":
            fi, _ = self.clamp_fades(self._start, self._end, ms - self._start, 0)
            if fi != self._fade_in:
                self._fade_in = fi
                self.fadesEdited.emit(self._fade_in, self._fade_out)
        elif self._drag == "fade_out":
            _, fo = self.clamp_fades(self._start, self._end, 0, self._end - ms)
            if fo != self._fade_out:
                self._fade_out = fo
                self.fadesEdited.emit(self._fade_in, self._fade_out)
        self.update()

    # --- mouse
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or self._state != "ready":
            return super().mousePressEvent(e)
        pos = e.position()
        self._drag = self._hit(pos) or "click"
        self._press_x = pos.x()
        self._press_view = self._view_start
        self.update()
        e.accept()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._drag in ("start", "end", "fade_in", "fade_out"):
            self._drag_to(pos.x())
        elif self._drag in ("click", "pan"):
            if self._drag == "click" and abs(pos.x() - self._press_x) > 4 and self._zoom > 1:
                self._drag = "pan"
                self.setCursor(Qt.ClosedHandCursor)
            if self._drag == "pan":
                ms_per_px = self.view_length() / max(1.0, self._wave_rect().width())
                self.set_view_start(self._press_view - (pos.x() - self._press_x) * ms_per_px)
        else:
            hover = self._hit(pos)
            if hover != self._hover:
                self._hover = hover
                if hover in ("start", "end", "fade_in", "fade_out"):
                    self.setCursor(Qt.SizeHorCursor)
                else:
                    self.unsetCursor()
                self.update()
        e.accept()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return super().mouseReleaseEvent(e)
        drag, self._drag = self._drag, None
        if drag == "click":
            self.seekRequested.emit(int(round(max(0.0, min(self._duration, self.x_to_time(e.position().x()))))))
        if drag == "pan":
            self.unsetCursor()
        self.update()
        e.accept()

    def leaveEvent(self, e):
        if self._hover and not self._drag:
            self._hover = None
            self.unsetCursor()
            self.update()
        super().leaveEvent(e)

    def wheelEvent(self, e):
        if self._state != "ready":
            return super().wheelEvent(e)
        d = e.angleDelta()
        dx, dy = d.x(), d.y()
        if e.modifiers() & Qt.ShiftModifier and not dx:
            dx, dy = dy, 0
        if dx:
            self.set_view_start(self._view_start - dx / 120.0 * self.view_length() * 0.15)
        if dy:
            self._wheel_acc += dy
            x = e.position().x()
            while abs(self._wheel_acc) >= 120:
                step = 1 if self._wheel_acc > 0 else -1
                self._wheel_acc -= step * 120
                anchor = self.x_to_time(x)
                if step > 0:
                    self.zoom_in(anchor, x)
                else:
                    self.zoom_out(anchor, x)
        e.accept()

    # --- painting
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        full = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.CONTENT))
        p.drawRoundedRect(full, 12, 12)
        if self._state != "ready":
            self._paint_placeholder(p, full)
            return
        area = self._wave_rect()
        p.save()
        p.setClipRect(QRectF(area.left() - self.PAD_X + 1, 0, area.width() + 2 * self.PAD_X - 2, self.height()))
        self._paint_ruler(p, area)
        xs, xe = self.time_to_x(self._start), self.time_to_x(self._end)
        kept = QRectF(QPointF(max(area.left(), xs), area.top()), QPointF(min(area.right(), xe), area.bottom()))
        if kept.width() > 0:
            p.fillRect(kept, theme.qcolor(theme.ACCENT, 0.06))
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawLine(QPointF(area.left(), area.center().y()), QPointF(area.right(), area.center().y()))
        self._paint_bars(p, area)
        self._paint_fades(p, area, xs, xe)
        self._paint_handles(p, area, xs, xe)
        self._paint_playhead(p, area)
        self._paint_bubble(p, area)
        p.restore()

    def _paint_placeholder(self, p: QPainter, full: QRectF) -> None:
        area = self._wave_rect()
        mid = area.center().y()
        if self._state == "loading":
            # skeleton: faint static bars, so the layout does not jump when the peaks arrive
            p.setPen(Qt.NoPen)
            p.setBrush(theme.qcolor(theme.SURFACE_3, 0.55))
            x, i = area.left(), 0
            rects = []
            while x < area.right():
                h = 3 + 10 * abs(math.sin(i * 0.21)) * abs(math.sin(i * 0.047 + 1))
                rects.append(QRectF(x, mid - h, self.BAR_W, 2 * h))
                x += self.BAR_PITCH
                i += 1
            p.drawRects(rects)
            box = QRectF(full.center().x() - 140, mid - 18, 280, 36)
            p.setBrush(QColor(theme.CONTENT))
            p.drawRoundedRect(box, 10, 10)
            p.setPen(QColor(theme.TEXT_DIM))
            p.drawText(box, Qt.AlignCenter, loading_text())
            return
        f = QFont(self.font())
        f.setWeight(QFont.DemiBold)
        fm = QFontMetrics(f)
        title = tr("Couldn't load the waveform")
        w = fm.horizontalAdvance(title)
        top = mid - 34
        draw_symbol(p, "warning", QRectF(full.center().x() - w / 2 - 28, top + 1, 20, 20), QColor(theme.WARNING))
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(full.center().x() - w / 2 - 2, top, w + 8, 22), Qt.AlignVCenter | Qt.AlignLeft, title)
        p.setFont(self.font())
        p.setPen(QColor(theme.TEXT_DIM))
        msg = QFontMetrics(self.font()).elidedText(self._message, Qt.ElideRight, int(full.width() - 60))
        p.drawText(QRectF(30, top + 26, full.width() - 60, 20), Qt.AlignCenter, msg)
        p.setPen(QColor(theme.TEXT_FAINT))
        p.drawText(QRectF(30, top + 48, full.width() - 60, 20), Qt.AlignCenter,
                   tr("Trim and fades aren't available; gain and normalization are."))

    def _paint_ruler(self, p: QPainter, area: QRectF) -> None:
        vl = self.view_length()
        px_per_ms = area.width() / max(1.0, vl)
        step = 600_000
        for s in (100, 200, 500, 1000, 2000, 5000, 10_000, 15_000, 30_000, 60_000, 120_000, 300_000):
            if s * px_per_ms >= 70:
                step = s
                break
        sub = {"1": 5, "2": 4, "5": 5, "3": 3}.get(str(step)[0], 2)
        minor = step / sub
        f = QFont(self.font())
        f.setPointSizeF(max(7.0, f.pointSizeF() * 0.82))
        p.setFont(f)
        base = float(self.RULER_H)
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawLine(QPointF(area.left() - self.PAD_X, base), QPointF(area.right() + self.PAD_X, base))
        first = math.floor(self._view_start / minor) * minor
        t = first
        end_t = self._view_start + vl + minor
        k = int(round(first / minor))
        tick_pen = QPen(QColor(theme.SURFACE_4), 1)
        while t <= end_t:
            x = round(self.time_to_x(t)) + 0.5
            if area.left() - 1 <= x <= area.right() + 1 and t <= self._duration + 1:
                major = k % sub == 0
                p.setPen(tick_pen if not major else QPen(QColor(theme.TEXT_FAINT), 1))
                p.drawLine(QPointF(x, base - (7 if major else 3)), QPointF(x, base))
                if major:
                    p.setPen(QColor(theme.TEXT_FAINT))
                    p.drawText(QRectF(x + 4, 2, 80, base - 6), Qt.AlignLeft | Qt.AlignVCenter, format_time(t, 1))
            t += minor
            k += 1

    def _paint_bars(self, p: QPainter, area: QRectF) -> None:
        amps = self._amps
        n = len(amps)
        if not n:
            return
        dur = float(self._duration)
        ms_per_px = self.view_length() / max(1.0, area.width())
        half = area.height() / 2 - 2
        mid = area.center().y()
        kept, dim, clipped = [], [], []
        pitch = self.BAR_PITCH
        x = math.floor(area.left())
        right = area.right()
        while x < right:
            t0 = self._view_start + (x - area.left()) * ms_per_px
            t1 = t0 + pitch * ms_per_px
            b0, b1 = t0 / dur * n, t1 / dur * n
            i0 = int(b0)
            if i0 >= n:
                break
            i1 = int(math.ceil(b1))
            if i1 - i0 <= 1:
                f = (b0 + b1) / 2 - 0.5
                j = max(0, min(n - 1, int(math.floor(f))))
                fr = min(1.0, max(0.0, f - j))
                a = amps[j] * (1 - fr) + amps[min(j + 1, n - 1)] * fr
            else:
                a = max(amps[i0:min(i1, n)])
            tc = (t0 + t1) / 2
            if self._start <= tc <= self._end:
                a *= self._gain
                bucket = kept
                if a > 1.0:          # would clip: full height with warning-colored tips
                    a = 1.0
                    clipped.append(QRectF(x, mid - half, self.BAR_W, 4))
                    clipped.append(QRectF(x, mid + half - 4, self.BAR_W, 4))
            else:
                bucket = dim
            h = max(0.75, a * half)
            bucket.append(QRectF(x, mid - h, self.BAR_W, 2 * h))
            x += pitch
        p.save()
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setPen(Qt.NoPen)
        for rects, color in ((dim, theme.qcolor(theme.TEXT_FAINT, 0.38)), (kept, QColor(theme.ACCENT)),
                             (clipped, QColor(theme.WARNING))):
            if rects:
                p.setBrush(color)
                p.drawRects(rects)
        p.restore()
        # trimmed-away parts: darken a bit more
        shade = theme.qcolor(theme.CONTENT, 0.45)
        xs, xe = self.time_to_x(self._start), self.time_to_x(self._end)
        if xs > area.left():
            p.fillRect(QRectF(QPointF(area.left(), area.top()), QPointF(min(xs, area.right()), area.bottom())), shade)
        if xe < area.right():
            p.fillRect(QRectF(QPointF(max(xe, area.left()), area.top()), QPointF(area.right(), area.bottom())), shade)

    def _paint_fades(self, p: QPainter, area: QRectF, xs: float, xe: float) -> None:
        top, bottom, mid = area.top(), area.bottom(), area.center().y()
        veil = theme.qcolor(theme.CONTENT, 0.62)
        line = QPen(theme.qcolor(theme.TEXT, 0.75), 1.3)
        for x0, x1, active in ((xs, self.time_to_x(self._start + self._fade_in), self._fade_in > 0),
                               (xe, self.time_to_x(self._end - self._fade_out), self._fade_out > 0)):
            if not active:
                continue
            p.setPen(Qt.NoPen)
            p.setBrush(veil)
            p.drawPolygon(QPolygonF([QPointF(x0, top), QPointF(x1, top), QPointF(x0, mid)]))
            p.drawPolygon(QPolygonF([QPointF(x0, bottom), QPointF(x1, bottom), QPointF(x0, mid)]))
            p.setPen(line)
            p.drawLine(QPointF(x0, mid), QPointF(x1, top))
            p.drawLine(QPointF(x0, mid), QPointF(x1, bottom))
        # knobs on the top edge
        for which in ("fade_in", "fade_out"):
            c = self.handle_pos(which)
            hot = self._hover == which or self._drag == which
            r = 6.5 if hot else 5.0
            p.setPen(QPen(QColor(theme.ACCENT), 2))
            p.setBrush(QColor("#FFFFFF") if hot else QColor(theme.TEXT))
            p.drawEllipse(c, r, r)

    def _paint_handles(self, p: QPainter, area: QRectF, xs: float, xe: float) -> None:
        for which, x in (("start", xs), ("end", xe)):
            hot = self._hover == which or self._drag == which
            color = QColor(theme.ACCENT_HOVER if hot else theme.ACCENT)
            p.setPen(QPen(color, 2))
            p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            gw, gh = (10, 34) if hot else (8, 28)
            grip = QRectF(x - gw / 2, area.center().y() - gh / 2, gw, gh)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(grip, 4, 4)
            p.setPen(QPen(QColor(theme.ACCENT_TEXT), 1.2))
            for dy in (-5, 0, 5):
                y = grip.center().y() + dy
                p.drawLine(QPointF(x - 2, y), QPointF(x + 2, y))

    def _paint_playhead(self, p: QPainter, area: QRectF) -> None:
        if self._playhead is None:
            return
        x = self.time_to_x(self._playhead)
        if x < area.left() - 1 or x > area.right() + 1:
            return
        color = QColor("#FFFFFF") if self._playing else theme.qcolor(theme.TEXT, 0.45)
        p.setPen(QPen(color, 1.6))
        p.drawLine(QPointF(x, self.RULER_H - 2), QPointF(x, area.bottom()))
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        y = self.RULER_H - 2
        p.drawPolygon(QPolygonF([QPointF(x - 5, y - 7), QPointF(x + 5, y - 7), QPointF(x, y)]))

    def _paint_bubble(self, p: QPainter, area: QRectF) -> None:
        if self._drag not in ("start", "end", "fade_in", "fade_out"):
            return
        if self._drag == "start":
            x, text = self.time_to_x(self._start), tr("Start {time}", time=format_time(self._start, 3))
        elif self._drag == "end":
            x, text = self.time_to_x(self._end), tr("End {time}", time=format_time(self._end, 3))
        elif self._drag == "fade_in":
            x, text = self.handle_pos("fade_in").x(), tr("Fade in {ms} ms", ms=self._fade_in)
        else:
            x, text = self.handle_pos("fade_out").x(), tr("Fade out {ms} ms", ms=self._fade_out)
        f = QFont(self.font())
        f.setWeight(QFont.DemiBold)
        fm = QFontMetrics(f)
        w, h = fm.horizontalAdvance(text) + 16, fm.height() + 8
        bx = max(area.left(), min(area.right() - w, x - w / 2))
        box = QRectF(bx, area.top() + 12, w, h)
        p.setPen(QPen(QColor(theme.SURFACE_4), 1))
        p.setBrush(QColor(theme.SURFACE_3))
        p.drawRoundedRect(box, 6, 6)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        p.drawText(box, Qt.AlignCenter, text)


# --- Small widgets --------------------------------------------------------------------

class _PlayButton(QAbstractButton):
    """Round accent play/stop button."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._playing = False
        self.setFixedSize(40, 40)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setFocusPolicy(Qt.TabFocus)

    def set_playing(self, on: bool) -> None:
        self._playing = bool(on)
        self.setToolTip(tr("Stop the preview (Space)") if on else
                        tr("Listen to the result from its beginning (Space)"))
        self.update()

    def is_playing(self) -> bool:
        return self._playing

    def sizeHint(self):
        return QSize(40, 40)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if not self.isEnabled():
            bg, fg = QColor(theme.SURFACE_3), QColor(theme.TEXT_FAINT)
        else:
            bg = QColor(theme.ACCENT_PRESSED if self.isDown() else
                        theme.ACCENT_HOVER if self.underMouse() else theme.ACCENT)
            fg = QColor(theme.ACCENT_TEXT)
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawEllipse(r)
        inset = r.width() * 0.24
        draw_symbol(p, "stop" if self._playing else "play", r.adjusted(inset, inset, -inset, -inset), fg)


class _JumpSlider(QSlider):
    """Horizontal slider that jumps to the clicked position; double click = reset value."""

    def __init__(self, reset_value: int | None = None, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self._reset = reset_value
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.maximum() > self.minimum():
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
            if not handle.contains(e.position().toPoint()):
                span = max(1, self.width() - handle.width())
                pos = int(e.position().x() - handle.width() / 2)
                self.setValue(QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), pos, span))
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        if self._reset is not None:
            self.setValue(self._reset)
            e.accept()
            return
        super().mouseDoubleClickEvent(e)


class _GainSlider(_JumpSlider):
    """Bipolar slider: the accent fill grows from the 0 dB mark, not from the left end."""

    HANDLE = 14

    def __init__(self, parent=None):
        super().__init__(0, parent)
        self.setAttribute(Qt.WA_Hover, True)
        self.setMinimumHeight(20)

    def _x(self, value: int) -> float:
        span = max(1, self.width() - self.HANDLE)
        return self.HANDLE / 2 + QStyle.sliderPositionFromValue(self.minimum(), self.maximum(), value, span)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cy = self.height() / 2
        on = self.isEnabled()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.SURFACE_4))
        p.drawRoundedRect(QRectF(0, cy - 2, self.width(), 4), 2, 2)
        x0, xv = self._x(0), self._x(self.value())
        if abs(xv - x0) > 0.5:
            p.setBrush(QColor(theme.ACCENT if on else theme.TEXT_FAINT))
            p.drawRoundedRect(QRectF(min(x0, xv), cy - 2, abs(xv - x0), 4), 2, 2)
        p.setBrush(QColor(theme.TEXT_FAINT))
        p.drawRoundedRect(QRectF(x0 - 1, cy - 6, 2, 12), 1, 1)
        hover = self.underMouse() or self.isSliderDown()
        p.setBrush(QColor("#FFFFFF" if hover else "#F4F5F7") if on else QColor(theme.TEXT_FAINT))
        r = self.HANDLE / 2
        p.drawEllipse(QPointF(xv, cy), r, r)


def _caption(text: str) -> QLabel:
    lb = QLabel(text)
    lb.setObjectName("caption")
    return lb


def _card(symbol: str, title: str) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("editorCard")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(8)
    head = QHBoxLayout()
    head.setSpacing(8)
    ic = QLabel()
    ic.setPixmap(symbol_pixmap(symbol, 16, theme.TEXT_DIM, card.devicePixelRatioF()))
    ic.setFixedSize(16, 16)
    lb = QLabel(title)
    lb.setObjectName("cardTitle")
    head.addWidget(ic)
    head.addWidget(lb)
    head.addStretch(1)
    lay.addLayout(head)
    return card, lay


def _ms_label() -> QLabel:
    lb = QLabel("0 ms")
    lb.setObjectName("dim")
    lb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    lb.setMinimumWidth(QFontMetrics(lb.font()).horizontalAdvance("30000 ms") + 4)
    return lb


# --- Dialog -----------------------------------------------------------------------------

class AudioEditorDialog(QDialog):
    """Trim, fades, gain and normalize for one sound, with preview and export.

    `loader` (tests): an object with load()/cancel() and ready/failed signals; by default
    make_waveform_loader() builds soundboard.waveform.WaveformLoader."""

    def __init__(self, library, engine, sound_id: str, parent=None, *, loader=None):
        super().__init__(parent)
        theme.apply_theme()
        self._library = library
        self._engine = engine
        self._id = sound_id
        s = library.get(sound_id)
        if s is None:
            raise KeyError(sound_id)
        self._path = s.path
        self._name = s.name
        self._duration = 0                          # original length, known once the peaks load
        self._start = int(s.trim_start_ms)
        self._end: int | None = s.trim_end_ms       # None until the duration is known (= file end)
        self._fade_in = int(s.fade_in_ms)
        self._fade_out = int(s.fade_out_ms)
        self._gain_db = float(s.gain_db)
        self._normalize = bool(s.normalize)
        self._stored = {f: getattr(s, f) for f in EDIT_FIELDS}
        self._fx = {f: self._stored[f] for f in FX_FIELDS}   # pitch/speed/reverse/effect values
        self._initial = dict(self._stored)
        self._previewing = False
        self._in_engine_call = False
        self._last_pos: int | None = None
        self._pv_map: tuple | None = None    # timeline mapping of the playing preview (_mapping())
        self._exporting: str | None = None
        self._exported: str | None = None
        self._cleaned = False
        self._syncing = False
        self._can_preview = callable(getattr(engine, "preview", None))
        self._can_export = callable(getattr(engine, "export_edited", None))
        self._loader = None

        self.setObjectName("audioEditor")
        self.setWindowTitle(tr("Edit audio · {name}", name=s.name))
        self.setModal(True)
        self.setSizeGripEnabled(True)
        self.setMinimumSize(760, 500)
        self.resize(900, 540)
        self.setStyleSheet(self._local_style())

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)
        root.addLayout(self._build_header(s))
        root.addWidget(self._build_wave_area(), 1)
        root.addLayout(self._build_transport())
        root.addLayout(self._build_pages())
        root.addWidget(self._pages)
        root.addLayout(self._build_buttons())

        self._restart_timer = QTimer(self)
        self._restart_timer.setSingleShot(True)
        self._restart_timer.setInterval(PREVIEW_RESTART_MS)
        self._restart_timer.timeout.connect(self._restart_preview)

        # keyboard
        for seq, fn in ((QKeySequence(Qt.Key_Space), self._on_space),
                        (QKeySequence(Qt.Key_Home), lambda: self.jump("start")),
                        (QKeySequence(Qt.Key_End), lambda: self.jump("end")),
                        (QKeySequence("Ctrl+S"), self.save)):
            sc = QShortcut(seq, self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(fn)

        # engine
        self._engine_conns = []
        for sig_name, slot in (("preview_position", self._on_preview_position),
                               ("preview_stopped", self._on_preview_stopped),
                               ("preview_failed", self._on_preview_failed),
                               ("export_finished", self._on_export_finished)):
            sig = getattr(engine, sig_name, None)
            if sig is not None:
                try:
                    sig.connect(slot)
                    self._engine_conns.append((sig, slot))
                except (RuntimeError, TypeError, AttributeError):
                    pass

        # A mouse click must not give these the keyboard focus, or the next Space would act on
        # them instead of playing the preview; reached with Tab, Space still activates them.
        for w in (self.normalize_check, self.reverse_check, self.effect_combo, self.reset_btn,
                  self.export_btn, self.add_btn, self.cancel_btn, self.save_btn):
            w.setFocusPolicy(Qt.TabFocus)

        self._sync_widgets()
        self._sync_scroll()
        self._start_loading(loader)

    # ------------------------------------------------------------------ building
    @staticmethod
    def _local_style() -> str:
        return f"""
QDialog#audioEditor {{ background: {theme.CHROME}; }}
QFrame#editorCard {{ background: {theme.PANEL}; border-radius: 12px; }}
QDoubleSpinBox {{
    background: {theme.SURFACE_2}; color: {theme.TEXT};
    border: 1px solid transparent; border-radius: 8px; padding: 0px 8px; min-height: 30px;
    selection-background-color: {theme.ACCENT}; selection-color: {theme.ACCENT_TEXT};
}}
QDoubleSpinBox:hover {{ border-color: {theme.SURFACE_4}; }}
QDoubleSpinBox:focus {{ border-color: {theme.ACCENT}; }}
QDoubleSpinBox:disabled {{ color: {theme.TEXT_FAINT}; }}
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ subcontrol-origin: border; width: 0px; border: none; }}
QScrollBar#waveScroll:horizontal {{ height: 8px; background: transparent; margin: 0px 12px; }}
QScrollBar#waveScroll::handle:horizontal {{ background: {theme.SURFACE_3}; border-radius: 4px; min-width: 40px; }}
QScrollBar#waveScroll::handle:horizontal:hover {{ background: {theme.SURFACE_4}; }}
QScrollBar#waveScroll::handle:horizontal:disabled {{ background: transparent; }}
QScrollBar#waveScroll::add-line, QScrollBar#waveScroll::sub-line {{ width: 0px; height: 0px; }}
QScrollBar#waveScroll::add-page, QScrollBar#waveScroll::sub-page {{ background: transparent; }}
QLabel#value {{ font-weight: 600; }}
QLabel#videoNote {{ color: {theme.WARNING}; font-size: 12px; }}
QToolButton#chip:disabled {{ color: {theme.TEXT_FAINT}; background: {theme.SURFACE_2}; }}
"""

    def _build_header(self, s) -> QHBoxLayout:
        head = QHBoxLayout()
        head.setSpacing(12)
        icon = QLabel()
        icon.setFixedSize(42, 42)
        icon.setPixmap(render_sound_icon(s.id, s.name, s.icon, 42, 10, self.devicePixelRatioF()))
        head.addWidget(icon, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(1)
        self._title = QLabel(s.name)
        self._title.setObjectName("pageTitle")
        self._title.setStyleSheet("font-size: 17px;")
        col.addWidget(self._title)
        sub = QHBoxLayout()
        sub.setSpacing(10)
        self._file_label = QLabel(Path(s.path).name)
        self._file_label.setObjectName("caption")
        self._file_label.setToolTip(s.path)
        sub.addWidget(self._file_label)
        self._video_note = QLabel(video_note())
        self._video_note.setObjectName("videoNote")
        self._video_note.setVisible(is_video(s.path))
        sub.addWidget(self._video_note)
        sub.addStretch(1)
        col.addLayout(sub)
        head.addLayout(col, 1)
        self._orig_label = QLabel("")
        self._orig_label.setObjectName("caption")
        head.addWidget(self._orig_label, 0, Qt.AlignRight | Qt.AlignVCenter)
        return head

    def _build_wave_area(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.wave = WaveformView()
        self.wave.setMinimumHeight(170)
        lay.addWidget(self.wave, 1)
        self._scroll = QScrollBar(Qt.Horizontal)
        self._scroll.setObjectName("waveScroll")
        self._scroll.setCursor(Qt.PointingHandCursor)
        lay.addWidget(self._scroll)
        self.wave.selectionEdited.connect(lambda a, b: self._apply(start=a, end=b))
        self.wave.fadesEdited.connect(lambda a, b: self._apply(fade_in=a, fade_out=b))
        self.wave.seekRequested.connect(self._on_seek)
        self.wave.viewChanged.connect(self._sync_scroll)
        self._scroll.valueChanged.connect(lambda v: self.wave.set_view_start(v))
        return box

    def _build_transport(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        self._play = _PlayButton()
        self._play.set_playing(False)
        self._play.setEnabled(self._can_preview)
        if not self._can_preview:
            self._play.setToolTip(tr("Preview not available"))
        self._play.clicked.connect(self.toggle_preview)
        row.addWidget(self._play)
        col = QVBoxLayout()
        col.setSpacing(0)
        self._pos_label = QLabel(tr("Preview the result"))
        self._pos_label.setObjectName("value")
        col.addWidget(self._pos_label)
        hint = QLabel(tr("Space: play/stop · click the waveform: listen from that point"))
        hint.setObjectName("hint")
        col.addWidget(hint)
        row.addLayout(col)
        row.addStretch(1)
        zl = QLabel(tr("Zoom"))
        zl.setObjectName("hint")
        zl.setToolTip(tr("Mouse wheel on the waveform: zoom around the pointer"))
        row.addWidget(zl)
        self._zoom_out = QToolButton()
        self._zoom_out.setObjectName("chip")
        self._zoom_out.setText("−")
        self._zoom_out.setToolTip(tr("Zoom out"))
        self._zoom_in = QToolButton()
        self._zoom_in.setObjectName("chip")
        self._zoom_in.setText("+")
        self._zoom_in.setToolTip(tr("Zoom in"))
        self._zoom_label = QLabel("1x")
        self._zoom_label.setObjectName("dim")
        self._zoom_label.setAlignment(Qt.AlignCenter)
        self._zoom_label.setFixedWidth(30)
        for w in (self._zoom_out, self._zoom_in):
            w.setCursor(Qt.PointingHandCursor)
            w.setFixedSize(26, 24)
            w.setFocusPolicy(Qt.NoFocus)
        row.addWidget(self._zoom_out)
        row.addWidget(self._zoom_label)
        row.addWidget(self._zoom_in)
        self._zoom_in.clicked.connect(lambda: self.wave.zoom_in())
        self._zoom_out.clicked.connect(lambda: self.wave.zoom_out())
        return row

    def _time_spin(self) -> QDoubleSpinBox:
        sp = QDoubleSpinBox()
        sp.setDecimals(3)
        sp.setSingleStep(0.01)
        sp.setSuffix(" s")
        sp.setKeyboardTracking(False)
        sp.setButtonSymbols(QDoubleSpinBox.NoButtons)
        sp.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        sp.setMinimumWidth(96)
        sp.installEventFilter(self)
        return sp

    def _build_pages(self) -> QHBoxLayout:
        """The tab bar; the pages go in self._pages (Base: trim/fades/volume; Effects)."""
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.tabs = Segmented([("base", tr("Base"), tr("Trim, fades and volume")),
                               ("fx", tr("Effects"), tr("Pitch, speed, reverse and an effect"))])
        self.tabs.set_value("base")
        bar.addWidget(self.tabs)
        bar.addStretch(1)
        self._pages = QStackedWidget()
        for build in (self._build_controls, self._build_fx_controls):
            page = QWidget()
            lay = build()
            lay.setContentsMargins(0, 0, 0, 0)
            page.setLayout(lay)
            self._pages.addWidget(page)
        self.tabs.valueChanged.connect(self.show_tab)
        return bar

    def show_tab(self, name: str) -> None:
        self.tabs.set_value(name)
        self._pages.setCurrentIndex(1 if name == "fx" else 0)

    def current_tab(self) -> str:
        return "fx" if self._pages.currentIndex() == 1 else "base"

    def _build_fx_controls(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)

        def value_label(sample: str) -> QLabel:
            lb = QLabel()
            lb.setObjectName("dim")
            lb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            lb.setMinimumWidth(QFontMetrics(lb.font()).horizontalAdvance(sample) + 6)
            return lb

        def chip(text: str, tip: str) -> QToolButton:
            b = QToolButton()
            b.setObjectName("chip")
            b.setText(text)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            return b

        # pitch (+ reverse)
        card, lay = _card("music", tr("Pitch"))
        lo, hi = PITCH_RANGE
        line = QHBoxLayout()
        line.setSpacing(8)
        self.pitch_slider = _JumpSlider(0)
        self.pitch_slider.setRange(int(lo * 2), int(hi * 2))      # half semitones
        self.pitch_slider.setSingleStep(1)
        self.pitch_slider.setPageStep(2)
        self.pitch_slider.setMinimumWidth(100)
        self.pitch_slider.setToolTip(tr("Pitch in semitones; the speed stays (double click: 0)"))
        self._pitch_label = value_label(self._semitones_text(-11.5))
        self.pitch_reset = chip("0", tr("Original pitch"))
        line.addWidget(self.pitch_slider, 1)
        line.addWidget(self._pitch_label)
        line.addWidget(self.pitch_reset)
        lay.addLayout(line)
        lay.addSpacing(2)
        self.reverse_check = QCheckBox(tr("Reverse"))
        self.reverse_check.setToolTip(tr("Plays the kept part backwards"))
        self.reverse_check.setCursor(Qt.PointingHandCursor)
        lay.addWidget(self.reverse_check)
        lay.addStretch(1)
        row.addWidget(card, 12)
        self.pitch_slider.valueChanged.connect(lambda v: self._apply(fx={"pitch_semitones": v / 2.0}))
        self.pitch_reset.clicked.connect(lambda: self._apply(fx={"pitch_semitones": 0.0}))
        self.reverse_check.toggled.connect(lambda on: self._apply(fx={"reverse": bool(on)}))

        # speed
        card, lay = _card("fastforward", tr("Speed"))
        lo, hi = SPEED_RANGE
        line = QHBoxLayout()
        line.setSpacing(8)
        self.speed_slider = _JumpSlider(100)
        self.speed_slider.setRange(int(round(lo * 100)), int(round(hi * 100)))   # percent
        self.speed_slider.setSingleStep(5)
        self.speed_slider.setPageStep(25)
        self.speed_slider.setMinimumWidth(100)
        self.speed_slider.setToolTip(tr("Speed; the pitch stays (double click: 1×)"))
        self._speed_label = value_label(self._speed_text(1.25))
        self.speed_reset = chip("1×", tr("Original speed"))
        line.addWidget(self.speed_slider, 1)
        line.addWidget(self._speed_label)
        line.addWidget(self.speed_reset)
        lay.addLayout(line)
        self._result_hint = QLabel("")
        self._result_hint.setObjectName("hint")
        lay.addWidget(self._result_hint)
        lay.addStretch(1)
        row.addWidget(card, 12)
        self.speed_slider.valueChanged.connect(lambda v: self._apply(fx={"speed": v / 100.0}))
        self.speed_reset.clicked.connect(lambda: self._apply(fx={"speed": 1.0}))

        # effect
        card, lay = _card("sliders", tr("Effect"))
        self.effect_combo = QComboBox()
        self.effect_combo.setCursor(Qt.PointingHandCursor)
        for key in ("", *EFFECTS):
            self.effect_combo.addItem(effect_label(key), key)
        self.effect_combo.setToolTip(tr("One effect, mixed with the sound by its intensity"))
        lay.addWidget(self.effect_combo)
        line = QHBoxLayout()
        line.setSpacing(8)
        self.amount_slider = _JumpSlider(0)
        self.amount_slider.setRange(0, 100)
        self.amount_slider.setSingleStep(1)
        self.amount_slider.setPageStep(10)
        self.amount_slider.setMinimumWidth(100)
        self.amount_slider.setToolTip(tr("Intensity (double click: 0 %)"))
        self._amount_label = value_label("100 %")
        line.addWidget(_caption(tr("Intensity")))
        line.addWidget(self.amount_slider, 1)
        line.addWidget(self._amount_label)
        lay.addLayout(line)
        lay.addStretch(1)
        row.addWidget(card, 14)
        self.effect_combo.currentIndexChanged.connect(self._on_effect_chosen)
        self.amount_slider.valueChanged.connect(lambda v: self._apply(fx={"effect_amount": int(v)}))
        return row

    def _on_effect_chosen(self, index: int) -> None:
        name = self.effect_combo.itemData(index) or ""
        fx = {"effect": name}
        if not name:
            fx["effect_amount"] = 0                          # "None": nothing left behind
        elif self._fx["effect_amount"] == 0:
            fx["effect_amount"] = DEFAULT_EFFECT_AMOUNT     # audible right away
        self._apply(fx=fx)

    def _semitones_text(self, st: float) -> str:
        value = self.locale().toString(abs(st), "f", 0 if st == int(st) else 1)
        sign = "+" if st > 0 else ("−" if st < 0 else "")
        return tr("{value} semitones", value=sign + value)

    def _speed_text(self, speed: float) -> str:
        text = self.locale().toString(float(speed), "f", 2)
        point = self.locale().decimalPoint()
        if point in text:
            text = text.rstrip("0").rstrip(point)
        return text + "×"

    def _fx_active(self) -> bool:
        e = effective_edits(self._fx)
        return any(e[f] != EDIT_DEFAULTS[f] for f in FX_FIELDS)

    def _result_ms(self) -> int | None:
        """Length of the edited result (ms), once the file length is known."""
        if not self._trim_ready():
            return None
        return result_length_ms(self._fx, self._end - self._start)

    # --- original timeline <-> position in the edited result (speed, reverse)
    def _mapping(self) -> tuple:
        """What the mapping depends on. A playing preview keeps the one it started with: an edit
        only takes effect when the preview restarts (debounced), until then the engine still
        reports positions of the old result."""
        return (self._trim_ready(), self._start, self._end, float(self._fx["speed"]),
                bool(self._fx["reverse"]))

    def _result_offset(self, orig_ms: int, m: tuple | None = None) -> int:
        """Position in the result (ms from its start) of an original-file position."""
        ready, start, end, speed, reverse = m or self._mapping()
        if not ready:
            return max(0, int(orig_ms))
        orig = max(start, min(int(orig_ms), end))
        return int(round(((end - orig) if reverse else (orig - start)) / speed))

    def _orig_ms(self, offset_ms: int, m: tuple | None = None) -> int:
        """Original-file position heard at `offset_ms` into the result (the echo tail: the end)."""
        ready, start, end, speed, reverse = m or self._mapping()
        if not ready:
            return max(0, int(offset_ms))
        span = max(0, min(int(round(offset_ms * speed)), end - start))
        return end - span if reverse else start + span

    def _build_controls(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)

        # trim
        card, lay = _card("scissors", tr("Trim"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        self.start_spin = self._time_spin()
        self.start_spin.setToolTip(tr("Start of the part to keep (seconds)"))
        self.end_spin = self._time_spin()
        self.end_spin.setToolTip(tr("End of the part to keep (seconds)"))
        self._len_label = QLabel("—")
        self._len_label.setObjectName("value")
        self._len_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        grid.addWidget(_caption(tr("Start")), 0, 0)
        grid.addWidget(self.start_spin, 0, 1)
        grid.addWidget(_caption(tr("End")), 1, 0)
        grid.addWidget(self.end_spin, 1, 1)
        grid.addWidget(_caption(tr("Length")), 2, 0)
        grid.addWidget(self._len_label, 2, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        lay.addStretch(1)
        row.addWidget(card, 10)
        self.start_spin.valueChanged.connect(lambda v: self._apply(start=int(round(v * 1000))))
        self.end_spin.valueChanged.connect(lambda v: self._apply(end=int(round(v * 1000))))

        # fades
        card, lay = _card("sounds", tr("Fades"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self.fade_in_slider = _JumpSlider(0)
        self.fade_in_slider.setToolTip(tr("Fade in (double click: none)"))
        self.fade_out_slider = _JumpSlider(0)
        self.fade_out_slider.setToolTip(tr("Fade out (double click: none)"))
        self._fade_in_label = _ms_label()
        self._fade_out_label = _ms_label()
        for sl in (self.fade_in_slider, self.fade_out_slider):
            sl.setSingleStep(10)
            sl.setPageStep(100)
            sl.setMinimumWidth(110)
        grid.addWidget(_caption(tr("In")), 0, 0)
        grid.addWidget(self.fade_in_slider, 0, 1)
        grid.addWidget(self._fade_in_label, 0, 2)
        grid.addWidget(_caption(tr("Out")), 1, 0)
        grid.addWidget(self.fade_out_slider, 1, 1)
        grid.addWidget(self._fade_out_label, 1, 2)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        self._fade_hint = QLabel(tr("Maximum: half the selection"))
        self._fade_hint.setObjectName("hint")
        lay.addWidget(self._fade_hint)
        lay.addStretch(1)
        row.addWidget(card, 13)
        self.fade_in_slider.valueChanged.connect(lambda v: self._apply(fade_in=v))
        self.fade_out_slider.valueChanged.connect(lambda v: self._apply(fade_out=v))

        # volume
        card, lay = _card("speaker", tr("Volume"))
        lo, hi = EDIT_GAIN_RANGE
        gain_row = QHBoxLayout()
        gain_row.setSpacing(8)
        self.gain_slider = _GainSlider()
        self.gain_slider.setRange(int(lo * 10), int(hi * 10))
        self.gain_slider.setSingleStep(5)
        self.gain_slider.setPageStep(10)
        self.gain_slider.setMinimumWidth(100)
        self.gain_slider.setToolTip(tr("Gain (double click: 0 dB)"))
        self.gain_spin = QDoubleSpinBox()
        self.gain_spin.setRange(lo, hi)
        self.gain_spin.setDecimals(1)
        self.gain_spin.setSingleStep(0.5)
        self.gain_spin.setSuffix(" dB")
        self.gain_spin.setKeyboardTracking(False)
        self.gain_spin.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.gain_spin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.gain_spin.setFixedWidth(78)
        self.gain_spin.installEventFilter(self)
        self.gain_reset = QToolButton()
        self.gain_reset.setObjectName("chip")
        self.gain_reset.setText("0 dB")
        self.gain_reset.setToolTip(tr("No gain"))
        self.gain_reset.setCursor(Qt.PointingHandCursor)
        lay.addWidget(_caption(tr("Gain")))
        gain_row.addWidget(self.gain_slider, 1)
        gain_row.addWidget(self.gain_spin)
        gain_row.addWidget(self.gain_reset)
        lay.addLayout(gain_row)
        lay.addSpacing(2)
        self.normalize_check = QCheckBox(tr("Normalize"))
        peak = f"{NORMALIZE_PEAK_DB:g}".replace("-", "−")
        self.normalize_check.setToolTip(tr("Brings the peak to {peak} dB", peak=peak))
        self.normalize_check.setCursor(Qt.PointingHandCursor)
        lay.addWidget(self.normalize_check)
        lay.addStretch(1)
        row.addWidget(card, 14)
        self.gain_slider.valueChanged.connect(lambda v: self._apply(gain=v / 10.0))
        self.gain_spin.valueChanged.connect(lambda v: self._apply(gain=v))
        self.gain_reset.clicked.connect(lambda: self._apply(gain=0.0))
        self.normalize_check.toggled.connect(lambda on: self._apply(normalize=bool(on)))
        return row

    def _build_buttons(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.reset_btn = QPushButton(tr("Restore original"))
        self.reset_btn.setIcon(symbol_icon("restart", theme.TEXT_DIM))
        self.reset_btn.setToolTip(tr("Undo every edit: trim, fades, volume and effects"))
        self.export_btn = QPushButton(tr("Export…"))
        self.export_btn.setIcon(symbol_icon("folder", theme.TEXT_DIM))
        self.export_btn.setToolTip(tr("Save the result to a new file (the original doesn't change)"))
        self.export_btn.setEnabled(self._can_export)
        for b in (self.reset_btn, self.export_btn):
            b.setIconSize(QSize(16, 16))
            b.setCursor(Qt.PointingHandCursor)
        row.addWidget(self.reset_btn)
        row.addWidget(self.export_btn)
        row.addSpacing(6)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        row.addWidget(self.status, 1)
        self.add_btn = QPushButton(tr("Add to the soundboard"))
        self.add_btn.setObjectName("link")
        self.add_btn.setStyleSheet(f"color: {theme.ACCENT}; font-weight: 600;")
        self.add_btn.setCursor(Qt.PointingHandCursor)
        self.add_btn.hide()
        row.addWidget(self.add_btn)
        self.cancel_btn = QPushButton(tr("Cancel"))
        self.save_btn = QPushButton(tr("Save"))
        self.save_btn.setObjectName("primary")
        self.save_btn.setToolTip(tr("Save the changes (Ctrl+S)"))
        for b in (self.reset_btn, self.export_btn, self.add_btn, self.cancel_btn, self.save_btn):
            b.setAutoDefault(False)
            b.setDefault(False)
        self.cancel_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.setMinimumWidth(96)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.save_btn)
        self.reset_btn.clicked.connect(self.reset_to_original)
        self.export_btn.clicked.connect(self.export)
        self.add_btn.clicked.connect(self._add_exported)
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn.clicked.connect(self.save)
        return row

    # ------------------------------------------------------------------ loading
    def _start_loading(self, loader) -> None:
        self.wave.set_loading()
        key = _cache_key(self._path)
        if key is not None and key in _PEAK_CACHE:
            peaks, dur = _PEAK_CACHE[key]
            self._loader = None
            QTimer.singleShot(0, self, lambda: self._on_peaks(peaks, dur, cache=False))
            return
        if not os.path.isfile(self._path):
            self._loader = None
            msg = tr("File not found: {path}", path=self._path)
            QTimer.singleShot(0, self, lambda: self._on_peaks_failed(msg))
            return
        try:
            self._loader = loader if loader is not None else make_waveform_loader(self)
        except Exception as exc:  # waveform module missing or broken
            self._loader = None
            msg = tr("Waveform not available ({error})", error=exc)
            QTimer.singleShot(0, self, lambda: self._on_peaks_failed(msg))
            return
        self._loader.ready.connect(self._on_peaks)
        self._loader.failed.connect(self._on_peaks_failed)
        self._loader.load(self._path)

    def _on_peaks(self, peaks, duration_ms, cache: bool = True) -> None:
        if self._cleaned:
            return
        duration_ms = int(duration_ms or 0)
        if not peaks or duration_ms <= 0:
            self._on_peaks_failed(tr("The file contains no audio"))
            return
        if cache:
            key = _cache_key(self._path)
            if key is not None:
                _PEAK_CACHE[key] = (list(peaks), duration_ms)
                while len(_PEAK_CACHE) > _PEAK_CACHE_MAX:
                    _PEAK_CACHE.pop(next(iter(_PEAK_CACHE)))
        self._duration = duration_ms
        self.wave.set_peaks(peaks, duration_ms)
        self._orig_label.setText(tr("Original {time}", time=format_time(duration_ms, 2)))
        # stored values, fitted to the real length (also the reference for "unsaved changes")
        self._initial = self._fitted(self._stored)
        # values the user may already have changed while loading (gain/normalize) are kept
        st, en, fi, fo = self._fit_trim(self._start, self._end, self._fade_in, self._fade_out)
        self._start, self._end, self._fade_in, self._fade_out = st, en, fi, fo
        self._sync_widgets()

    def _on_peaks_failed(self, message: str) -> None:
        if self._cleaned:
            return
        self._duration = 0
        self.wave.set_error(message or tr("Unknown error"))
        self._sync_widgets()

    def _fit_trim(self, start, end, fade_in, fade_out):
        dur = self._duration
        if dur < MIN_SELECTION_MS:
            return 0, dur, 0, 0
        end = dur if end is None else max(MIN_SELECTION_MS, min(int(end), dur))
        start = max(0, min(int(start), end - MIN_SELECTION_MS))
        fi, fo = WaveformView.clamp_fades(start, end, fade_in, fade_out)
        return start, end, fi, fo

    def _fitted(self, edits: dict) -> dict:
        st, en, fi, fo = self._fit_trim(edits["trim_start_ms"], edits["trim_end_ms"],
                                        edits["fade_in_ms"], edits["fade_out_ms"])
        out = self._edits_from(st, en, fi, fo, edits["gain_db"], edits["normalize"])
        out.update({f: edits[f] for f in FX_FIELDS})   # the stored effects, not the current ones
        return out

    # ------------------------------------------------------------------ model
    def _edits_from(self, start, end, fade_in, fade_out, gain_db, normalize) -> dict:
        if self._duration and end is not None and end >= self._duration:
            end = None                       # until the end of the file
        return {
            "trim_start_ms": int(start),
            "trim_end_ms": None if end is None else int(end),
            "fade_in_ms": int(fade_in),
            "fade_out_ms": int(fade_out),
            "gain_db": round(float(gain_db), 2),
            "normalize": bool(normalize),
            **self._fx,
        }

    def edits(self) -> dict:
        """Current (unsaved) values of the EDIT_FIELDS, as Save would write them."""
        return self._edits_from(self._start, self._end, self._fade_in, self._fade_out,
                                self._gain_db, self._normalize)

    def is_dirty(self) -> bool:
        self._commit_fields()
        return effective_edits(self.edits()) != effective_edits(self._initial)

    def _commit_fields(self) -> None:
        """Apply a value still being typed in a field (Ctrl+S / Space while the field has focus)."""
        for sp in (self.start_spin, self.end_spin, self.gain_spin):
            if sp.isEnabled() and sp.hasFocus():
                sp.interpretText()

    def _trim_ready(self) -> bool:
        return self._duration >= MIN_SELECTION_MS and self._end is not None

    def _apply(self, start=None, end=None, fade_in=None, fade_out=None, gain=None, normalize=None,
               fx: dict | None = None) -> None:
        """Single entry point for every edit: constrain, store, refresh widgets, restart preview.
        `fx`: some of FX_FIELDS (validated and clamped like Library.update_sound does)."""
        if self._syncing:
            return
        before = self.edits()
        for key, value in (fx or {}).items():
            try:
                self._fx[key] = _edit_value(key, value, self._fx[key])
            except ValueError:
                pass
        if self._trim_ready():
            if start is not None:
                self._start = max(0, min(int(start), self._end - MIN_SELECTION_MS))
            if end is not None:
                self._end = min(self._duration, max(int(end), self._start + MIN_SELECTION_MS))
            fi = self._fade_in if fade_in is None else fade_in
            fo = self._fade_out if fade_out is None else fade_out
            self._fade_in, self._fade_out = WaveformView.clamp_fades(self._start, self._end, fi, fo)
        if gain is not None:
            lo, hi = EDIT_GAIN_RANGE
            self._gain_db = round(max(lo, min(hi, float(gain))), 1)
        if normalize is not None:
            self._normalize = bool(normalize)
        self._sync_widgets()
        if self.edits() != before:
            self._clear_status_if_error()
            if self._previewing:
                self._restart_timer.start()

    def _sync_widgets(self) -> None:
        self._syncing = True
        try:
            ready = self._trim_ready()
            for w in (self.start_spin, self.end_spin, self.fade_in_slider, self.fade_out_slider):
                w.setEnabled(ready)
            if ready:
                dur_s = self._duration / 1000.0
                self.start_spin.setSpecialValueText("")
                self.end_spin.setSpecialValueText("")
                self.start_spin.setRange(0.0, (self._duration - MIN_SELECTION_MS) / 1000.0)
                self.end_spin.setRange(MIN_SELECTION_MS / 1000.0, dur_s)
                self.start_spin.setValue(self._start / 1000.0)
                self.end_spin.setValue(self._end / 1000.0)
                sel = self._end - self._start
                half = min(sel // 2, MAX_FADE_MS)
                for sl in (self.fade_in_slider, self.fade_out_slider):
                    sl.setRange(0, half)
                self.fade_in_slider.setValue(self._fade_in)
                self.fade_out_slider.setValue(self._fade_out)
                self._len_label.setText(self._seconds(sel))
                self._fade_hint.setText(tr("Maximum: half the selection ({ms} ms)", ms=half))
                self.wave.set_edits(self._start, self._end, self._fade_in, self._fade_out)
            else:
                # length unknown: show the stored values, "—" for "not set / file end"
                for sp, ms in ((self.start_spin, self._start), (self.end_spin, self._end or 0)):
                    sp.setSpecialValueText("—")
                    sp.setRange(0.0, 1e6)
                    sp.setValue(ms / 1000.0)
                self._len_label.setText("—")
                self.fade_in_slider.setRange(0, max(self._fade_in, 0))
                self.fade_out_slider.setRange(0, max(self._fade_out, 0))
                self.fade_in_slider.setValue(self._fade_in)
                self.fade_out_slider.setValue(self._fade_out)
            self._fade_in_label.setText(f"{self._fade_in} ms")
            self._fade_out_label.setText(f"{self._fade_out} ms")
            self.gain_slider.setValue(int(round(self._gain_db * 10)))
            self.gain_spin.setValue(self._gain_db)
            self.gain_reset.setEnabled(self._gain_db != 0.0)
            self.normalize_check.setChecked(self._normalize)
            self.wave.set_gain_linear(self._display_gain())
            self._sync_fx_widgets()
        finally:
            self._syncing = False

    def _sync_fx_widgets(self) -> None:
        fx = self._fx
        st, speed, name, amount = fx["pitch_semitones"], fx["speed"], fx["effect"], fx["effect_amount"]
        self.pitch_slider.setValue(int(round(st * 2)))
        self._pitch_label.setText(self._semitones_text(st))
        self.pitch_reset.setEnabled(st != 0.0)
        self.reverse_check.setChecked(bool(fx["reverse"]))
        self.speed_slider.setValue(int(round(speed * 100)))
        self._speed_label.setText(self._speed_text(speed))
        self.speed_reset.setEnabled(speed != 1.0)
        index = self.effect_combo.findData(name)
        self.effect_combo.setCurrentIndex(max(0, index))
        self.amount_slider.setEnabled(bool(name))
        self.amount_slider.setValue(int(amount))
        self._amount_label.setText(f"{int(amount)} %" if name else "—")
        tab = self.tabs.button("fx")
        if tab is not None:   # a dot: there are effects even while the Base tab is shown
            tab.setText(tr("Effects") + (" •" if self._fx_active() else ""))
        result = self._result_ms()
        self._result_hint.setText(tr("Result: {length}", length=self._seconds(result))
                                  if result is not None else "")
        if self._duration:
            text = tr("Original {time}", time=format_time(self._duration, 2))
            if result is not None and result != self._end - self._start:
                text += "  ·  " + tr("Result {time}", time=format_time(result, 2))
            self._orig_label.setText(text)

    def _seconds(self, ms: int) -> str:
        return self.locale().toString(ms / 1000.0, "f", 3) + " s"

    def _display_gain(self) -> float:
        g = db_to_linear(self._gain_db)
        if self._normalize and self._trim_ready():
            peak = self.wave.peak_between(self._start, self._end)
            if peak > 1e-6:
                g *= db_to_linear(NORMALIZE_PEAK_DB) / peak
        return g

    def reset_to_original(self) -> None:
        """Clears every edit in the dialog (the library changes only on Save)."""
        neutral = {f: EDIT_DEFAULTS[f] for f in FX_FIELDS}
        fx_changed, self._fx = self._fx != neutral, neutral
        if fx_changed and self._previewing:
            self._restart_timer.start()      # _apply only notices the fields it sets
        self._apply(gain=0.0, normalize=False)
        if self._trim_ready():
            self._fade_in = self._fade_out = 0
            self._apply(start=0, end=self._duration, fade_in=0, fade_out=0)
        else:
            self._start, self._end, self._fade_in, self._fade_out = 0, None, 0, 0
            self._sync_widgets()
            if self._previewing:
                self._restart_timer.start()

    # ------------------------------------------------------------------ preview
    def is_previewing(self) -> bool:
        return self._previewing

    def _on_space(self) -> None:
        """Space plays/stops the preview, unless a button, check box, tab or the effect menu has
        the keyboard focus: then it acts on it, as Space does everywhere else."""
        fw = self.focusWidget()
        if isinstance(fw, QComboBox) and fw.isEnabled():
            fw.showPopup()
        elif isinstance(fw, QAbstractButton) and fw is not self._play and fw.isEnabled():
            fw.click()
        else:
            self.toggle_preview()

    def toggle_preview(self) -> None:
        if self._previewing:
            self.stop_preview()
        else:
            self.start_preview(None)

    def start_preview(self, orig_ms: int | None = None) -> None:
        """Preview the edited result from `orig_ms` (original timeline; None or outside the
        selection = the beginning of the result, which is the selection END when reversed)."""
        if not self._can_preview or self._cleaned:
            return
        self._commit_fields()
        self._restart_timer.stop()
        offset = 0
        if orig_ms is not None and self._trim_ready() and self._start <= orig_ms < self._end - 1:
            offset = self._result_offset(orig_ms)
            if offset >= round((self._end - self._start) / float(self._fx["speed"])) - 1:
                offset = 0       # at the end of the result (reversed: the selection start)
        self._pv_map = self._mapping()
        self._in_engine_call = True
        try:
            self._engine.preview(self._path, self.edits(), int(offset))
        except Exception as exc:
            self._in_engine_call = False
            self._set_previewing(False)
            self._set_status(tr("Preview failed: {error}", error=exc), "error")
            return
        self._in_engine_call = False
        self._last_pos = self._orig_ms(offset)
        self._set_previewing(True)
        self.wave.set_playhead(self._last_pos, True)

    def stop_preview(self) -> None:
        self._restart_timer.stop()
        if not self._previewing:
            return
        self._set_previewing(False)
        try:
            self._engine.stop_preview()
        except Exception:
            pass
        self.wave.set_playhead(self._last_pos, False)

    def _restart_preview(self) -> None:
        if self._previewing:
            self.start_preview(self._last_pos)

    def _set_previewing(self, on: bool) -> None:
        self._previewing = on
        self._play.set_playing(on)
        self._update_pos_label()

    def _update_pos_label(self) -> None:
        if self._previewing and self._last_pos is not None:
            self._pos_label.setText(tr("Preview  {time}", time=format_time(self._last_pos, 1)))
        else:
            self._pos_label.setText(tr("Preview the result"))

    def _on_preview_position(self, ms: int) -> None:
        if not self._previewing:
            return
        # the engine reports trim start + the position in the result it is playing
        m = self._pv_map or self._mapping()
        self._last_pos = self._orig_ms(int(ms) - (m[1] if m[0] else 0), m)
        self.wave.set_playhead(self._last_pos, True)
        self._update_pos_label()

    def _on_preview_stopped(self) -> None:
        if self._in_engine_call or not self._previewing:
            return       # emitted because we replaced the running preview
        if self._restart_timer.isActive():
            return       # a restart is pending: keep the previewing state
        self._set_previewing(False)
        self.wave.set_playhead(self._last_pos, False)

    def _on_preview_failed(self, message: str) -> None:
        if self._previewing or self._in_engine_call:
            self._set_status(tr("Preview failed: {error}", error=message), "error")

    def _on_seek(self, ms: int) -> None:
        if self._can_preview:
            self.start_preview(ms)
        else:
            self._last_pos = ms
            self.wave.set_playhead(ms, False)

    def jump(self, where: str) -> None:
        """Home/End: move the playhead to the selection start/end (restarting/stopping the preview)."""
        if self._trim_ready():   # start/end of the RESULT (mirrored when reversed)
            first, last = self._orig_ms(0), self._orig_ms(self._result_ms())
            target = first if where == "start" else last
        else:
            target = 0 if where == "start" else (self._duration or 0)
        if where == "start" and self._previewing:
            self.start_preview(None)
            return
        if where == "end" and self._previewing:
            self.stop_preview()
        self._last_pos = target
        self.wave.set_playhead(target, False)

    # ------------------------------------------------------------------ export
    def _default_export_path(self) -> str:
        safe = "".join("-" if c in '/\\:*?"<>|' else c for c in self._name).strip() or tr("sound")
        return str(Path(self._path).parent / (tr("{name} (edited)", name=safe) + ".mp3"))

    def ask_export_path(self) -> str | None:
        """Save-as dialog (tests replace this method)."""
        filters = [f"{label} (*.{ext})" for ext, label in EXPORT_FORMATS]
        path, chosen = QFileDialog.getSaveFileName(self, tr("Export edited audio"),
                                                   self._default_export_path(), ";;".join(filters))
        if not path:
            return None
        ext = Path(path).suffix.lower().lstrip(".")
        if ext not in {e for e, _ in EXPORT_FORMATS}:
            for e, label in EXPORT_FORMATS:
                if chosen.startswith(label):
                    path += "." + e
                    break
            else:
                path += ".mp3"
        return path

    def export(self) -> None:
        if not self._can_export or self._exporting:
            return
        self._commit_fields()
        dest = self.ask_export_path()
        if not dest:
            return
        dest = os.path.abspath(dest)
        if dest == os.path.abspath(self._path):
            self._set_status(tr("Choose a file other than the original."), "error")
            return
        self._exporting = dest
        self._exported = None
        self.add_btn.hide()
        self.export_btn.setEnabled(False)
        self.export_btn.setText(tr("Exporting…"))
        self._set_status(tr("Exporting “{name}”…", name=Path(dest).name), "busy")
        try:
            self._engine.export_edited(self._path, self.edits(), dest)
        except Exception as exc:
            self._on_export_finished(dest, str(exc) or tr("unknown error"))

    def _on_export_finished(self, dest_path: str, error: str) -> None:
        if not self._exporting or os.path.abspath(dest_path) != self._exporting:
            return
        self._exporting = None
        self.export_btn.setEnabled(self._can_export)
        self.export_btn.setText(tr("Export…"))
        name = Path(dest_path).name
        if error:
            self._set_status(tr("Export failed: {error}", error=error), "error")
            return
        self._exported = dest_path
        self._set_status(tr("Exported “{name}”", name=name), "ok")
        self.add_btn.show()

    def _add_exported(self) -> None:
        if not self._exported:
            return
        try:
            snd = self._library.add_sound(self._exported)
        except (ValueError, OSError) as exc:
            self._set_status(tr("Couldn't add it: {error}", error=exc), "error")
            return
        self.add_btn.hide()
        self._exported = None
        self._set_status(tr("“{name}” added to the soundboard", name=snd.name), "ok")

    # ------------------------------------------------------------------ status line
    def _set_status(self, text: str, level: str = "info") -> None:
        color = {"error": theme.DANGER, "ok": theme.SUCCESS, "busy": theme.TEXT_DIM}.get(level, theme.TEXT_DIM)
        self.status.setStyleSheet(f"color: {color}; font-size: 12px;")
        self.status.setText(text)
        self.status.setProperty("level", level)

    def _clear_status_if_error(self) -> None:
        if self.status.property("level") == "error" and not self._exporting:
            self._set_status("")

    def status_text(self) -> str:
        return self.status.text()

    # ------------------------------------------------------------------ save / close
    def save(self) -> None:
        if self._cleaned:
            return
        self._commit_fields()
        try:
            self._library.update_sound(self._id, **self.edits())
        except KeyError:
            self._set_status(tr("The sound no longer exists."), "error")
            return
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        self.accept()

    def confirm_discard(self) -> bool:
        """Ask before throwing away unsaved changes (tests replace this method)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.NoIcon)
        box.setWindowTitle(tr("Unsaved changes"))
        box.setText(tr("Close without saving the changes?"))
        box.setInformativeText(tr("Trim, fades, volume and effects will go back to how they were."))
        discard = box.addButton(tr("Discard changes"), QMessageBox.DestructiveRole)
        discard.setObjectName("danger")
        keep = box.addButton(tr("Keep editing"), QMessageBox.RejectRole)
        box.setDefaultButton(keep)
        box.setEscapeButton(keep)
        box.exec()
        return box.clickedButton() is discard

    def reject(self) -> None:
        if not self._cleaned and self.is_dirty():
            was = self._previewing
            if was:
                self.stop_preview()
            if not self.confirm_discard():
                return
        super().reject()

    def done(self, r) -> None:
        self._cleanup()
        super().done(r)

    def closeEvent(self, e):
        super().closeEvent(e)      # QDialog: close -> reject() (may ask and ignore the event)
        if e.isAccepted():
            self._cleanup()

    def hideEvent(self, e):
        if self._previewing:
            self.stop_preview()
        super().hideEvent(e)

    def _cleanup(self) -> None:
        """Stop everything this dialog started; safe to call more than once."""
        if self._cleaned:
            return
        self._restart_timer.stop()
        if self._previewing:
            self.stop_preview()
        self._cleaned = True
        for sig, slot in self._engine_conns:
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._engine_conns = []
        if self._loader is not None:
            try:
                self._loader.ready.disconnect(self._on_peaks)
                self._loader.failed.disconnect(self._on_peaks_failed)
            except (RuntimeError, TypeError):
                pass
            try:
                self._loader.cancel()
            except Exception:
                pass

    # ------------------------------------------------------------------ events
    def showEvent(self, e):
        super().showEvent(e)
        self._play.setFocus(Qt.OtherFocusReason)   # so Space reaches the shortcut, not a field

    def eventFilter(self, obj, ev):
        # spin boxes would swallow Space as text: let it reach the play/stop shortcut
        if ev.type() == QEvent.ShortcutOverride and ev.key() == Qt.Key_Space:
            ev.ignore()
            return True
        return super().eventFilter(obj, ev)

    def _sync_scroll(self) -> None:
        w = self.wave
        dur = w.duration()
        vl = int(w.view_length())
        self._scroll.blockSignals(True)
        self._scroll.setRange(0, max(0, dur - vl))
        self._scroll.setPageStep(max(1, vl))
        self._scroll.setSingleStep(max(1, vl // 10))
        self._scroll.setValue(int(round(w.view_start())))
        self._scroll.setEnabled(w.zoom() > 1)
        self._scroll.blockSignals(False)
        z = w.zoom()
        self._zoom_label.setText(f"{z}x")
        ready = w.state() == "ready"
        self._zoom_in.setEnabled(ready and z < ZOOM_LEVELS[-1])
        self._zoom_out.setEnabled(ready and z > ZOOM_LEVELS[0])
