"""Global hotkeys on Windows and macOS, kept in sync with the Library.

Drop-in replacement for ``hotkeys.HotkeyController`` (KDE KGlobalAccel) on the systems that have
no KGlobalAccel: same signals, same methods, same action ids (``play/<sound_id>``,
``stop/<sound_id>``, ``stop_all``, ``pause``), same semantics as seen by the UI (``ui/hotkey_edit.py``).

The OS part sits behind a small backend interface (``_Backend``) so the controller logic can be
tested on Linux with a fake backend:

* **Windows** (``_WindowsBackend``): ``user32.RegisterHotKey`` with ``hWnd=NULL``. Such hotkeys
  belong to the registering *thread* and arrive as ``WM_HOTKEY`` in its message queue, so a
  dedicated Python thread owns them and runs its own ``GetMessageW`` loop. The GUI thread sends
  commands through a queue plus a ``PostThreadMessageW`` wake-up and waits (at most
  ``CALL_TIMEOUT_S``) for the result, so ``register()`` can report the OS error
  (ERROR_HOTKEY_ALREADY_REGISTERED = another app owns the key). Key presses are emitted to the
  GUI thread through a queued Qt signal.
* **macOS** (``_MacBackend``): Carbon ``RegisterEventHotKey`` plus an application event handler.
  Qt's Cocoa event loop dispatches those events on the main thread: no extra thread, and no
  Accessibility permission is needed for this API. Carbon lets several processes register the
  same key (all of them get the press), so before registering we try an *exclusive* test
  registration, which fails when someone else already has the key: like on KDE, we never shadow
  another application's shortcut.

What the OS does not provide compared to KDE: no "System Settings" list of our shortcuts (so no
adoption of keys changed there), no owner name for a key that is taken ("another app"), and no
crash cleanup is needed (the OS releases a process's hotkeys when it dies).

Qt detail on macOS: Qt swaps Ctrl and Meta there. ``Qt.ControlModifier`` (portable text "Ctrl")
is the Command key and ``Qt.MetaModifier`` ("Meta") is the Control key; the mapping below follows
that, so a stored "Ctrl+F1" is Cmd+F1 on a Mac, which is what the user pressed while capturing.

The key-mapping functions (``qt_to_windows``, ``qt_to_carbon``, ``macos_refuses_modifiers``) are
pure and importable on every OS; the layout-aware parts are passed in as callables/dicts.
ctypes and the OS libraries are only loaded by the backend that runs on that OS.
"""
from __future__ import annotations

import platform
import queue
import threading
import time
import traceback

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QKeySequence

from .i18n import tr
from .platform_support import IS_MACOS, IS_WINDOWS

STOP_ALL = "stop_all"
PAUSE = "pause"          # toggles pause/resume of all sounds
CAPTURE_TIMEOUT_MS = 15_000      # safety net: same as the KDE controller
CALL_TIMEOUT_S = 1.0             # Windows: max wait for the hotkey thread (never block the GUI long)
RETRY_MIN_MS = 2_000             # the OS didn't answer (ERR_TIMEOUT): retry the sync later
RETRY_MAX_MS = 60_000

# Slot = OS hotkey id. Windows accepts 0x0000-0xBFFF for applications; the last one is kept for
# the temporary registrations of system_conflict() (and of the macOS exclusivity test).
MAX_SLOT = 0xBFFE
PROBE_SLOT = 0xBFFF

# Backend error codes (translated by the controller, see _reason_text). Any other OS error is
# reported as "system:<detail>".
ERR_TAKEN = "taken"              # another application already has this key
ERR_UNSUPPORTED = "unsupported"  # the key has no OS equivalent (or is not on the keyboard layout)
ERR_OPTION_ONLY = "option_only"  # macOS 15: Option/Shift-only hotkeys are refused
ERR_TIMEOUT = "timeout"          # the OS (Windows hotkey thread) didn't answer in time
ERR_UNAVAILABLE = "unavailable"  # backend closed / not running

# ------------------------------------------------------------------------------ Qt constants
# Plain ints so that the mapping functions work on ints from QKeyCombination.toCombined().
QT_SHIFT = 0x02000000
QT_CTRL = 0x04000000
QT_ALT = 0x08000000
QT_META = 0x10000000
QT_KEYPAD = 0x20000000
QT_KEY_MASK = 0x01FFFFFF


def _k(name: str) -> int:
    return int(getattr(Qt.Key, name))


def split_hotkey(hotkey: str | None) -> tuple[int, int] | None:
    """(Qt key, Qt modifier bits) of a portable hotkey text ("Alt+F12"); None if empty/invalid."""
    if not hotkey:
        return None
    seq = QKeySequence.fromString(hotkey, QKeySequence.SequenceFormat.PortableText)
    if seq.isEmpty() or seq.count() != 1:
        return None
    combined = int(seq[0].toCombined())
    key = combined & QT_KEY_MASK
    if not key or key == _k("Key_unknown"):
        return None
    return key, combined & ~QT_KEY_MASK & 0xFFFFFFFF


# US-layout characters: the fallback when the keyboard layout can't be queried. Shifted symbols
# map to their base key + Shift (Qt reports "Ctrl+!" for Ctrl+Shift+1: the capture drops Shift).
_US_BASE = "abcdefghijklmnopqrstuvwxyz0123456789-=[]\\;',./`"
_US_SHIFTED = {"!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8",
               "(": "9", ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", "|": "\\", ":": ";",
               '"': "'", "<": ",", ">": ".", "?": "/", "~": "`"}

# =============================================================================== Windows mapping
WIN_MOD_ALT = 0x0001
WIN_MOD_CONTROL = 0x0002
WIN_MOD_SHIFT = 0x0004
WIN_MOD_WIN = 0x0008
WIN_MOD_NOREPEAT = 0x4000
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

