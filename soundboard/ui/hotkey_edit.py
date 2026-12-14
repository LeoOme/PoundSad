"""Global hotkey UI: key-combination capture widget, keycap painting and the bridge to the
HotkeyController (soundboard/hotkeys.py).

Capture rules (HotkeyEdit):
- click (or Enter/Space when focused) starts capturing: the widget takes focus, grabs the keyboard
  and asks the controller to block KDE's global shortcuts (``set_capturing(True)``) so keys that are
  already bound reach us instead of firing;
- Esc cancels, Backspace/Delete clears the binding, modifier-only presses just update the preview;
- the first non-modifier key, with the modifiers held, is validated and committed;
- focus-out, window deactivation, hide, destruction and the controller's 15 s safety unblock
  (``capture_timed_out``) cancel; every exit path calls ``set_capturing(False)`` exactly once.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QKeyCombination, QObject, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QWidget

from ..config import normalize_hotkey
from ..i18n import tr
from . import theme
from .icons import draw_symbol


# User-facing texts: functions, because tr() must never run at import time.
def placeholder_text() -> str:
    return tr("Add shortcut")


def capture_text() -> str:
    return tr("Press keys…")


def lone_key_warning_text() -> str:
    return tr("Without a modifier this key will no longer work for typing")


def lone_control_warning_text() -> str:
    return tr("Without a modifier this key will no longer work in other apps")


def altgr_error_text() -> str:
    return tr("AltGr can't be used in shortcuts: use Ctrl, Alt, Shift or Meta")


def unavailable_text() -> str:
    return tr("Global shortcuts are not available on this system")


_PORTABLE = QKeySequence.SequenceFormat.PortableText

# Keys that never complete a combination on their own.
_MODIFIER_KEYS = {
    int(k) for k in (
        Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_AltGr, Qt.Key_Super_L,
        Qt.Key_Super_R, Qt.Key_Hyper_L, Qt.Key_Hyper_R, Qt.Key_Mode_switch, Qt.Key_CapsLock,
        Qt.Key_NumLock, Qt.Key_unknown, 0,
    )
}
_ALTGR_KEYS = {int(Qt.Key_AltGr), int(Qt.Key_Mode_switch)}

# Keys with which Shift is a real modifier (same list as KDE's KKeySequenceRecorder): for every
# other key Shift only selects the symbol (Shift+1 -> "!"), so it is dropped from the combination,
# matching how KDE records and matches global shortcuts.
_SHIFT_OK = {
    int(k) for k in (
        Qt.Key_Return, Qt.Key_Space, Qt.Key_Backspace, Qt.Key_Tab, Qt.Key_Backtab, Qt.Key_Escape,
        Qt.Key_Print, Qt.Key_ScrollLock, Qt.Key_Pause, Qt.Key_PageUp, Qt.Key_PageDown, Qt.Key_Insert,
        Qt.Key_Delete, Qt.Key_Home, Qt.Key_End, Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right,
        Qt.Key_Enter, Qt.Key_SysReq, Qt.Key_Help, Qt.Key_Back, Qt.Key_Forward, Qt.Key_Stop,
        Qt.Key_Refresh, Qt.Key_Favorites, Qt.Key_LaunchMedia, Qt.Key_OpenUrl, Qt.Key_HomePage,
        Qt.Key_Search, Qt.Key_VolumeDown, Qt.Key_VolumeMute, Qt.Key_VolumeUp, Qt.Key_MediaPlay,
        Qt.Key_MediaStop, Qt.Key_MediaPrevious, Qt.Key_MediaNext, Qt.Key_MediaRecord,
        Qt.Key_MediaPause, Qt.Key_MediaTogglePlayPause,
    )
}
_LONE_CONTROL_KEYS = {int(Qt.Key_Return), int(Qt.Key_Enter), int(Qt.Key_Tab), int(Qt.Key_Backspace)}
# Keys refused (not just warned about) without Ctrl/Alt/Meta: they drive the keyboard navigation of
# every app, including this one (Tab to a field, Enter/Space to start capturing). Plain Esc and
# Backspace never reach the check (they cancel / clear the capture); their Shift variants do.
_LONE_REFUSED_KEYS = {
    int(k) for k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab, Qt.Key_Backtab, Qt.Key_Space,
                     Qt.Key_Escape, Qt.Key_Backspace)
}

_MOD_ORDER = (  # same order as QKeySequence's portable text
    (Qt.MetaModifier, "Meta"),
    (Qt.ControlModifier, "Ctrl"),
    (Qt.AltModifier, "Alt"),
    (Qt.ShiftModifier, "Shift"),
    (Qt.KeypadModifier, "Num"),
)
_KEY_ARROWS = {"Left": "←", "Right": "→", "Up": "↑", "Down": "↓", "Backspace": "⌫"}


def _key_label(key_text: str) -> str:
    """Keycap label for a QKeySequence portable key name (translated where keyboards differ)."""
    if key_text in _KEY_ARROWS:
        return _KEY_ARROWS[key_text]
    labels = {
        "Space": tr("Space"), "Return": tr("Enter"), "Enter": tr("Enter"), "PgUp": tr("PgUp"),
        "PgDown": tr("PgDn"), "Del": tr("Del"), "Home": tr("Home"), "End": tr("End"),
        "Print": tr("Print"),
    }
    return labels.get(key_text, key_text)


def _shift_allowed(key: int) -> bool:
    if int(Qt.Key_F1) <= key <= int(Qt.Key_F35):
        return True
    if key < 0x110000 and chr(key).isalpha():
        return True
    return key in _SHIFT_OK


def _combination(text: str | None):
    if not text:
        return None
    seq = QKeySequence.fromString(text, _PORTABLE)
    if seq.isEmpty():
        return None
    return seq[0]


def hotkey_parts(text: str | None) -> list[str]:
    """Keycap labels for a stored hotkey ("Alt+F12" -> ["Alt", "F12"])."""
    kc = _combination(text)
    if kc is None:
        return []
    mods = kc.keyboardModifiers()
    parts = [label for flag, label in _MOD_ORDER if mods & flag]
    key_text = QKeySequence(int(kc.key())).toString(_PORTABLE) or text
    parts.append(_key_label(key_text))
    return parts


def hotkey_display(text: str | None) -> str:
    """Single-line display form ("Alt+F12"); "" when unset."""
    return "+".join(hotkey_parts(text))


def lone_key_warning(text: str | None) -> str | None:
    """Warning for a key without Ctrl/Alt/Meta that is normally used for typing."""
    kc = _combination(text)
    if kc is None:
        return None
    mods = kc.keyboardModifiers()
    if mods & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier | Qt.KeypadModifier):
        return None
    key = int(kc.key())
    if key < 0x01000000:          # printable characters (letters, digits, symbols, space)
        return lone_key_warning_text()
    if key in _LONE_CONTROL_KEYS:
        return lone_control_warning_text()
    return None


def lone_key_refused(text: str | None) -> bool:
    """True for Enter/Tab/Space/Esc/Backspace without Ctrl/Alt/Meta (Shift doesn't count):
    the capture refuses them instead of only warning. Keypad keys (Num+Enter) stay allowed, like
    every other numpad key: a numpad is a common soundboard keyboard."""
    kc = _combination(text)
    if kc is None:
        return False
    if kc.keyboardModifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier
                                 | Qt.KeypadModifier):
        return False
    return int(kc.key()) in _LONE_REFUSED_KEYS


_MOD_KEY_FLAGS = {
    int(Qt.Key_Control): Qt.ControlModifier, int(Qt.Key_Shift): Qt.ShiftModifier,
    int(Qt.Key_Alt): Qt.AltModifier, int(Qt.Key_Meta): Qt.MetaModifier,
    int(Qt.Key_Super_L): Qt.MetaModifier, int(Qt.Key_Super_R): Qt.MetaModifier,
}


def _held_modifiers(e, pressed: bool):
    """Modifiers held after this press/release (platforms differ on whether a modifier key's own
    event already includes its flag)."""
    mods = e.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.ShiftModifier | Qt.MetaModifier)
    flag = _MOD_KEY_FLAGS.get(int(e.key()))
    if flag is not None:
        mods = (mods | flag) if pressed else (mods & ~flag)
    return mods


def hotkey_from_event(e) -> tuple[str | None, str | None]:
    """(normalized hotkey, error) for a key press while capturing. (None, None) = not complete yet
    (modifier-only press or unknown key)."""
    kc = e.keyCombination()
    key = int(kc.key())
    mods = kc.keyboardModifiers()
    if key in _MODIFIER_KEYS:
        return None, None
    if mods & Qt.GroupSwitchModifier:
        return None, altgr_error_text()
    mods &= (Qt.ControlModifier | Qt.AltModifier | Qt.ShiftModifier | Qt.MetaModifier
             | Qt.KeypadModifier)
    if key == int(Qt.Key_Backtab):
        key = int(Qt.Key_Tab)
        mods |= Qt.ShiftModifier
    if mods & Qt.ShiftModifier and not _shift_allowed(key):
        mods &= ~Qt.ShiftModifier
    text = QKeySequence(QKeyCombination(mods, Qt.Key(key))).toString(_PORTABLE)
    try:
        return normalize_hotkey(text), None
    except ValueError as exc:
        return None, str(exc)


# --- Keycaps -------------------------------------------------------------------------

KEYCAP_H = 20.0
_KEYCAP_PAD = 6.0
_KEYCAP_GAP = 4.0


def keycap_font(base: QFont, scale: float = 0.85) -> QFont:
    f = QFont(base)
    f.setPointSizeF(max(7.0, base.pointSizeF() * scale))
    f.setWeight(QFont.DemiBold)
    return f


def keycaps_width(parts: list[str], font: QFont) -> float:
    fm = QFontMetricsF(font)
    if not parts:
        return 0.0
    return sum(max(KEYCAP_H, fm.horizontalAdvance(t) + 2 * _KEYCAP_PAD) for t in parts) \
        + _KEYCAP_GAP * (len(parts) - 1)


def paint_keycaps(p: QPainter, x: float, center_y: float, parts: list[str], font: QFont, *,
                  height: float = KEYCAP_H, fill: str = theme.SURFACE_4, text: str = theme.TEXT,
                  edge: str = "#1B1D21") -> float:
    """Draw keycaps left to right starting at x; returns the right edge."""
    fm = QFontMetricsF(font)
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setFont(font)
    top = center_y - height / 2
    for t in parts:
        w = max(height, fm.horizontalAdvance(t) + 2 * _KEYCAP_PAD)
        r = QRectF(x, top, w, height - 1.5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(edge))
        p.drawRoundedRect(r.translated(0, 1.5), 5, 5)
        p.setBrush(QColor(fill))
        p.drawRoundedRect(r, 5, 5)
        p.setPen(QColor(text))
        p.drawText(r, Qt.AlignCenter, t)
        x += w + _KEYCAP_GAP
    p.restore()
    return x - _KEYCAP_GAP


# --- Bridge to the controller -----------------------------------------------------------

class HotkeyBridge(QObject):
    """UI-side view of the HotkeyController (which may be None or unavailable)."""

    changed = Signal()   # enabled flag, availability, failed bindings or assigned keys changed

    def __init__(self, library, hotkeys=None, parent=None):
        super().__init__(parent)
        self.library = library
        self.hotkeys = hotkeys
        self._capturers: set[int] = set()
        library.settings_changed.connect(self.changed)
        library.sounds_changed.connect(self.changed)
        if hotkeys is not None:
            try:
                hotkeys.status_changed.connect(self.changed)
            except AttributeError:
                pass
            try:
                hotkeys.capture_timed_out.connect(self._on_capture_timed_out)
            except AttributeError:
                pass

    # --- state
    def available(self) -> bool:
        if self.hotkeys is None:
            return False
        try:
            return bool(self.hotkeys.is_available())
        except Exception:
            return False

    def enabled(self) -> bool:
        return bool(getattr(self.library.settings, "hotkeys_enabled", True))

    def is_kde(self) -> bool:
        """The KDE controller (Linux), as opposed to the Windows/macOS one (hotkeys_native)."""
        return self.hotkeys is None or not hasattr(self.hotkeys, "unavailable_reason")

    def unavailable_text(self) -> str:
        """Why shortcuts don't work here (translated)."""
        if not self.is_kde():
            try:
                reason = self.hotkeys.unavailable_reason()
            except Exception:
                reason = None
            if reason:
                return reason
            return tr("This system doesn't allow global shortcuts.")
        return tr("KDE's global shortcut service (KGlobalAccel) can't be reached.\n"
                  "You can still assign keys: they will be activated when the service is "
                  "available.")

    def set_enabled(self, on: bool) -> None:
        self.library.update_settings(hotkeys_enabled=bool(on))

    def failed_bindings(self) -> dict[str, str]:
        if self.hotkeys is None:
            return {}
        try:
            return dict(self.hotkeys.failed_bindings() or {})
        except Exception:
            return {}

    def failed_reason(self, action_id: str) -> str | None:
        return self.failed_bindings().get(action_id)

    def assigned_count(self) -> int:
        st = self.library.settings
        n = bool(st.hotkey_stop_all) + bool(st.hotkey_pause)
        for s in self.library.sounds:
            n += bool(s.hotkey_play) + bool(s.hotkey_stop)
        return n

    def status(self) -> tuple[str, str, str]:
        """(text, level, tooltip) for a StatusLabel."""
        if not self.available():
            return (tr("Not available on this system"), "warn", self.unavailable_text())
        if not self.enabled():
            return (tr("Shortcuts off"), "off", tr("Turn on global shortcuts to use them in games too."))
        failed = self.failed_bindings()
        n = self.assigned_count()
        if failed:
            k = len(failed)
            text = (tr("{n} shortcut not registered", n=k) if k == 1
                    else tr("{n} shortcuts not registered", n=k))
            return (text, "warn", text + ":\n" + "\n".join(
                f"• {self.describe_action(a)}: {r}" for a, r in sorted(failed.items())))
        if n == 0:
            return (tr("On · no keys assigned"), "idle",
                    tr("Assign keys from each sound's detail panel."))
        from .. import APP_NAME
        return (tr("On · {n} key assigned", n=n) if n == 1 else tr("On · {n} keys assigned", n=n),
                "ok", tr("Shortcuts work even when {app} is not in focus.", app=APP_NAME))

    def describe_action(self, action_id: str) -> str:
        if action_id == "stop_all":
            return tr("Stop all")
        if action_id == "pause":
            return tr("Pause/Resume")
        kind, _, sid = action_id.partition("/")
        s = self.library.get(sid) if sid else None
        name = tr("“{name}”", name=s.name) if s else sid
        return tr("{name} (play)", name=name) if kind == "play" else tr("{name} (stop)", name=name)

    # --- validation
    def system_conflict(self, hotkey: str) -> str | None:
        if self.hotkeys is None:
            return None
        try:
            return self.hotkeys.system_conflict(hotkey) or None
        except Exception:
            return None

    def check(self, hotkey: str, exclude) -> tuple[str, str] | None:
        """("error", msg) refuses the key, ("warn", msg) accepts it with a warning, None = fine."""
        owner = self.library.hotkey_owner(hotkey, exclude=exclude)
        if owner:
            return ("error", tr("Already used by {owner}", owner=owner))
        if self.is_kde():
            other = self.system_conflict(hotkey)
            if other:
                return ("error", tr("Already used by KDE/an app: {owner}", owner=other))
        else:   # Windows/macOS: taken by another app, no such key, refused by macOS
            try:
                problem = self.hotkeys.binding_problem(hotkey)
            except Exception:
                problem = None
            if problem:
                return ("error", problem)
        if lone_key_refused(hotkey):
            return ("error", lone_key_warning(hotkey) or lone_control_warning_text())
        warn = lone_key_warning(hotkey)
        if warn:
            return ("warn", warn)
        return None

    # --- capture (reference counted: KDE stays blocked while any edit captures)
    def begin_capture(self, owner) -> None:
        was = bool(self._capturers)
        self._capturers.add(id(owner))
        if not was:
            self._set_capturing(True)

    def end_capture(self, owner) -> None:
        if id(owner) not in self._capturers:
            return
        self._capturers.discard(id(owner))
        if not self._capturers:
            self._set_capturing(False)

    def _on_capture_timed_out(self) -> None:
        """KDE shortcuts were unblocked by the safety net: a key bound in KDE would now fire its
        action instead of reaching the widget, so end the capture as if Esc was pressed."""
        cur = _active_capture
        if cur is not None and id(cur) in self._capturers:
            try:
                cur.cancel_capture()
            except RuntimeError:
                pass
        self._capturers.clear()   # the controller is already unblocked

    def _set_capturing(self, on: bool) -> None:
        if self.hotkeys is None:
            return
        try:
            self.hotkeys.set_capturing(on)
        except Exception:
            pass


_active_capture: "HotkeyEdit | None" = None


def capture_active() -> bool:
    """True while any HotkeyEdit is capturing (the window's own shortcuts must not fire)."""
    return _active_capture is not None


# --- Capture widget ----------------------------------------------------------------------

class HotkeyEdit(QWidget):
    """Button that shows a key combination as keycaps; click to record a new one."""

    hotkeyChanged = Signal(object)    # str | None (committed by the user)
    feedback = Signal(str, str)       # text, level ("error" | "warn"); emitted on refusal / warning
    captureChanged = Signal(bool)

    H = 32
    CLEAR = 22

    def __init__(self, bridge: HotkeyBridge | None = None, parent=None,
                 placeholder: str | None = None):
        super().__init__(parent)
        self._bridge = bridge
        self._value: str | None = None
        self._capturing = False
        self._mods = Qt.NoModifier
        self._checker = None
        self._placeholder = placeholder if placeholder is not None else placeholder_text()
        self._hover_clear = False
        self._grabbed = False
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(self.H)
        self.setMinimumWidth(120)
        self._update_tooltip()

    # --- API
    def hotkey(self) -> str | None:
        return self._value

    def set_hotkey(self, value: str | None) -> None:
        """Set the shown value without emitting hotkeyChanged."""
        if value != self._value:
            self._value = value
            self._update_tooltip()
            self.update()

    def set_checker(self, fn) -> None:
        """fn(hotkey) -> None | ("error"|"warn", message)."""
        self._checker = fn

    def is_capturing(self) -> bool:
        return self._capturing

    def start_capture(self) -> None:
        global _active_capture
        if self._capturing or not self.isEnabled():
            return
        if _active_capture is not None and _active_capture is not self:
            _active_capture.cancel_capture()
        self._capturing = True
        self._mods = Qt.NoModifier
        _active_capture = self
        if self._bridge is not None:
            self._bridge.begin_capture(self)
        self.setFocus(Qt.OtherFocusReason)
        # Focus plus the ShortcutOverride handling in event() is enough; an explicit grab only
        # works on X11 (Wayland/offscreen print a warning and ignore it).
        self._grabbed = self.isVisible() and QGuiApplication.platformName() == "xcb"
        if self._grabbed:
            self.grabKeyboard()
        self.update()
        self.captureChanged.emit(True)

    def cancel_capture(self) -> None:
        self._end_capture()

    def clear(self) -> None:
        """Clear the binding as if the user did it (emits hotkeyChanged(None) when set)."""
        had = self._value is not None
        self._value = None
        self._update_tooltip()
        self._end_capture()
        self.update()
        if had:
            self.hotkeyChanged.emit(None)

    # --- internals
    def _end_capture(self) -> None:
        global _active_capture
        if not self._capturing:
            return
        self._capturing = False
        self._mods = Qt.NoModifier
        if _active_capture is self:
            _active_capture = None
        if self._grabbed:
            self._grabbed = False
            try:
                self.releaseKeyboard()
            except RuntimeError:
                pass
        if self._bridge is not None:
            self._bridge.end_capture(self)
        self.update()
        self.captureChanged.emit(False)

    def _commit(self, hotkey: str) -> None:
        verdict = self._checker(hotkey) if self._checker is not None else None
        if verdict and verdict[0] == "error":
            self.feedback.emit(verdict[1], "error")
            return  # keep capturing: the user can try another combination or press Esc
        changed = hotkey != self._value
        self._value = hotkey
        self._update_tooltip()
        self._end_capture()
        if verdict and verdict[0] == "warn":
            self.feedback.emit(verdict[1], "warn")
        if changed:  # last: a failed save may revert the value and show its own error
            self.hotkeyChanged.emit(hotkey)

    def _update_tooltip(self) -> None:
        if self._value:
            self.setToolTip(tr("{shortcut}\nClick to change · Del to remove",
                               shortcut=hotkey_display(self._value)))
        else:
            self.setToolTip(tr("Click and press the key combination to assign"))
        self.setAccessibleName(hotkey_display(self._value) or self._placeholder)

    def _clear_rect(self) -> QRectF:
        return QRectF(self.width() - self.CLEAR - 5, (self.height() - self.CLEAR) / 2,
                      self.CLEAR, self.CLEAR)

    def _show_clear(self) -> bool:
        return bool(self._value) and not self._capturing

    # --- events
    def event(self, e):
        if self._capturing:
            t = e.type()
            if t == QEvent.ShortcutOverride:
                e.accept()            # no QShortcut (Esc = stop all, Ctrl+F, ...) fires
                return True
            if t == QEvent.KeyPress and e.key() in (Qt.Key_Tab, Qt.Key_Backtab):
                self.keyPressEvent(e)  # not focus navigation
                return True
        return super().event(e)

    def keyPressEvent(self, e):
        if not self._capturing:
            if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and not (
                    e.modifiers() & ~Qt.KeypadModifier):
                self.start_capture()
                e.accept()
                return
            if e.key() in (Qt.Key_Backspace, Qt.Key_Delete) and not e.modifiers():
                self.clear()
                e.accept()
                return
            super().keyPressEvent(e)
            return
        e.accept()
        if e.isAutoRepeat():
            return
        key = e.key()
        plain = not (e.modifiers() & ~Qt.KeypadModifier)
        if key == Qt.Key_Escape and plain:
            self._end_capture()
            return
        if key in (Qt.Key_Backspace, Qt.Key_Delete) and not e.modifiers():
            self.clear()
            return
        if key in _ALTGR_KEYS:
            self.feedback.emit(altgr_error_text(), "error")
            return
        hotkey, error = hotkey_from_event(e)
        if error:
            self.feedback.emit(error, "error")
            return
        if hotkey is None:  # modifier only: show what is held so far
            self._mods = _held_modifiers(e, True)
            self.update()
            return
        self._commit(hotkey)

    def keyReleaseEvent(self, e):
        if self._capturing:
            e.accept()
            self._mods = _held_modifiers(e, False)
            self.update()
            return
        super().keyReleaseEvent(e)

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            super().mousePressEvent(e)
            return
        e.accept()
        if self._capturing:
            self._end_capture()
        elif self._show_clear() and self._clear_rect().adjusted(-3, -3, 3, 3).contains(e.position()):
            self.clear()
        else:
            self.start_capture()

    def mouseMoveEvent(self, e):
        over = self._show_clear() and self._clear_rect().adjusted(-3, -3, 3, 3).contains(e.position())
        if over != self._hover_clear:
            self._hover_clear = over
            self.setToolTip(tr("Remove shortcut") if over else "")
            if not over:
                self._update_tooltip()
            self.update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        if self._hover_clear:
            self._hover_clear = False
            self._update_tooltip()
        self.update()
        super().leaveEvent(e)

    def focusOutEvent(self, e):
        self._end_capture()
        super().focusOutEvent(e)

    def changeEvent(self, e):
        if e.type() == QEvent.ActivationChange and self._capturing and not self.isActiveWindow():
            self._end_capture()
        elif e.type() == QEvent.EnabledChange and not self.isEnabled():
            self._end_capture()
        super().changeEvent(e)

    def hideEvent(self, e):
        self._end_capture()
        super().hideEvent(e)

    def closeEvent(self, e):
        self._end_capture()
        super().closeEvent(e)

    def sizeHint(self):
        return QSize(180, self.H)

    def minimumSizeHint(self):
        return QSize(120, self.H)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        r = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        hover = self.underMouse()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.SURFACE_2))
        p.drawRoundedRect(r, 8, 8)
        if self._capturing:
            p.setBrush(theme.qcolor(theme.ACCENT, 0.08))
            p.drawRoundedRect(r, 8, 8)
            p.setPen(QPen(QColor(theme.ACCENT), 1.5))
        elif self.hasFocus():
            p.setPen(QPen(theme.qcolor(theme.ACCENT, 0.7), 1.2))
        elif hover:
            p.setPen(QPen(QColor(theme.SURFACE_4), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r, 8, 8)

        x = 10.0
        cy = self.height() / 2
        small = QFont(self.font())
        small.setPointSizeF(max(7.5, self.font().pointSizeF() * 0.92))
        caps_font = keycap_font(self.font())
        right_limit = self.width() - 10.0
        if self._capturing:
            held = [label for flag, label in _MOD_ORDER[:4] if self._mods & flag]
            if held:
                x = paint_keycaps(p, x, cy, held, caps_font, fill=theme.SURFACE_3,
                                  text=theme.ACCENT) + 6
                label = "…"
            else:
                label = capture_text()
            p.setFont(small)
            p.setPen(QColor(theme.ACCENT))
            p.drawText(QRectF(x, 0, right_limit - x, self.height()), Qt.AlignVCenter | Qt.AlignLeft,
                       label)
            return
        if self._value:
            if self._show_clear():
                cr = self._clear_rect()
                right_limit = cr.left() - 4
                if self._hover_clear:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(theme.SURFACE_4))
                    p.drawEllipse(cr)
                draw_symbol(p, "close", cr.adjusted(5, 5, -5, -5),
                            QColor(theme.TEXT if self._hover_clear else theme.TEXT_FAINT))
            parts = hotkey_parts(self._value)
            if x + keycaps_width(parts, caps_font) <= right_limit:
                paint_keycaps(p, x, cy, parts, caps_font)
            else:
                p.setFont(caps_font)
                p.setPen(QColor(theme.TEXT))
                text = "+".join(parts)
                p.drawText(QRectF(x, 0, right_limit - x, self.height()), Qt.AlignVCenter | Qt.AlignLeft,
                           p.fontMetrics().elidedText(text, Qt.ElideRight, int(right_limit - x)))
            return
        draw_symbol(p, "keyboard", QRectF(x - 1, cy - 8, 16, 16),
                    QColor(theme.TEXT_DIM if hover else theme.TEXT_FAINT))
        x += 21
        p.setFont(small)
        p.setPen(QColor(theme.TEXT_DIM if hover else theme.TEXT_FAINT))
        p.drawText(QRectF(x, 0, right_limit - x, self.height()), Qt.AlignVCenter | Qt.AlignLeft,
                   p.fontMetrics().elidedText(self._placeholder, Qt.ElideRight, int(right_limit - x)))