_WIN_OEM = {";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
            "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE}
_win_tables: tuple[dict[int, int], dict[int, int]] | None = None


def _windows_tables() -> tuple[dict[int, int], dict[int, int]]:
    """(special keys, keypad keys): Qt key -> virtual-key code."""
    global _win_tables
    if _win_tables is None:
        special = {
            "Key_Escape": 0x1B, "Key_Tab": 0x09, "Key_Backspace": 0x08, "Key_Return": 0x0D,
            "Key_Enter": 0x0D, "Key_Insert": 0x2D, "Key_Delete": 0x2E, "Key_Pause": 0x13,
            "Key_Print": 0x2C, "Key_Clear": 0x0C, "Key_Home": 0x24, "Key_End": 0x23,
            "Key_Left": 0x25, "Key_Up": 0x26, "Key_Right": 0x27, "Key_Down": 0x28,
            "Key_PageUp": 0x21, "Key_PageDown": 0x22, "Key_ScrollLock": 0x91, "Key_Menu": 0x5D,
            "Key_Help": 0x2F, "Key_Space": 0x20,
            "Key_VolumeMute": 0xAD, "Key_VolumeDown": 0xAE, "Key_VolumeUp": 0xAF,
            "Key_MediaNext": 0xB0, "Key_MediaPrevious": 0xB1, "Key_MediaStop": 0xB2,
            "Key_MediaPlay": 0xB3, "Key_MediaPause": 0xB3, "Key_MediaTogglePlayPause": 0xB3,
            "Key_Back": 0xA6, "Key_Forward": 0xA7, "Key_Refresh": 0xA8, "Key_Stop": 0xA9,
            "Key_Search": 0xAA, "Key_Favorites": 0xAB, "Key_HomePage": 0xAC,
            "Key_LaunchMail": 0xB4, "Key_LaunchMedia": 0xB5,
        }
        keypad = {**{f"Key_{d}": 0x60 + d for d in range(10)},
                  "Key_Asterisk": 0x6A, "Key_Plus": 0x6B, "Key_Minus": 0x6D, "Key_Period": 0x6E,
                  "Key_Comma": 0x6E, "Key_Slash": 0x6F, "Key_Enter": 0x0D}
        _win_tables = ({_k(n): v for n, v in special.items()},
                       {_k(n): v for n, v in keypad.items()})
    return _win_tables


def us_vk_scan(ch: str) -> int:
    """VkKeyScanW() of the US layout: low byte = virtual key, high byte = shift state
    (1 Shift, 2 Ctrl, 4 Alt); -1 when the character is not on the layout."""
    if len(ch) != 1:
        return -1
    if "a" <= ch <= "z" or "0" <= ch <= "9":
        return ord(ch.upper())
    if "A" <= ch <= "Z":
        return ord(ch) | 0x100
    if ch == " ":
        return 0x20
    if ch in _WIN_OEM:
        return _WIN_OEM[ch]
    if ch in _US_SHIFTED:
        return us_vk_scan(_US_SHIFTED[ch]) | 0x100
    return -1


def qt_to_windows(qt_key: int, qt_mods: int, vk_scan=None) -> tuple[int, int] | None:
    """(virtual-key code, MOD_* flags) for a Qt key + modifiers, or None if Windows has no
    equivalent. ``vk_scan(char) -> int`` is VkKeyScanW (layout aware; default: US layout).
    MOD_NOREPEAT is not included (the backend adds it)."""
    mods = 0
    if qt_mods & QT_CTRL:
        mods |= WIN_MOD_CONTROL
    if qt_mods & QT_ALT:
        mods |= WIN_MOD_ALT
    if qt_mods & QT_SHIFT:
        mods |= WIN_MOD_SHIFT
    if qt_mods & QT_META:
        mods |= WIN_MOD_WIN
    special, keypad = _windows_tables()
    if qt_mods & QT_KEYPAD and qt_key in keypad:
        return keypad[qt_key], mods
    if qt_key == _k("Key_Backtab"):
        return 0x09, mods | WIN_MOD_SHIFT
    if qt_key in special:            # also keypad navigation keys (NumLock off): same VK codes
        return special[qt_key], mods
    f1 = _k("Key_F1")
    if f1 <= qt_key <= f1 + 23:      # F1-F24
        return 0x70 + (qt_key - f1), mods
    if qt_key >= 0x01000000:
        return None
    ch = chr(qt_key)
    if ch.isascii() and ch.isalpha():
        return ord(ch.upper()), mods     # VK_A..VK_Z follow the layout's letters by definition
    scan = vk_scan or us_vk_scan
    # Qt reports letters upper-case: try the unshifted form first ("È" -> "è").
    for c in dict.fromkeys((ch.lower(), ch)):
        try:
            r = int(scan(c))
        except Exception:
            r = -1
        vk, state = r & 0xFF, (r >> 8) & 0xFF
        if r == -1 or vk in (0, 0xFF):
            continue
        if state & 1:
            mods |= WIN_MOD_SHIFT
        if state & 2:
            mods |= WIN_MOD_CONTROL
        if state & 4:
            mods |= WIN_MOD_ALT
        return vk, mods
    return None


# ================================================================================= macOS mapping
MAC_CMD = 0x0100        # cmdKey
MAC_SHIFT = 0x0200      # shiftKey
MAC_OPTION = 0x0800     # optionKey
MAC_CONTROL = 0x1000    # controlKey

# Carbon kVK_ANSI_* codes of the character keys (US positions).
_MAC_US_KVK = {
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07,
    "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10,
    "t": 0x11, "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "=": 0x18,
    "9": 0x19, "7": 0x1A, "-": 0x1B, "8": 0x1C, "0": 0x1D, "]": 0x1E, "o": 0x1F, "u": 0x20,
    "[": 0x21, "i": 0x22, "p": 0x23, "l": 0x25, "j": 0x26, "'": 0x27, "k": 0x28, ";": 0x29,
    "\\": 0x2A, ",": 0x2B, "/": 0x2C, "n": 0x2D, "m": 0x2E, ".": 0x2F, "`": 0x32,
}
# Character keys to translate with the current layout: the ANSI ones plus ISO § and JIS ¥ / _.
MAC_CHAR_KVKS = tuple(sorted(set(_MAC_US_KVK.values()) | {0x0A, 0x5D, 0x5E}))
_MAC_FKEYS = (0x7A, 0x78, 0x63, 0x76, 0x60, 0x61, 0x62, 0x64, 0x65, 0x6D,     # F1-F10
              0x67, 0x6F, 0x69, 0x6B, 0x71, 0x6A, 0x40, 0x4F, 0x50, 0x5A)     # F11-F20
_mac_tables: tuple[dict[int, int], dict[int, int]] | None = None
_mac_us_chars: dict[str, tuple[int, int]] | None = None


def _macos_tables() -> tuple[dict[int, int], dict[int, int]]:
    """(special keys, keypad keys): Qt key -> kVK code."""
    global _mac_tables
    if _mac_tables is None:
        special = {
            "Key_Escape": 0x35, "Key_Tab": 0x30, "Key_Backspace": 0x33, "Key_Return": 0x24,
            "Key_Enter": 0x4C, "Key_Insert": 0x72, "Key_Help": 0x72, "Key_Delete": 0x75,
            "Key_Home": 0x73, "Key_End": 0x77, "Key_PageUp": 0x74, "Key_PageDown": 0x79,
            "Key_Left": 0x7B, "Key_Right": 0x7C, "Key_Down": 0x7D, "Key_Up": 0x7E,
            "Key_Space": 0x31, "Key_Clear": 0x47,
            "Key_VolumeUp": 0x48, "Key_VolumeDown": 0x49, "Key_VolumeMute": 0x4A,
        }
        pad_digits = (0x52, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5B, 0x5C)
        keypad = {**{f"Key_{d}": pad_digits[d] for d in range(10)},
                  "Key_Period": 0x41, "Key_Comma": 0x41, "Key_Asterisk": 0x43, "Key_Plus": 0x45,
                  "Key_Slash": 0x4B, "Key_Minus": 0x4E, "Key_Equal": 0x51, "Key_Enter": 0x4C,
                  "Key_Clear": 0x47}
        _mac_tables = ({_k(n): v for n, v in special.items()},
                       {_k(n): v for n, v in keypad.items()})
    return _mac_tables


def us_char_map_mac() -> dict[str, tuple[int, int]]:
    """char -> (kVK, Carbon modifiers needed) for the US layout (fallback of the layout map)."""
    global _mac_us_chars
    if _mac_us_chars is None:
        m: dict[str, tuple[int, int]] = {c: (v, 0) for c, v in _MAC_US_KVK.items()}
        for c, v in _MAC_US_KVK.items():
            if c.isalpha():
                m.setdefault(c.upper(), (v, MAC_SHIFT))
        for c, base in _US_SHIFTED.items():
            m.setdefault(c, (_MAC_US_KVK[base], MAC_SHIFT))
        _mac_us_chars = m
    return _mac_us_chars


def qt_to_carbon(qt_key: int, qt_mods: int, char_map=None) -> tuple[int, int] | None:
    """(kVK code, Carbon modifiers) for a Qt key + modifiers, or None if there is none.

    Qt on macOS: ControlModifier = Command, MetaModifier = Control. ``char_map`` maps a
    character to (kVK, extra Carbon modifiers) for the current layout (see
    ``_MacBackend._layout_char_map``); default: US layout."""
    mods = 0
    if qt_mods & QT_CTRL:
        mods |= MAC_CMD
    if qt_mods & QT_META:
        mods |= MAC_CONTROL
    if qt_mods & QT_ALT:
        mods |= MAC_OPTION
    if qt_mods & QT_SHIFT:
        mods |= MAC_SHIFT
    special, keypad = _macos_tables()
    if qt_mods & QT_KEYPAD and qt_key in keypad:
        return keypad[qt_key], mods
    if qt_key == _k("Key_Backtab"):
        return 0x30, mods | MAC_SHIFT
    if qt_key in special:            # Qt also flags arrow keys with KeypadModifier on macOS
        return special[qt_key], mods
    f1 = _k("Key_F1")
    if f1 <= qt_key < f1 + len(_MAC_FKEYS):
        return _MAC_FKEYS[qt_key - f1], mods
    if qt_key >= 0x01000000:
        return None                  # media keys etc.: not key codes on macOS
    ch = chr(qt_key)
    table = char_map if char_map else us_char_map_mac()
    for c in dict.fromkeys((ch.lower(), ch)):
        hit = table.get(c)
        if hit is not None:
            return int(hit[0]), mods | int(hit[1])
    return None


def macos_refuses_modifiers(carbon_mods: int, version: tuple[int, int]) -> bool:
    """macOS 15.0/15.1 refuse hotkeys whose only modifiers are Option and/or Shift (anti
    key-logging change, relaxed again in 15.2). Detected up front for a clear message; on other
    versions the same refusal is recognised from its error (eventInternalErr)."""
    if not carbon_mods & MAC_OPTION or carbon_mods & (MAC_CMD | MAC_CONTROL):
        return False
    return version[0] == 15 and version < (15, 2)


def fourcc(code: str) -> int:
    """Carbon OSType from a 4-character code ('keyb' -> 0x6B657962)."""
    raw = code.encode("mac_roman")
    if len(raw) != 4:
        raise ValueError(code)
    return int.from_bytes(raw, "big")


def _macos_version() -> tuple[int, int]:
    try:
        parts = (platform.mac_ver()[0] or "0").split(".")
        return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        return 0, 0


# ===================================================================================== backends
class _Backend(QObject):
    """What the controller needs from the OS. ``activated(slot)`` may be emitted from any thread
    (the controller connects it queued, so presses are always handled on the GUI thread, after
    the OS callback has returned)."""

    activated = Signal(int)
    name = "none"

    def start(self) -> str | None:
        """Prepare the backend. Returns an error detail (not translated) if it can't work."""
        return None

    def register(self, slot: int, qt_key: int, qt_mods: int) -> str | None:
        """Grab the key; None on success, else an ERR_* code."""
        raise NotImplementedError

    def unregister(self, slot: int) -> None:
        raise NotImplementedError

    def probe(self, qt_key: int, qt_mods: int) -> str | None:
        """Would ``register`` succeed right now? None = yes, else an ERR_* code. Never keeps
        the key."""
        return None

    def close(self) -> None:
        """Release every key; the backend is not used afterwards."""


# ------------------------------------------------------------------------------ Windows
WM_USER = 0x0400
WM_HOTKEY = 0x0312
WM_APP_COMMAND = 0x8000 + 1      # WM_APP + 1: "commands are waiting in the queue"
PM_NOREMOVE = 0x0000


class _Command:
    __slots__ = ("op", "args", "event", "result", "abandoned")

    def __init__(self, op: str, args: tuple):
        self.op, self.args = op, args
        self.event = threading.Event()
        self.result: str | None = None
        self.abandoned = False


_MSG_TYPE = None


def _win_msg_type():
    """MSG with explicit ctypes types (no ctypes.wintypes, so tests can build it anywhere):
    HWND hwnd; UINT message; WPARAM (UINT_PTR); LPARAM (LONG_PTR); DWORD time; POINT pt.
    Trailing lPrivate: harmless extra room if the system writes the newer, larger MSG."""
    global _MSG_TYPE
    if _MSG_TYPE is None:
        import ctypes

        class MSG(ctypes.Structure):
            _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint32),
                        ("wParam", ctypes.c_size_t), ("lParam", ctypes.c_ssize_t),
                        ("time", ctypes.c_uint32), ("pt_x", ctypes.c_int32),
                        ("pt_y", ctypes.c_int32), ("lPrivate", ctypes.c_uint32)]
        _MSG_TYPE = MSG
    return _MSG_TYPE


def _load_user32():
    import ctypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    msg_p = ctypes.POINTER(_win_msg_type())
    BOOL, UINT, HWND = ctypes.c_int, ctypes.c_uint, ctypes.c_void_p
    u.RegisterHotKey.argtypes = [HWND, ctypes.c_int, UINT, UINT]
    u.RegisterHotKey.restype = BOOL
    u.UnregisterHotKey.argtypes = [HWND, ctypes.c_int]
    u.UnregisterHotKey.restype = BOOL
    u.GetMessageW.argtypes = [msg_p, HWND, UINT, UINT]
    u.GetMessageW.restype = BOOL
    u.PeekMessageW.argtypes = [msg_p, HWND, UINT, UINT, UINT]
    u.PeekMessageW.restype = BOOL
    u.PostThreadMessageW.argtypes = [ctypes.c_uint32, UINT, ctypes.c_size_t, ctypes.c_ssize_t]
    u.PostThreadMessageW.restype = BOOL
    u.VkKeyScanW.argtypes = [ctypes.c_wchar]
    u.VkKeyScanW.restype = ctypes.c_short
    return u


class _WindowsBackend(_Backend):
    """RegisterHotKey on a dedicated thread with its own message loop (see module docstring).

    ``user32``/``last_error`` are test hooks (a fake user32 object and its GetLastError)."""

    name = "windows"

    def __init__(self, parent=None, *, user32=None, last_error=None):
        super().__init__(parent)
        self._user32 = user32
        self._last_error = last_error
        self._queue: queue.Queue[_Command] = queue.Queue()
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._start_error: str | None = None
        self._closed = False

    # --- GUI thread
    def start(self) -> str | None:
        import ctypes
        if self._user32 is None:
            self._user32 = _load_user32()
        if self._last_error is None:
            self._last_error = ctypes.get_last_error
        self._thread = threading.Thread(target=self._run, name="PoundSad-hotkeys", daemon=True)
        self._thread.start()
        if not self._ready.wait(2.0):
            return "hotkey thread did not start"
        return self._start_error

    def register(self, slot: int, qt_key: int, qt_mods: int) -> str | None:
        mapped = qt_to_windows(qt_key, qt_mods, self._vk_scan)
        if mapped is None:
            return ERR_UNSUPPORTED
        return self._call("register", slot, mapped[0], mapped[1])

    def unregister(self, slot: int) -> None:
        self._call("unregister", slot)

    def probe(self, qt_key: int, qt_mods: int) -> str | None:
        mapped = qt_to_windows(qt_key, qt_mods, self._vk_scan)
        if mapped is None:
            return ERR_UNSUPPORTED
        return self._call("probe", PROBE_SLOT, mapped[0], mapped[1])

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        t = self._thread
        if t is not None and t.is_alive():
            self._queue.put(_Command("quit", ()))
            try:
                self._user32.PostThreadMessageW(self._thread_id, WM_APP_COMMAND, 0, 0)
            except Exception:
                traceback.print_exc()
            t.join(CALL_TIMEOUT_S)

    def _vk_scan(self, ch: str) -> int:
        """VkKeyScanW on the GUI thread: keyboard layouts are per thread, and the GUI thread's is
        the one that follows the user's layout while the app is in use."""
        try:
            return int(self._user32.VkKeyScanW(ch))
        except Exception:
            return us_vk_scan(ch)

    def _call(self, op: str, *args) -> str | None:
        """Run a command on the hotkey thread and wait (bounded) for its result. A command that
        times out is marked abandoned: if it completes later, the thread undoes a registration
        nobody is waiting for any more."""
        t = self._thread
        if self._closed or t is None or not t.is_alive():
            return ERR_UNAVAILABLE
        cmd = _Command(op, args)
        self._queue.put(cmd)
        try:
            posted = bool(self._user32.PostThreadMessageW(self._thread_id, WM_APP_COMMAND, 0, 0))
        except Exception:
            traceback.print_exc()
            posted = False
        if not posted:
            with self._lock:
                cmd.abandoned = True
            return f"system:{self._error_code()}"
        if cmd.event.wait(CALL_TIMEOUT_S):
            return cmd.result
        with self._lock:
            if cmd.event.is_set():
                return cmd.result
            cmd.abandoned = True
        print(f"soundboard: hotkey thread did not answer ({op})")
        return ERR_TIMEOUT

    def _error_code(self) -> int:
        try:
            return int(self._last_error())
        except Exception:
            return 0

    # --- hotkey thread
    def _run(self) -> None:
        import ctypes
        u = self._user32
        msg = _win_msg_type()()
        try:
            # A thread gets its message queue on its first USER call: create it now, before
            # PostThreadMessageW is ever used (it fails on a thread without a queue).
            u.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, PM_NOREMOVE)
            self._thread_id = threading.get_native_id()   # == GetCurrentThreadId() on Windows
        except Exception as exc:
            traceback.print_exc()
            self._start_error = str(exc) or type(exc).__name__
            self._ready.set()
            return
        self._ready.set()
        registered: set[int] = set()
        try:
            while True:
                r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r == 0 or r == -1:      # WM_QUIT / error
                    break
                if msg.message == WM_HOTKEY:
                    slot = int(msg.wParam)
                    if slot in registered:
                        try:
                            self.activated.emit(slot)
                        except RuntimeError:     # QObject already deleted (exiting)
                            break
                elif msg.message == WM_APP_COMMAND:
                    if self._drain(registered):
                        break
        except Exception:
            traceback.print_exc()
        finally:
            for slot in list(registered):
                try:
                    u.UnregisterHotKey(None, slot)
                except Exception:
                    pass
            registered.clear()

    def _drain(self, registered: set[int]) -> bool:
        """Run every queued command. True = quit."""
        while True:
            try:
                cmd = self._queue.get_nowait()
            except queue.Empty:
                return False
            if cmd.op == "quit":
                return True
            try:
                self._execute(cmd, registered)
            except Exception:
                traceback.print_exc()
                self._finish(cmd, "system:exception")

    def _execute(self, cmd: _Command, registered: set[int]) -> None:
        u = self._user32
        if cmd.op == "unregister":
            slot = cmd.args[0]
            if slot in registered:
                registered.discard(slot)
                u.UnregisterHotKey(None, slot)
            self._finish(cmd, None)
            return
        slot, vk, mods = cmd.args
        ok = bool(u.RegisterHotKey(None, slot, mods | WIN_MOD_NOREPEAT, vk))
        err = None
        if not ok:
            code = self._error_code()
            err = ERR_TAKEN if code == ERROR_HOTKEY_ALREADY_REGISTERED else f"system:{code}"
        if ok and cmd.op == "probe":
            u.UnregisterHotKey(None, slot)
        with self._lock:
            if cmd.abandoned:
                if ok and cmd.op == "register":
                    u.UnregisterHotKey(None, slot)
                return
            if ok and cmd.op == "register":
                registered.add(slot)
            cmd.result = err
            cmd.event.set()

    def _finish(self, cmd: _Command, result: str | None) -> None:
        with self._lock:
            if not cmd.abandoned:
                cmd.result = result
                cmd.event.set()