class HotkeyRow(QWidget):
    """Caption + HotkeyEdit, with an inline message line (errors, lone-key warning) below."""

    def __init__(self, caption: str, bridge: HotkeyBridge | None, caption_width: int = 70,
                 spacing: int = 10, max_edit_width: int | None = None,
                 full_width_message: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("transparent")
        lay = QGridLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setHorizontalSpacing(spacing)
        lay.setVerticalSpacing(4)
        self.caption = QLabel(caption)
        self.caption.setObjectName("caption")
        self.caption.setFixedWidth(caption_width)
        self.edit = HotkeyEdit(bridge)
        if max_edit_width:
            self.edit.setMaximumWidth(max_edit_width)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setObjectName("hint")
        self.message.hide()
        lay.addWidget(self.caption, 0, 0)
        lay.addWidget(self.edit, 0, 1)
        if max_edit_width:
            lay.setColumnStretch(2, 1)
        if full_width_message:
            lay.addWidget(self.message, 1, 0, 1, 3 if max_edit_width else 2)
        else:
            lay.addWidget(self.message, 1, 1, 1, 2 if max_edit_width else 1)
        lay.setColumnStretch(1, 0 if max_edit_width else 1)
        self.edit.feedback.connect(self.show_message)
        self.edit.captureChanged.connect(self._on_capture)

    def set_hotkey(self, value: str | None, reset_message: bool = False) -> None:
        changed = value != self.edit.hotkey()
        self.edit.set_hotkey(value)
        if (changed or reset_message) and not self.edit.is_capturing():
            self.show_note()

    def show_message(self, text: str, level: str = "error") -> None:
        if not text:
            self.message.hide()
            return
        color = {"error": theme.DANGER, "warn": theme.WARNING}.get(level, theme.TEXT_FAINT)
        self.message.setStyleSheet(f"color: {color};")
        self.message.setText(text)
        self.message.show()

    def show_note(self) -> None:
        """Persistent note for the current value (lone-key warning) or nothing."""
        warn = lone_key_warning(self.edit.hotkey())
        self.show_message(warn or "", "warn")

    def _on_capture(self, on: bool) -> None:
        if on:
            self.show_message(tr("Esc cancels · Del removes"), "hint")
        else:
            self.show_note()