# ------------------------------------------------------------------------------ macOS
_CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"
_CORESERVICES = "/System/Library/Frameworks/CoreServices.framework/CoreServices"
_COREFOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"

K_EVENT_CLASS_KEYBOARD = fourcc("keyb")
K_EVENT_HOTKEY_PRESSED = 5
K_EVENT_PARAM_DIRECT_OBJECT = fourcc("----")
TYPE_EVENT_HOTKEY_ID = fourcc("hkid")
HOTKEY_SIGNATURE = fourcc("PSad")         # our EventHotKeyID.signature
K_EVENT_HOTKEY_EXCLUSIVE = 1
EVENT_NOT_HANDLED_ERR = -9874
EVENT_HOTKEY_EXISTS_ERR = -9878
EVENT_INTERNAL_ERR = -9868                # what macOS 15 returns for Option-only hotkeys
K_UC_KEY_ACTION_DOWN = 0
K_UC_KEY_TRANSLATE_NO_DEAD_KEYS_MASK = 1
_LAYOUT_CACHE_S = 2.0


def _carbon_types():
    """(EventHotKeyID, EventTypeSpec, EventHandlerProcPtr) ctypes types."""
    import ctypes

    class EventHotKeyID(ctypes.Structure):
        _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]

    class EventTypeSpec(ctypes.Structure):
        _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]

    # OSStatus (*)(EventHandlerCallRef, EventRef, void *userData)
    handler = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
    return EventHotKeyID, EventTypeSpec, handler


def _load_carbon(hotkey_id, type_spec, handler_type):
    """(carbon, coreservices, corefoundation) CDLLs with their signatures set."""
    import ctypes
    from ctypes import POINTER, c_int32, c_uint8, c_uint16, c_uint32, c_ulong, c_void_p
    carbon = ctypes.CDLL(_CARBON)
    carbon.GetApplicationEventTarget.argtypes = []
    carbon.GetApplicationEventTarget.restype = c_void_p
    # RegisterEventHotKey(UInt32 code, UInt32 mods, EventHotKeyID id (by value),
    #                     EventTargetRef, OptionBits, EventHotKeyRef *out)
    carbon.RegisterEventHotKey.argtypes = [c_uint32, c_uint32, hotkey_id, c_void_p, c_uint32,
                                           POINTER(c_void_p)]
    carbon.RegisterEventHotKey.restype = c_int32
    carbon.UnregisterEventHotKey.argtypes = [c_void_p]
    carbon.UnregisterEventHotKey.restype = c_int32
    # InstallEventHandler(target, EventHandlerUPP, ItemCount, const EventTypeSpec *, void *,
    #                     EventHandlerRef *)
    carbon.InstallEventHandler.argtypes = [c_void_p, handler_type, c_ulong, POINTER(type_spec),
                                           c_void_p, POINTER(c_void_p)]
    carbon.InstallEventHandler.restype = c_int32
    carbon.RemoveEventHandler.argtypes = [c_void_p]
    carbon.RemoveEventHandler.restype = c_int32
    # GetEventParameter(EventRef, EventParamName, EventParamType, EventParamType *outType,
    #                   ByteCount size, ByteCount *outSize, void *outData)
    carbon.GetEventParameter.argtypes = [c_void_p, c_uint32, c_uint32, POINTER(c_uint32), c_ulong,
                                         POINTER(c_ulong), c_void_p]
    carbon.GetEventParameter.restype = c_int32
    carbon.TISCopyCurrentKeyboardLayoutInputSource.argtypes = []
    carbon.TISCopyCurrentKeyboardLayoutInputSource.restype = c_void_p
    carbon.TISGetInputSourceProperty.argtypes = [c_void_p, c_void_p]
    carbon.TISGetInputSourceProperty.restype = c_void_p
    carbon.LMGetKbdType.argtypes = []
    carbon.LMGetKbdType.restype = c_uint8
    cs = ctypes.CDLL(_CORESERVICES)
    # UCKeyTranslate(const UCKeyboardLayout *, UInt16 vk, UInt16 action, UInt32 modState,
    #                UInt32 kbdType, OptionBits, UInt32 *deadKeyState, UniCharCount max,
    #                UniCharCount *actual, UniChar *out)
    cs.UCKeyTranslate.argtypes = [c_void_p, c_uint16, c_uint16, c_uint32, c_uint32, c_uint32,
                                  POINTER(c_uint32), c_ulong, POINTER(c_ulong), POINTER(c_uint16)]
    cs.UCKeyTranslate.restype = c_int32
    cf = ctypes.CDLL(_COREFOUNDATION)
    cf.CFDataGetBytePtr.argtypes = [c_void_p]
    cf.CFDataGetBytePtr.restype = c_void_p
    cf.CFRelease.argtypes = [c_void_p]
    cf.CFRelease.restype = None
    return carbon, cs, cf


class _MacBackend(_Backend):
    """Carbon hot keys (see module docstring). Everything runs on the main thread.

    ``carbon``/``cs``/``cf``/``version`` are test hooks (fake libraries, macOS version)."""

    name = "macos"

    def __init__(self, parent=None, *, carbon=None, cs=None, cf=None, version=None):
        super().__init__(parent)
        self._carbon, self._cs, self._cf = carbon, cs, cf
        self._version = version
        self._refs: dict[int, object] = {}          # slot -> EventHotKeyRef (c_void_p)
        self._handler = None                         # CFUNCTYPE object: must stay referenced
        self._handler_ref = None
        self._layout_key = None                      # kTISPropertyUnicodeKeyLayoutData
        self._cmap: dict[str, tuple[int, int]] | None = None
        self._cmap_time = 0.0
        self._closed = False

    def start(self) -> str | None:
        import ctypes
        self._HotKeyID, self._TypeSpec, handler_type = _carbon_types()
        if self._carbon is None:
            self._carbon, self._cs, self._cf = _load_carbon(self._HotKeyID, self._TypeSpec,
                                                            handler_type)
            try:
                self._layout_key = ctypes.c_void_p.in_dll(
                    self._carbon, "kTISPropertyUnicodeKeyLayoutData").value
            except Exception:
                traceback.print_exc()     # no layout map: US fallback
        if self._version is None:
            self._version = _macos_version()
        self._handler = handler_type(self._on_event)
        spec = self._TypeSpec(K_EVENT_CLASS_KEYBOARD, K_EVENT_HOTKEY_PRESSED)
        ref = ctypes.c_void_p()
        st = self._carbon.InstallEventHandler(self._carbon.GetApplicationEventTarget(),
                                              self._handler, 1, ctypes.byref(spec), None,
                                              ctypes.byref(ref))
        if st != 0:
            return f"InstallEventHandler: {st}"
        self._handler_ref = ref
        return None

    def register(self, slot: int, qt_key: int, qt_mods: int) -> str | None:
        if self._closed:
            return ERR_UNAVAILABLE
        mapped = qt_to_carbon(qt_key, qt_mods, self._char_map())
        if mapped is None:
            return ERR_UNSUPPORTED
        kvk, mods = mapped
        if macos_refuses_modifiers(mods, self._version or (0, 0)):
            return ERR_OPTION_ONLY
        # Carbon accepts the same key from several apps and notifies all of them: an exclusive
        # test registration fails when somebody else has it, and then we don't take it.
        err = self._probe_raw(kvk, mods)
        if err:
            return err
        st, ref = self._register_raw(kvk, mods, slot, 0)
        if st != 0:
            return self._status_error(st, mods)
        self._refs[slot] = ref
        return None

    def unregister(self, slot: int) -> None:
        ref = self._refs.pop(slot, None)
        if ref is not None:
            st = self._carbon.UnregisterEventHotKey(ref)
            if st != 0:
                print(f"soundboard: UnregisterEventHotKey: {st}")

    def probe(self, qt_key: int, qt_mods: int) -> str | None:
        if self._closed:
            return ERR_UNAVAILABLE
        mapped = qt_to_carbon(qt_key, qt_mods, self._char_map())
        if mapped is None:
            return ERR_UNSUPPORTED
        if macos_refuses_modifiers(mapped[1], self._version or (0, 0)):
            return ERR_OPTION_ONLY
        return self._probe_raw(*mapped)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for slot in list(self._refs):
            try:
                self.unregister(slot)
            except Exception:
                traceback.print_exc()
        if self._handler_ref is not None:
            try:
                self._carbon.RemoveEventHandler(self._handler_ref)
            except Exception:
                traceback.print_exc()
            self._handler_ref = None
        # self._handler stays referenced by this object: a late callback must not hit freed code.

    # --- internals
    def _register_raw(self, kvk: int, mods: int, slot: int, options: int):
        import ctypes
        ref = ctypes.c_void_p()
        hk = self._HotKeyID(HOTKEY_SIGNATURE, slot)
        st = self._carbon.RegisterEventHotKey(kvk, mods, hk,
                                              self._carbon.GetApplicationEventTarget(), options,
                                              ctypes.byref(ref))
        return int(st), ref

    def _probe_raw(self, kvk: int, mods: int) -> str | None:
        st, ref = self._register_raw(kvk, mods, PROBE_SLOT, K_EVENT_HOTKEY_EXCLUSIVE)
        if st != 0:
            return self._status_error(st, mods)
        self._carbon.UnregisterEventHotKey(ref)
        return None

    @staticmethod
    def _status_error(st: int, mods: int) -> str:
        if st == EVENT_HOTKEY_EXISTS_ERR:
            return ERR_TAKEN
        if st == EVENT_INTERNAL_ERR and not mods & (MAC_CMD | MAC_CONTROL):
            return ERR_OPTION_ONLY
        return f"system:{st}"

    def _on_event(self, _call_ref, event, _user_data) -> int:
        """Carbon handler (main thread, inside the Cocoa event loop): only emit; the controller
        handles the press later through its queued connection."""
        try:
            import ctypes
            hk = self._HotKeyID()
            st = self._carbon.GetEventParameter(event, K_EVENT_PARAM_DIRECT_OBJECT,
                                                TYPE_EVENT_HOTKEY_ID, None, ctypes.sizeof(hk),
                                                None, ctypes.byref(hk))
            if st == 0 and hk.signature == HOTKEY_SIGNATURE:
                if hk.id != PROBE_SLOT and hk.id in self._refs:
                    self.activated.emit(int(hk.id))
                return 0
        except Exception:
            traceback.print_exc()
        return EVENT_NOT_HANDLED_ERR

    def _char_map(self) -> dict[str, tuple[int, int]] | None:
        """Layout-aware char -> (kVK, modifiers) map, cached briefly (one sync registers many
        keys); None = use the US table."""
        now = time.monotonic()
        if self._cmap_time and now - self._cmap_time < _LAYOUT_CACHE_S:
            return self._cmap
        try:
            self._cmap = self._layout_char_map()
        except Exception:
            traceback.print_exc()
            self._cmap = None
        self._cmap_time = now
        return self._cmap

    def _layout_char_map(self) -> dict[str, tuple[int, int]] | None:
        """Reverse map of the current keyboard layout, built with UCKeyTranslate over the
        character keys, for the plain, Shift, Option and Option+Shift levels (first hit wins, so
        a character reachable without modifiers keeps its plain key)."""
        import ctypes
        if not self._layout_key or self._cs is None or self._cf is None:
            return None
        c = self._carbon
        src = c.TISCopyCurrentKeyboardLayoutInputSource()
        if not src:
            return None
        try:
            data = c.TISGetInputSourceProperty(src, self._layout_key)
            if not data:
                return None                    # e.g. some input methods: no 'uchr' data
            layout = self._cf.CFDataGetBytePtr(data)
            if not layout:
                return None
            kbd_type = int(c.LMGetKbdType())
            buf = (ctypes.c_uint16 * 8)()
            length = ctypes.c_ulong(0)
            dead = ctypes.c_uint32(0)
            out: dict[str, tuple[int, int]] = {}
            for extra in (0, MAC_SHIFT, MAC_OPTION, MAC_OPTION | MAC_SHIFT):
                for kvk in MAC_CHAR_KVKS:
                    dead.value = 0
                    st = self._cs.UCKeyTranslate(
                        layout, kvk, K_UC_KEY_ACTION_DOWN, (extra >> 8) & 0xFF, kbd_type,
                        K_UC_KEY_TRANSLATE_NO_DEAD_KEYS_MASK, ctypes.byref(dead), len(buf),
                        ctypes.byref(length), buf)
                    if st != 0 or length.value != 1:
                        continue
                    ch = chr(buf[0])
                    if ch.isprintable() and not ch.isspace():
                        out.setdefault(ch, (kvk, extra))
            return out or None
        finally:
            self._cf.CFRelease(src)


def _make_backend(parent=None) -> _Backend | None:
    if IS_WINDOWS:
        return _WindowsBackend(parent)
    if IS_MACOS:
        return _MacBackend(parent)
    return None


# =================================================================================== controller
class NativeHotkeyController(QObject):
    """Keeps the OS hotkeys in sync with the Library; dispatches presses to the engine.
    Same public API as ``hotkeys.HotkeyController`` plus ``backend_name()`` and
    ``unavailable_reason()``."""

    status_changed = Signal()          # availability / failed bindings changed
    error = Signal(str)                # translated
    capture_timed_out = Signal()       # the 15 s safety net re-armed the keys: the UI ends its capture

    def __init__(self, library, engine, parent=None, *, backend=None):
        """``backend`` is a test hook (a ``_Backend``); default: the one of this OS, if any."""
        super().__init__(parent)
        self._library = library
        self._engine = engine
        self._backend = backend if backend is not None else _make_backend(self)
        self._init_error: str | None = None
        self._connected = False                            # backend.activated -> _on_activated
        self._shut_down = False
        self._capturing = False
        self._applied: dict[str, tuple[str, int]] = {}     # action -> (hotkey, slot) held by the OS
        self._slot_action: dict[int, str] = {}
        self._failed: dict[str, str] = {}                  # action -> translated reason
        self._failed_key: dict[str, str] = {}              # action -> hotkey that failed
        self._timed_out: dict[str, str] = {}               # action -> hotkey that timed out
        self._next_slot = 1
        self.last_dispatch: tuple[str, float] | None = None   # (action, perf_counter) for tests

        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(0)
        self._sync_timer.timeout.connect(self._sync)

        # ERR_TIMEOUT is not a verdict on the key: it is retried with a growing delay, like the
        # KDE controller does when kglobalaccel hangs. Each timeout blocked the GUI for up to
        # CALL_TIMEOUT_S, so keys that timed out are left to the retry timer (not re-sent on every
        # Library change), and after one timeout the rest of that sync doesn't call the OS.
        self._retry_ms = RETRY_MIN_MS
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._sync)

        self._capture_timer = QTimer(self)
        self._capture_timer.setSingleShot(True)
        self._capture_timer.setInterval(CAPTURE_TIMEOUT_MS)
        self._capture_timer.timeout.connect(self._on_capture_timeout)

        if self._backend is not None:
            try:
                self._init_error = self._backend.start()
            except Exception as exc:
                traceback.print_exc()
                self._init_error = str(exc) or type(exc).__name__
            if self._init_error:
                print(f"soundboard: global shortcuts not available: {self._init_error}")
            else:
                self._backend.activated.connect(self._on_activated,
                                                Qt.ConnectionType.QueuedConnection)
                self._connected = True

        library.sounds_changed.connect(self._schedule_sync)
        library.settings_changed.connect(self._schedule_sync)
        try:
            from PySide6.QtCore import QCoreApplication
            app = QCoreApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self.shutdown)
        except Exception:
            pass
        # First event-loop turn: the window is connected to error/status_changed by then.
        QTimer.singleShot(0, self, self._initial_sync)

    # ================================================================ public API
    def is_available(self) -> bool:
        return self._backend is not None and not self._init_error and not self._shut_down

    def component(self) -> str:
        return "soundboard"

    def backend_name(self) -> str:
        """"windows", "macos" or "none" (a test backend reports its own name)."""
        if self._backend is None:
            return "none"
        return str(getattr(self._backend, "name", "none"))

    def unavailable_reason(self) -> str | None:
        """Why global shortcuts don't work (translated), or None when they are available."""
        if self.is_available() or self._shut_down:
            return None
        if self._backend is None:
            return tr("Global shortcuts are not available on this system")
        return tr("Global shortcuts could not be started: {error}", error=self._init_error)

    def failed_bindings(self) -> dict[str, str]:
        return dict(self._failed)

    def system_conflict(self, hotkey: str) -> str | None:
        """Description (translated) of ANOTHER app using ``hotkey`` (our own keys ignored).
        The OS doesn't say which app: the text is generic."""
        return tr("another app") if self._probe(hotkey) == ERR_TAKEN else None

    def binding_problem(self, hotkey: str) -> str | None:
        """Full reason (translated) why ``hotkey`` can't be registered right now (taken by
        another app, no such key on this system, refused by macOS), or None. For the capture
        check, which can show it instead of the generic "already used" message."""
        err = self._probe(hotkey)
        if err is None or err in (ERR_TIMEOUT, ERR_UNAVAILABLE):
            return None
        return _reason_text(err)

    def set_capturing(self, on: bool) -> None:
        """Release all our keys while the UI captures one (so they reach the capture widget);
        take them back when it ends, or after 15 s at the latest."""
        on = bool(on) and not self._shut_down
        if on:
            self._capture_timer.start()          # (re)start the safety net
            if self._capturing:
                return
            self._capturing = True
            self._sync()                         # now: the next key press must reach the widget
        else:
            self._capture_timer.stop()
            if not self._capturing:
                return
            self._capturing = False
            # Deferred: the capture usually ends with a commit that changes the Library in the
            # same turn, and one sync then covers both.
            self._schedule_sync()

    def is_capturing(self) -> bool:
        return self._capturing

    def resync(self) -> None:
        """Re-apply every binding (retries failed ones). Safe to call any time."""
        if self._shut_down or not self.is_available():
            return
        self._failed_key.clear()
        self._timed_out.clear()
        self._retry_timer.stop()                 # an explicit request: try now
        self._sync()

    def shutdown(self) -> None:
        """Release every key and stop the backend. Idempotent."""
        if self._shut_down:
            return
        self._capture_timer.stop()
        self._capturing = False
        self._shut_down = True
        self._sync_timer.stop()
        self._retry_timer.stop()
        try:
            self._library.sounds_changed.disconnect(self._schedule_sync)
            self._library.settings_changed.disconnect(self._schedule_sync)
        except Exception:
            pass
        for action in list(self._applied):
            self._release(action)
        if self._backend is not None:
            if self._connected:
                self._connected = False
                try:
                    self._backend.activated.disconnect(self._on_activated)
                except Exception:
                    pass
            try:
                self._backend.close()
            except Exception:
                traceback.print_exc()

    # ================================================================ internals
    def _probe(self, hotkey: str) -> str | None:
        if not self.is_available():
            return None
        try:
            combo = split_hotkey(hotkey)
            if combo is None:
                return None
            if any(split_hotkey(hk) == combo for hk, _slot in self._applied.values()):
                return None                      # ours
            return self._backend.probe(*combo)
        except Exception:
            traceback.print_exc()
            return None

    def _on_capture_timeout(self) -> None:
        was = self._capturing
        self.set_capturing(False)
        if was:
            self.capture_timed_out.emit()

    def _initial_sync(self) -> None:
        if self._shut_down:
            return
        self.status_changed.emit()
        self._sync()

    def _desired(self) -> dict[str, tuple[str, str]]:
        """action -> (hotkey, name for messages) from the Library."""
        want: dict[str, tuple[str, str]] = {}
        for s in self._library.sounds:
            if s.hotkey_play:
                want[f"play/{s.id}"] = (s.hotkey_play, s.name)
            if s.hotkey_stop:
                want[f"stop/{s.id}"] = (s.hotkey_stop, s.name)
        hk = self._library.settings.hotkey_stop_all
        if hk:
            want[STOP_ALL] = (hk, tr("Stop all sounds"))
        hk = self._library.settings.hotkey_pause
        if hk:
            want[PAUSE] = (hk, tr("Pause/resume all sounds"))
        return want

    @Slot()
    def _schedule_sync(self) -> None:
        if not self._shut_down and self.is_available():
            self._sync_timer.start()

    def _sync(self) -> None:
        if self._shut_down or not self.is_available():
            return
        self._sync_timer.stop()                  # this sync covers a pending one
        try:
            self._do_sync()
        except Exception:
            traceback.print_exc()

    def _do_sync(self) -> None:
        enabled = bool(getattr(self._library.settings, "hotkeys_enabled", True))
        active = enabled and not self._capturing
        want = self._desired()
        before_failed = dict(self._failed)
        new_errors: list[str] = []
        transient = False

        if not enabled:
            # Off: nothing is registered, so nothing has failed; turning on retries everything.
            self._failed.clear()
            self._failed_key.clear()
            self._timed_out.clear()
        for action in list(self._failed):
            if action not in want:
                del self._failed[action]
                self._failed_key.pop(action, None)
                self._timed_out.pop(action, None)

        # 1) release first (a key may move between our actions)
        for action, (hk, _slot) in list(self._applied.items()):
            if not active or action not in want or want[action][0] != hk:
                self._release(action)

        # 2) bind
        retry_pending = self._retry_timer.isActive()   # False when the retry timer runs this sync
        stalled = False
        if active:
            for action, (hk, label) in want.items():
                if action in self._applied:
                    continue
                if self._failed_key.get(action) == hk:
                    continue                     # already failed with this key: retry on resync()
                if retry_pending and self._timed_out.get(action) == hk:
                    transient = True             # left to the retry timer
                    continue
                self._failed.pop(action, None)
                self._failed_key.pop(action, None)
                self._timed_out.pop(action, None)
                if stalled:                      # the OS isn't answering: don't wait again
                    reason, retry = _reason_text(ERR_TIMEOUT), True
                else:
                    reason, retry = self._bind(action, hk)
                    stalled = retry
                if reason is None:
                    continue
                self._failed[action] = reason
                if retry:
                    transient = True             # no verdict on the key: _failed_key stays unset
                    self._timed_out[action] = hk
                else:
                    self._failed_key[action] = hk
                if before_failed.get(action) != reason:
                    new_errors.append(tr("Shortcut {key} for «{name}» not activated: {reason}",
                                         key=hk, name=label,
                                         reason=reason[0].lower() + reason[1:]))

        if transient:
            self._schedule_retry()
        else:
            self._retry_timer.stop()
            self._retry_ms = RETRY_MIN_MS

        if self._failed != before_failed:
            self.status_changed.emit()
        for msg in new_errors:
            self.error.emit(msg)

    def _schedule_retry(self) -> None:
        if self._shut_down or self._retry_timer.isActive():
            return
        print(f"soundboard: global shortcuts: the system did not answer, retrying in "
              f"{self._retry_ms / 1000:g} s")
        self._retry_timer.start(self._retry_ms)
        self._retry_ms = min(self._retry_ms * 2, RETRY_MAX_MS)

    def _alloc_slot(self) -> int:
        """Next free slot, counting up (a late press for a just-released slot can't hit the new
        action that took its place)."""
        for _ in range(MAX_SLOT):
            slot = self._next_slot
            self._next_slot = slot % MAX_SLOT + 1
            if slot not in self._slot_action:
                return slot
        raise RuntimeError("no free hotkey slot")

    def _bind(self, action: str, hotkey: str) -> tuple[str | None, bool]:
        """Register one key: (None, False) on success, else (translated reason, transient).
        Transient (the OS didn't answer in time) says nothing about the key."""
        combo = split_hotkey(hotkey)
        if combo is None:
            return tr("Invalid shortcut"), False
        slot = self._alloc_slot()
        try:
            err = self._backend.register(slot, combo[0], combo[1])
        except Exception:
            traceback.print_exc()
            err = "system:exception"
        if err is None:
            self._applied[action] = (hotkey, slot)
            self._slot_action[slot] = action
            return None, False
        return _reason_text(err), err == ERR_TIMEOUT

    def _release(self, action: str) -> None:
        entry = self._applied.pop(action, None)
        if entry is None:
            return
        slot = entry[1]
        self._slot_action.pop(slot, None)
        try:
            self._backend.unregister(slot)
        except Exception:
            traceback.print_exc()

    @Slot(int)
    def _on_activated(self, slot: int) -> None:
        try:
            if self._shut_down or self._capturing:
                return
            if not getattr(self._library.settings, "hotkeys_enabled", True):
                return
            action = self._slot_action.get(int(slot))
            if action is not None:
                self._dispatch(action)
        except Exception:
            traceback.print_exc()

    def _dispatch(self, action: str) -> None:
        engine = self._engine
        if engine is None:
            return
        if action == STOP_ALL:
            self.last_dispatch = (action, time.perf_counter())
            engine.stop_all()
            return
        if action == PAUSE:
            self.last_dispatch = (action, time.perf_counter())
            engine.toggle_pause()
            return
        kind, _, sound_id = action.partition("/")
        if not sound_id or self._library.get(sound_id) is None:
            return
        self.last_dispatch = (action, time.perf_counter())
        if kind == "play":
            engine.trigger(sound_id)
        elif kind == "stop":
            engine.stop(sound_id)


def _reason_text(err: str) -> str:
    """Translated reason for a backend error code."""
    code, _, detail = (err or "").partition(":")
    if code == ERR_TAKEN:
        return tr("Already used by {owner}", owner=tr("another app"))
    if code == ERR_UNSUPPORTED:
        return tr("This key can't be used for global shortcuts on this system")
    if code == ERR_OPTION_ONLY:
        return tr("macOS doesn't allow this shortcut without Command (⌘) or Control (⌃)")
    if code == ERR_TIMEOUT:
        return tr("The system didn't respond")
    if code == ERR_UNAVAILABLE:
        return tr("Global shortcuts are not available on this system")
    return tr("Refused by the system (error {code})", code=detail or code)
