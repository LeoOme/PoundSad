"""NativeHotkeyController (Windows/macOS global hotkeys) without Windows or macOS.

* controller logic with a fake backend injected through ``backend=``: sync with the Library
  (debounced), enable/disable, capture (keys released, then taken back; 15 s safety net), failed
  bindings and their messages, system_conflict, dispatch to a fake engine, shutdown;
* the pure key-mapping functions (Qt -> Windows virtual keys / Carbon kVK codes);
* the Windows backend's thread/queue/timeout machinery with a fake user32 (the real ctypes
  calls are NOT exercised here), and the macOS backend's logic with fake Carbon libraries
  (exclusive test registration, error mapping, event callback through a real CFUNCTYPE,
  layout reverse map).

Run: QT_QPA_PLATFORM=offscreen python3 tests/test_hotkeys_native.py
"""
import os
import queue
import sys
import tempfile
import threading
import time
import wave

from _util import check, pump, summary, wait_for

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp()
os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, "config")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication(sys.argv)

from soundboard import hotkeys_native as hn  # noqa: E402
from soundboard.config import Library  # noqa: E402
from soundboard.hotkeys_native import (ERR_TAKEN, ERR_UNSUPPORTED, MAC_CMD, MAC_CONTROL,  # noqa: E402
                                       MAC_OPTION, MAC_SHIFT, NativeHotkeyController,
                                       WIN_MOD_ALT, WIN_MOD_CONTROL, WIN_MOD_NOREPEAT,
                                       WIN_MOD_SHIFT, WIN_MOD_WIN, _Backend,
                                       macos_refuses_modifiers, qt_to_carbon, qt_to_windows,
                                       split_hotkey)

TAKEN_TEXT = "Già usata da un'altra app"


def silent_wav(path: str) -> str:
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0\0" * 800)
    return path


class FakeEngine:
    def __init__(self):
        self.calls = []

    def trigger(self, sid): self.calls.append(("trigger", sid))
    def stop(self, sid): self.calls.append(("stop", sid))
    def stop_all(self): self.calls.append(("stop_all", None))
    def toggle_pause(self): self.calls.append(("toggle_pause", None))


class FakeBackend(_Backend):
    name = "fake"

    def __init__(self):
        super().__init__()
        self.keys: dict[int, tuple[int, int]] = {}
        self.taken: set[tuple[int, int]] = set()
        self.unsupported: set[tuple[int, int]] = set()
        self.timeouts = 0                # next N register() calls: the OS doesn't answer
        self.unavailable = False         # register() answers "backend gone"
        self.calls: list[tuple] = []
        self.probes: list[tuple[int, int]] = []
        self.started = 0
        self.closed = 0

    def start(self):
        self.started += 1
        return None

    def register(self, slot, key, mods):
        self.calls.append(("register", slot, key, mods))
        if self.timeouts:
            self.timeouts -= 1
            return hn.ERR_TIMEOUT
        if self.unavailable:
            return hn.ERR_UNAVAILABLE
        if (key, mods) in self.unsupported:
            return ERR_UNSUPPORTED
        if (key, mods) in self.taken or (key, mods) in self.keys.values() or slot in self.keys:
            return ERR_TAKEN
        self.keys[slot] = (key, mods)
        return None

    def unregister(self, slot):
        self.calls.append(("unregister", slot))
        self.keys.pop(slot, None)

    def probe(self, key, mods):
        self.probes.append((key, mods))
        if (key, mods) in self.unsupported:
            return ERR_UNSUPPORTED
        if (key, mods) in self.taken or (key, mods) in self.keys.values():
            return ERR_TAKEN
        return None

    def close(self):
        self.closed += 1
        self.keys.clear()

    def held(self) -> set:
        return set(self.keys.values())

    def press(self, hotkey) -> bool:
        combo = split_hotkey(hotkey)
        for slot, c in list(self.keys.items()):
            if c == combo:
                self.activated.emit(slot)
                return True
        return False

    def registers(self) -> int:
        return sum(1 for c in self.calls if c[0] == "register")


C = split_hotkey

# ============================================================== 0) constants and pure mappings
check("Qt modifier constants match Qt",
      (hn.QT_SHIFT, hn.QT_CTRL, hn.QT_ALT, hn.QT_META, hn.QT_KEYPAD)
      == (Qt.ShiftModifier.value, Qt.ControlModifier.value, Qt.AltModifier.value,
          Qt.MetaModifier.value, Qt.KeypadModifier.value)
      and hn.QT_KEY_MASK == (~Qt.KeyboardModifierMask.value) & 0xFFFFFFFF)
check("split_hotkey", C("Ctrl+Alt+F5") == (int(Qt.Key_F5), hn.QT_CTRL | hn.QT_ALT)
      and C("Num+5") == (int(Qt.Key_5), hn.QT_KEYPAD) and C("") is None and C("Ctrl+K, Ctrl+C") is None
      and C(None) is None)
check("4-char codes", hn.fourcc("keyb") == 0x6B657962 and hn.fourcc("----") == 0x2D2D2D2D
      and hn.fourcc("hkid") == 0x686B6964 and hn.K_EVENT_PARAM_DIRECT_OBJECT == 0x2D2D2D2D
      and hn.TYPE_EVENT_HOTKEY_ID == 0x686B6964 and hn.K_EVENT_CLASS_KEYBOARD == 0x6B657962)


def win(text, scan=None):
    return qt_to_windows(*C(text), vk_scan=scan)


def mac(text, cmap=None):
    return qt_to_carbon(*C(text), char_map=cmap)


win_cases = {
    "Ctrl+A": (0x41, WIN_MOD_CONTROL), "Alt+F12": (0x7B, WIN_MOD_ALT),
    "Meta+Shift+F24": (0x87, WIN_MOD_WIN | WIN_MOD_SHIFT), "F1": (0x70, 0),
    "Ctrl+Alt+Shift+Meta+Z": (0x5A, WIN_MOD_CONTROL | WIN_MOD_ALT | WIN_MOD_SHIFT | WIN_MOD_WIN),
    "Ctrl+7": (0x37, WIN_MOD_CONTROL), "Num+5": (0x65, 0), "Num+0": (0x60, 0),
    "Num+*": (0x6A, 0), "Num++": (0x6B, 0), "Num+-": (0x6D, 0), "Num+/": (0x6F, 0),
    "Num+.": (0x6E, 0), "Num+Enter": (0x0D, 0), "Num+Left": (0x25, 0),
    "Ctrl+Left": (0x25, WIN_MOD_CONTROL), "Ctrl+Up": (0x26, WIN_MOD_CONTROL),
    "Ctrl+Right": (0x27, WIN_MOD_CONTROL), "Ctrl+Down": (0x28, WIN_MOD_CONTROL),
    "Ctrl+Home": (0x24, WIN_MOD_CONTROL), "Ctrl+End": (0x23, WIN_MOD_CONTROL),
    "Ctrl+PgUp": (0x21, WIN_MOD_CONTROL), "Ctrl+PgDown": (0x22, WIN_MOD_CONTROL),
    "Ctrl+Ins": (0x2D, WIN_MOD_CONTROL), "Ctrl+Del": (0x2E, WIN_MOD_CONTROL),
    "Shift+Esc": (0x1B, WIN_MOD_SHIFT), "Ctrl+Backspace": (0x08, WIN_MOD_CONTROL),
    "Ctrl+Tab": (0x09, WIN_MOD_CONTROL), "Ctrl+Space": (0x20, WIN_MOD_CONTROL),
    "Ctrl+Return": (0x0D, WIN_MOD_CONTROL), "Pause": (0x13, 0), "Print": (0x2C, 0),
    "Volume Up": (0xAF, 0), "Volume Down": (0xAE, 0), "Volume Mute": (0xAD, 0),
    "Media Play": (0xB3, 0), "Toggle Media Play/Pause": (0xB3, 0), "Media Next": (0xB0, 0),
    "Media Previous": (0xB1, 0), "Media Stop": (0xB2, 0),
    "Ctrl+;": (0xBA, WIN_MOD_CONTROL), "Ctrl+[": (0xDB, WIN_MOD_CONTROL),
    "Ctrl+!": (0x31, WIN_MOD_CONTROL | WIN_MOD_SHIFT), "Alt+?": (0xBF, WIN_MOD_ALT | WIN_MOD_SHIFT),
}
bad = {t: (win(t), want) for t, want in win_cases.items() if win(t) != want}
check("Windows: Qt key -> VK/MOD (US layout)", not bad, str(bad))
check("Windows: Backtab = Shift+Tab", qt_to_windows(int(Qt.Key_Backtab), 0) == (0x09, WIN_MOD_SHIFT))
check("Windows: no equivalent -> None", win("F25") is None and win("Ctrl+È") is None
      and qt_to_windows(int(Qt.Key_LaunchG), 0) is None)


def azerty_scan(ch):     # VkKeyScanW of a French layout (subset): digits need Shift
    table = {"&": 0x31, "1": 0x131, "é": 0x32, "2": 0x132, "è": 0x37, "!": 0xDF, ")": 0xDB,
             "@": 0x630}   # AltGr+0 (Ctrl+Alt)
    return table.get(ch, -1)


check("Windows: layout-aware characters through VkKeyScanW",
      win("Ctrl+1", azerty_scan) == (0x31, WIN_MOD_CONTROL | WIN_MOD_SHIFT)
      and win("Ctrl+&", azerty_scan) == (0x31, WIN_MOD_CONTROL)
      and win("Ctrl+È", azerty_scan) == (0x37, WIN_MOD_CONTROL)       # Qt reports "È"
      and win("Ctrl+!", azerty_scan) == (0xDF, WIN_MOD_CONTROL)
      and win("Shift+@", azerty_scan) == (0x30, WIN_MOD_SHIFT | WIN_MOD_CONTROL | WIN_MOD_ALT)
      and win("Ctrl+A", azerty_scan) == (0x41, WIN_MOD_CONTROL)       # letters: VK_A by definition
      and win("Ctrl+;", azerty_scan) is None)                         # not on that layout

mac_cases = {
    "Ctrl+A": (0x00, MAC_CMD), "Meta+A": (0x00, MAC_CONTROL), "Alt+Shift+F1": (0x7A, MAC_OPTION | MAC_SHIFT),
    "Ctrl+Meta+Alt+Shift+Z": (0x06, MAC_CMD | MAC_CONTROL | MAC_OPTION | MAC_SHIFT),
    "F2": (0x78, 0), "F5": (0x60, 0), "F12": (0x6F, 0), "F13": (0x69, 0), "F20": (0x5A, 0),
    "Num+1": (0x53, 0), "Num+0": (0x52, 0), "Num+8": (0x5B, 0), "Num+9": (0x5C, 0),
    "Num+*": (0x43, 0), "Num++": (0x45, 0), "Num+-": (0x4E, 0), "Num+/": (0x4B, 0),
    "Num+.": (0x41, 0), "Num+=": (0x51, 0), "Num+Enter": (0x4C, 0), "Num+Left": (0x7B, 0),
    "Ctrl+Backspace": (0x33, MAC_CMD), "Ctrl+Del": (0x75, MAC_CMD), "Ctrl+Return": (0x24, MAC_CMD),
    "Ctrl+Esc": (0x35, MAC_CMD), "Ctrl+Space": (0x31, MAC_CMD), "Ctrl+Tab": (0x30, MAC_CMD),
    "Ctrl+Up": (0x7E, MAC_CMD), "Ctrl+Down": (0x7D, MAC_CMD), "Ctrl+Right": (0x7C, MAC_CMD),
    "Ctrl+Home": (0x73, MAC_CMD), "Ctrl+End": (0x77, MAC_CMD), "Ctrl+PgUp": (0x74, MAC_CMD),
    "Ctrl+PgDown": (0x79, MAC_CMD), "Ctrl+Ins": (0x72, MAC_CMD),
    "Ctrl+1": (0x12, MAC_CMD), "Ctrl+5": (0x17, MAC_CMD), "Ctrl+0": (0x1D, MAC_CMD),
    "Ctrl+!": (0x12, MAC_CMD | MAC_SHIFT), "Ctrl+;": (0x29, MAC_CMD), "Ctrl+`": (0x32, MAC_CMD),
    "Volume Up": (0x48, 0),
}
bad = {t: (mac(t), want) for t, want in mac_cases.items() if mac(t) != want}
check("macOS: Qt key -> kVK/Carbon mods (Ctrl=Command, Meta=Control)", not bad, str(bad))
check("macOS: no equivalent -> None", mac("F21") is None and mac("Media Play") is None
      and mac("Print") is None and mac("Ctrl+È") is None)
azerty_mac = {"a": (0x0C, 0), "q": (0x00, 0), "&": (0x12, 0), "1": (0x12, MAC_SHIFT),
              "å": (0x0C, MAC_OPTION)}
check("macOS: layout map used for characters",
      mac("Ctrl+A", azerty_mac) == (0x0C, MAC_CMD) and mac("Ctrl+Q", azerty_mac) == (0x00, MAC_CMD)
      and mac("Ctrl+1", azerty_mac) == (0x12, MAC_CMD | MAC_SHIFT)
      and mac("Alt+Å", azerty_mac) == (0x0C, MAC_OPTION)
      and mac("Ctrl+Z", azerty_mac) is None)
check("macOS 15.0/15.1 refuse Option/Shift-only hotkeys",
      macos_refuses_modifiers(MAC_OPTION, (15, 0)) and macos_refuses_modifiers(MAC_OPTION | MAC_SHIFT, (15, 1))
      and not macos_refuses_modifiers(MAC_OPTION, (15, 2))
      and not macos_refuses_modifiers(MAC_OPTION, (14, 6))
      and not macos_refuses_modifiers(MAC_OPTION | MAC_CMD, (15, 0))
      and not macos_refuses_modifiers(MAC_OPTION | MAC_CONTROL, (15, 0))
      and not macos_refuses_modifiers(MAC_SHIFT, (15, 0)) and not macos_refuses_modifiers(0, (15, 0)))

# ============================================================== 1) no backend (Linux)
# (Windows/macOS have a real backend here: test_native_backends.py covers it)
lib = Library(os.path.join(tmp, "cfg0"))
if sys.platform.startswith("linux"):
    plain = NativeHotkeyController(lib, FakeEngine())
    pump(0.05)
    check("Linux: no backend, not available", not plain.is_available() and plain.backend_name() == "none")
    check("Linux: unavailable reason", plain.unavailable_reason()
          == "Scorciatoie globali non disponibili su questo sistema", str(plain.unavailable_reason()))
    check("Linux: API safe without backend", plain.failed_bindings() == {} and plain.system_conflict("Ctrl+F1") is None
          and plain.binding_problem("Ctrl+F1") is None)
    plain.set_capturing(True)
    plain.set_capturing(False)
    plain.resync()
    plain.shutdown()
    plain.shutdown()
    check("Linux: shutdown idempotent", not plain.is_available())


class BrokenBackend(FakeBackend):
    def start(self):
        return "boom"


broken = NativeHotkeyController(lib, FakeEngine(), backend=BrokenBackend())
check("backend start error: unavailable with a reason",
      not broken.is_available() and "boom" in (broken.unavailable_reason() or "")
      and broken.unavailable_reason().startswith("Impossibile avviare"), str(broken.unavailable_reason()))
broken.shutdown()

# ============================================================== 2) controller with a fake backend
lib = Library(os.path.join(tmp, "cfg1"))
wav = silent_wav(os.path.join(tmp, "s.wav"))
ids = [lib.add_sound(wav, f"S{i}").id for i in range(4)]
lib.update_sound(ids[0], hotkey_play="Ctrl+Alt+F1")
lib.update_sound(ids[0], hotkey_stop="Ctrl+Alt+F2")
lib.update_sound(ids[1], hotkey_play="Num+5")
lib.update_settings(hotkey_stop_all="Ctrl+Alt+F9")
engine = FakeEngine()
fb = FakeBackend()
ctrl = NativeHotkeyController(lib, engine, backend=fb)
errors, statuses, timeouts = [], [], []
ctrl.error.connect(errors.append)
ctrl.status_changed.connect(lambda: statuses.append(1))
ctrl.capture_timed_out.connect(lambda: timeouts.append(1))
check("available with a backend", ctrl.is_available() and ctrl.backend_name() == "fake"
      and ctrl.unavailable_reason() is None and fb.started == 1)
check("registration deferred to the event loop", fb.held() == set())
pump(0.05)
want = {C("Ctrl+Alt+F1"), C("Ctrl+Alt+F2"), C("Num+5"), C("Ctrl+Alt+F9")}
check("initial sync registers every key", fb.held() == want and not ctrl.failed_bindings(), str(fb.held()))
check("initial status_changed", len(statuses) >= 1 and not errors)

# dispatch
fb.press("Ctrl+Alt+F1")
check("press is queued (not handled inside the OS callback)", engine.calls == [])
pump(0.05)
fb.press("Ctrl+Alt+F2")
fb.press("Ctrl+Alt+F9")
fb.press("Num+5")
pump(0.05)
check("presses dispatched to the engine",
      engine.calls == [("trigger", ids[0]), ("stop", ids[0]), ("stop_all", None), ("trigger", ids[1])],
      str(engine.calls))
check("last_dispatch", ctrl.last_dispatch and ctrl.last_dispatch[0] == f"play/{ids[1]}")
lib.update_settings(hotkey_pause="Ctrl+Alt+F8"); pump(0.3)
check("pause key registered", C("Ctrl+Alt+F8") in fb.held(), str(fb.held()))
engine.calls.clear()
fb.press("Ctrl+Alt+F8"); pump(0.05)
check("pause key toggles pause", engine.calls == [("toggle_pause", None)]
      and ctrl.last_dispatch[0] == "pause", str(engine.calls))
lib.update_settings(hotkey_pause=None); pump(0.3)
check("pause key released", C("Ctrl+Alt+F8") not in fb.held(), str(fb.held()))
engine.calls.clear()

# debounced sync
n0 = fb.registers()
lib.update_sound(ids[2], hotkey_play="Ctrl+Alt+F3")
lib.update_sound(ids[3], hotkey_play="Ctrl+Alt+F4")
lib.update_sound(ids[1], hotkey_play="Ctrl+Alt+F5")
check("changes not applied synchronously", C("Ctrl+Alt+F3") not in fb.held())
pump(0.05)
want = {C("Ctrl+Alt+F1"), C("Ctrl+Alt+F2"), C("Ctrl+Alt+F3"), C("Ctrl+Alt+F4"), C("Ctrl+Alt+F5"),
        C("Ctrl+Alt+F9")}
check("debounced: one sync for three changes, old key released", fb.held() == want
      and fb.registers() - n0 == 3, f"{fb.held()} {fb.registers() - n0}")
# a key moving between two of our actions
lib.update_sound(ids[1], hotkey_play=None)
lib.update_sound(ids[2], hotkey_play="Ctrl+Alt+F5")
pump(0.05)
check("key moved between actions", C("Ctrl+Alt+F5") in fb.held() and C("Ctrl+Alt+F3") not in fb.held()
      and not ctrl.failed_bindings(), str(ctrl.failed_bindings()))
engine.calls.clear()
fb.press("Ctrl+Alt+F5")
pump(0.05)
check("moved key triggers its new action", engine.calls == [("trigger", ids[2])], str(engine.calls))
lib.remove_sound(ids[3])
pump(0.05)
check("removed sound: key released", C("Ctrl+Alt+F4") not in fb.held())

# enable / disable
lib.update_settings(hotkeys_enabled=False)
pump(0.05)
check("disabled: everything unregistered", fb.held() == set())
engine.calls.clear()
ctrl._on_activated(1)
pump(0.02)
check("disabled: no dispatch", engine.calls == [])
lib.update_settings(hotkeys_enabled=True)
pump(0.05)
check("enabled again: registered again", fb.held() == {C("Ctrl+Alt+F1"), C("Ctrl+Alt+F2"),
                                                       C("Ctrl+Alt+F5"), C("Ctrl+Alt+F9")})

# capture
held_before = fb.held()
ctrl.set_capturing(True)
check("capture: keys released immediately", ctrl.is_capturing() and fb.held() == set())
check("capture: nothing to press", not fb.press("Ctrl+Alt+F1"))
ctrl.set_capturing(True)          # restart the safety net, no double work
ctrl.set_capturing(False)
check("capture end: re-registration deferred", not ctrl.is_capturing())
pump(0.05)
check("capture end: keys back", fb.held() == held_before)
ctrl._capture_timer.setInterval(200)
ctrl.set_capturing(True)
check("capture again", fb.held() == set())
wait_for(lambda: timeouts, 2)
pump(0.05)
check("15 s safety net: capture_timed_out and keys back",
      timeouts == [1] and not ctrl.is_capturing() and fb.held() == held_before)
ctrl._capture_timer.setInterval(hn.CAPTURE_TIMEOUT_MS)

# failed bindings
errors.clear()
statuses.clear()
fb.taken.add(C("Ctrl+Shift+F7"))
lib.update_sound(ids[1], hotkey_play="Ctrl+Shift+F7")
pump(0.05)
fail = ctrl.failed_bindings()
check("key taken by another app: failed binding", fail == {f"play/{ids[1]}": TAKEN_TEXT}, str(fail))
check("error message once, status_changed", len(errors) == 1 and "Ctrl+Shift+F7" in errors[0]
      and "«S1»" in errors[0] and "già usata da un'altra app" in errors[0] and statuses, str(errors))
n0 = fb.registers()
lib.update_sound(ids[0], name="S0 renamed")
pump(0.05)
check("failed key not retried on every sync, no repeated error", fb.registers() == n0 and len(errors) == 1)
ctrl.resync()
check("resync retries (still taken: no new error)", fb.registers() == n0 + 1 and len(errors) == 1
      and ctrl.failed_bindings() == fail)
fb.taken.clear()
statuses.clear()
ctrl.resync()
check("resync after the other app released it", not ctrl.failed_bindings()
      and C("Ctrl+Shift+F7") in fb.held() and statuses)
fb.unsupported.add(C("Ctrl+F8"))
lib.update_settings(hotkey_stop_all="Ctrl+F8")
pump(0.05)
check("unsupported key: failed with its reason", ctrl.failed_bindings().get("stop_all")
      == "Questo tasto non può essere usato per le scorciatoie globali su questo sistema",
      str(ctrl.failed_bindings()))
check("unsupported key: message", "«Ferma tutti i suoni»" in errors[-1], errors[-1])
lib.update_settings(hotkey_stop_all="Ctrl+F9")
pump(0.05)
check("changed key: failure cleared", "stop_all" not in ctrl.failed_bindings()
      and C("Ctrl+F9") in fb.held())
lib.update_settings(hotkeys_enabled=False)
fb.taken.add(C("Ctrl+F9"))
pump(0.05)
check("disabled: no failures reported", ctrl.failed_bindings() == {})
lib.update_settings(hotkeys_enabled=True)
pump(0.05)
check("enabled: failure detected again", set(ctrl.failed_bindings()) == {"stop_all"})
fb.taken.clear()
ctrl.resync()

# transient failure (the OS didn't answer): reported, then retried by itself (no resync())
errors.clear()
ctrl._retry_ms = 100
fb.timeouts = 2
lib.update_settings(hotkey_stop_all="Ctrl+F6")
pump(0.05)
check("timeout: reported as failed, a retry is scheduled",
      ctrl.failed_bindings().get("stop_all") == "Il sistema non ha risposto"
      and ctrl._retry_timer.isActive() and len(errors) == 1, str(ctrl.failed_bindings()))
check("timeout: the key is not marked as refused", "stop_all" not in ctrl._failed_key)
wait_for(lambda: "stop_all" not in ctrl.failed_bindings(), 3)
check("timeout: the retry registers it, without resync() and without a second error",
      "stop_all" not in ctrl.failed_bindings() and C("Ctrl+F6") in fb.held() and len(errors) == 1,
      str(ctrl.failed_bindings()))
check("timeout: backoff reset after a clean sync",
      not ctrl._retry_timer.isActive() and ctrl._retry_ms == hn.RETRY_MIN_MS)
lib.update_settings(hotkey_stop_all="Ctrl+F9")
pump(0.05)

# several keys time out: one blocking call per sync, and none while the retry is pending
errors.clear()
ctrl._retry_ms = 60_000
fb.timeouts = 100                                    # the hotkey thread hangs
n0 = fb.registers()
lib.update_sound(ids[0], hotkey_stop="Ctrl+F2")
lib.update_sound(ids[1], hotkey_stop="Ctrl+F3")
pump(0.05)
timed = {a for a, r in ctrl.failed_bindings().items() if r == "Il sistema non ha risposto"}
check("hung OS: one call in the sync, both keys reported as not answered",
      fb.registers() == n0 + 1 and {f"stop/{ids[0]}", f"stop/{ids[1]}"} <= timed, str(timed))
n1 = fb.registers()
lib.update_settings(mic_volume=0.5)                  # e.g. dragging a volume slider
pump(0.05)
check("hung OS: a Library change doesn't call it again while the retry is pending",
      fb.registers() == n1 and timed <= set(ctrl.failed_bindings()))
fb.timeouts = 0
ctrl.resync()
check("resync: tries now, keys registered", not ctrl.failed_bindings()
      and {C("Ctrl+F2"), C("Ctrl+F3")} <= fb.held() and not ctrl._retry_timer.isActive(),
      str(ctrl.failed_bindings()))
lib.update_sound(ids[0], hotkey_stop="")
lib.update_sound(ids[1], hotkey_stop="")
pump(0.05)

# backend gone: a verdict, not retried forever
fb.unavailable = True
lib.update_settings(hotkey_stop_all="Ctrl+F6")
pump(0.05)
check("unavailable: failed, no retry scheduled",
      "stop_all" in ctrl.failed_bindings() and not ctrl._retry_timer.isActive()
      and ctrl._failed_key.get("stop_all") == "Ctrl+F6")
fb.unavailable = False
lib.update_settings(hotkey_stop_all="Ctrl+F9")
pump(0.05)
ctrl._retry_ms = hn.RETRY_MIN_MS

# system_conflict / binding_problem
fb.taken.add(C("Ctrl+Alt+F11"))
fb.unsupported.add(C("Ctrl+F10"))
fb.probes.clear()
check("system_conflict: another app", ctrl.system_conflict("Ctrl+Alt+F11") == "un'altra app")
check("system_conflict: free key", ctrl.system_conflict("Ctrl+Alt+F12") is None)
check("system_conflict: own key ignored without asking the OS",
      ctrl.system_conflict("ctrl+alt+f1") is None and C("Ctrl+Alt+F1") not in fb.probes)
check("system_conflict: invalid text", ctrl.system_conflict("Ctrl+K, Ctrl+C") is None)
check("binding_problem: full reasons", ctrl.binding_problem("Ctrl+Alt+F11") == TAKEN_TEXT
      and ctrl.binding_problem("Ctrl+F10").startswith("Questo tasto")
      and ctrl.binding_problem("Ctrl+Alt+F12") is None)

# HotkeyBridge + HotkeyEdit: the capture widget drives set_capturing
from soundboard.ui.hotkey_edit import HotkeyBridge, HotkeyEdit  # noqa: E402

bridge = HotkeyBridge(lib, ctrl)
edit = HotkeyEdit(bridge)
edit.show()
pump(0.05)
held_before = fb.held()
edit.start_capture()
check("HotkeyEdit capture releases the keys", ctrl.is_capturing() and fb.held() == set())
edit.cancel_capture()
pump(0.05)
check("HotkeyEdit cancel takes them back", not ctrl.is_capturing() and fb.held() == held_before)
check("bridge sees the controller", bridge.available() and bridge.status()[1] == "ok", str(bridge.status()))
edit.hide()

# shutdown
engine.calls.clear()
slots = list(fb.keys)
ctrl.shutdown()
check("shutdown: everything unregistered, backend closed once",
      fb.held() == set() and fb.closed == 1 and not ctrl.is_available())
ctrl.shutdown()
check("shutdown idempotent", fb.closed == 1)
for s in slots:
    fb.activated.emit(s)
lib.update_sound(ids[0], hotkey_play="Ctrl+Alt+F6")
pump(0.05)
check("after shutdown: no dispatch, no registration", engine.calls == [] and fb.held() == set())
check("after shutdown: API safe", ctrl.system_conflict("Ctrl+Alt+F11") is None
      and ctrl.unavailable_reason() is None)

# ============================================================== 3) Windows backend machinery
WM_QUIT = 0x0012


class FakeUser32:
    """user32 stand-in: a blocking message queue and a hotkey table shared by "all apps"."""

    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.registered: dict[int, tuple[int, int]] = {}
        self.raw_mods: list[int] = []
        self.taken: set[tuple[int, int]] = set()
        self.hang: set[int] = set()
        self.threads: set[int] = set()
        self.unregistered: list[int] = []
        self._err = threading.local()

    def last_error(self):
        return getattr(self._err, "code", 0)

    def PeekMessageW(self, *_a):
        return 0

    def GetMessageW(self, pmsg, _hwnd, _a, _b):
        m, w = self.q.get()
        msg = pmsg._obj
        msg.message, msg.wParam = m, w
        return 0 if m == WM_QUIT else 1

    def PostThreadMessageW(self, _tid, m, w, _l):
        self.q.put((m, w))
        return 1

    def RegisterHotKey(self, _hwnd, hid, mods, vk):
        self.threads.add(threading.get_ident())
        if vk in self.hang:
            time.sleep(1.5)
        combo = (mods & ~WIN_MOD_NOREPEAT, vk)
        if combo in self.taken or combo in self.registered.values():
            self._err.code = 1409
            return 0
        self.raw_mods.append(mods)
        self.registered[hid] = combo
        return 1

    def UnregisterHotKey(self, _hwnd, hid):
        self.threads.add(threading.get_ident())
        self.unregistered.append(hid)
        return 1 if self.registered.pop(hid, None) else 0

    def VkKeyScanW(self, ch):
        return hn.us_vk_scan(ch)


fu = FakeUser32()
wb = hn._WindowsBackend(user32=fu, last_error=fu.last_error)
lib = Library(os.path.join(tmp, "cfg2"))
sid = lib.add_sound(wav, "W").id
lib.update_sound(sid, hotkey_play="Ctrl+Alt+P")
lib.update_settings(hotkey_stop_all="Ctrl+!")
engine = FakeEngine()
wctrl = NativeHotkeyController(lib, engine, backend=wb)
werrors = []
wctrl.error.connect(werrors.append)
pump(0.05)
check("windows: started", wctrl.is_available() and wctrl.backend_name() == "windows")
check("windows: keys registered on the hotkey thread with MOD_NOREPEAT",
      set(fu.registered.values()) == {(WIN_MOD_CONTROL | WIN_MOD_ALT, 0x50),
                                      (WIN_MOD_CONTROL | WIN_MOD_SHIFT, 0x31)}
      and all(m & WIN_MOD_NOREPEAT for m in fu.raw_mods)
      and threading.get_ident() not in fu.threads and len(fu.threads) == 1, str(fu.registered))
slot = next(h for h, c in fu.registered.items() if c[1] == 0x50)
fu.q.put((hn.WM_HOTKEY, slot))
check("windows: WM_HOTKEY reaches the engine on the GUI thread",
      wait_for(lambda: engine.calls == [("trigger", sid)], 2), str(engine.calls))
fu.taken.add((WIN_MOD_CONTROL | WIN_MOD_ALT, 0x51))
check("windows: system_conflict via a temporary registration",
      wctrl.system_conflict("Ctrl+Alt+Q") == "un'altra app"
      and wctrl.system_conflict("Ctrl+Alt+R") is None
      and hn.PROBE_SLOT not in fu.registered and hn.PROBE_SLOT in fu.unregistered)
lib.update_sound(sid, hotkey_stop="Ctrl+Alt+Q")
pump(0.05)
check("windows: ERROR_HOTKEY_ALREADY_REGISTERED -> failed binding",
      wctrl.failed_bindings() == {f"stop/{sid}": TAKEN_TEXT} and len(werrors) == 1,
      str(wctrl.failed_bindings()))
fu.hang.add(0x54)                                   # "T": the OS call hangs 1.5 s
t0 = time.monotonic()
lib.update_sound(sid, hotkey_stop="Ctrl+Alt+T")
pump(0.01)
dt = time.monotonic() - t0
check("windows: a hung OS call times out quickly", 0.9 < dt < 1.4
      and wctrl.failed_bindings().get(f"stop/{sid}") == "Il sistema non ha risposto",
      f"{dt:.2f}s {wctrl.failed_bindings()}")
time.sleep(0.8)
check("windows: the late registration is undone", (WIN_MOD_CONTROL | WIN_MOD_ALT, 0x54)
      not in fu.registered.values(), str(fu.registered))
fu.hang.clear()
wctrl.resync()
check("windows: resync registers it", not wctrl.failed_bindings()
      and (WIN_MOD_CONTROL | WIN_MOD_ALT, 0x54) in fu.registered.values())
wctrl.set_capturing(True)
check("windows: capture unregisters synchronously", fu.registered == {})
wctrl.set_capturing(False)
pump(0.05)
check("windows: capture end re-registers", len(fu.registered) == 3, str(fu.registered))
thread = wb._thread
wctrl.shutdown()
check("windows: shutdown releases keys and ends the thread",
      fu.registered == {} and not thread.is_alive())
check("windows: calls after close are refused", wb.register(5, *C("Ctrl+F1")) == hn.ERR_UNAVAILABLE)

# ============================================================== 4) macOS backend logic
import ctypes  # noqa: E402


class FakeCarbon:
    """Carbon stand-in: one hotkey table shared by "all processes" ('others' = other apps)."""

    def __init__(self):
        self.handler = None
        self.spec = None
        self.mine: dict[int, tuple[int, int, int]] = {}    # ref -> (kvk, mods, id)
        self.others: set[tuple[int, int]] = set()
        self.options: list[int] = []
        self.status_for: dict[tuple[int, int], int] = {}
        self.events: dict[int, tuple[int, int]] = {}
        self.next_ref = 100
        self.removed = []

    def GetApplicationEventTarget(self):
        return 4242

    def InstallEventHandler(self, target, handler, n, pspec, _ud, pref):
        self.handler, self.spec = handler, (pspec._obj.eventClass, pspec._obj.eventKind, n, target)
        pref._obj.value = 77
        return 0

    def RemoveEventHandler(self, ref):
        self.removed.append(ref.value)
        return 0

    def RegisterEventHotKey(self, kvk, mods, hkid, target, options, pref):
        self.options.append(options)
        if (kvk, mods) in self.status_for:
            return self.status_for[(kvk, mods)]
        mine = {(k, m) for k, m, _ in self.mine.values()}
        if (kvk, mods) in mine or (options & 1 and (kvk, mods) in self.others):
            return -9878
        self.next_ref += 1
        self.mine[self.next_ref] = (kvk, mods, hkid.id)
        assert hkid.signature == hn.HOTKEY_SIGNATURE and target == 4242
        pref._obj.value = self.next_ref
        return 0

    def UnregisterEventHotKey(self, ref):
        return 0 if self.mine.pop(ref.value, None) else -9877

    def GetEventParameter(self, event, name, typ, _otype, size, _osize, pout):
        if name != hn.K_EVENT_PARAM_DIRECT_OBJECT or typ != hn.TYPE_EVENT_HOTKEY_ID or size != 8:
            return -9870
        sig, hid = self.events[event]
        pout._obj.signature, pout._obj.id = sig, hid
        return 0

    def press(self, kvk, mods, event=1, sig=None):
        hid = next(i for k, m, i in self.mine.values() if (k, m) == (kvk, mods))
        self.events[event] = (sig if sig is not None else hn.HOTKEY_SIGNATURE, hid)
        return self.handler(None, event, None)       # through the real CFUNCTYPE wrapper


fc = FakeCarbon()
mb = hn._MacBackend(carbon=fc, version=(15, 0))
lib = Library(os.path.join(tmp, "cfg3"))
sid = lib.add_sound(wav, "M").id
lib.update_sound(sid, hotkey_play="Ctrl+F1")          # Cmd+F1
lib.update_sound(sid, hotkey_stop="Alt+F2")           # Option+F2: refused on 15.0
engine = FakeEngine()
mctrl = NativeHotkeyController(lib, engine, backend=mb)
pump(0.05)
check("macos: handler installed for keyboard/hotkey-pressed on the app target",
      fc.spec == (0x6B657962, 5, 1, 4242) and mctrl.backend_name() == "macos")
check("macos: Cmd+F1 registered non-exclusively after an exclusive test",
      {(k, m) for k, m, _ in fc.mine.values()} == {(0x7A, MAC_CMD)} and fc.options[:2] == [1, 0],
      f"{fc.mine} {fc.options}")
check("macos 15.0: Option-only refused with a clear reason",
      mctrl.failed_bindings().get(f"stop/{sid}", "").startswith("macOS non consente"),
      str(mctrl.failed_bindings()))
rc = fc.press(0x7A, MAC_CMD)
check("macos: handler returns noErr", rc == 0)
check("macos: press dispatched (queued)", engine.calls == [] and wait_for(
    lambda: engine.calls == [("trigger", sid)], 1), str(engine.calls))
check("macos: foreign signature not handled", fc.press(0x7A, MAC_CMD, event=2, sig=1234)
      == hn.EVENT_NOT_HANDLED_ERR)
fc.others.add((0x78, MAC_CMD))
check("macos: another app's key detected", mctrl.system_conflict("Ctrl+F2") == "un'altra app")
lib.update_sound(sid, hotkey_stop="Ctrl+F2")
pump(0.05)
check("macos: never shadows another app's key", mctrl.failed_bindings() == {f"stop/{sid}": TAKEN_TEXT}
      and (0x78, MAC_CMD) not in {(k, m) for k, m, _ in fc.mine.values()})
fc.status_for[(0x76, MAC_OPTION | MAC_SHIFT)] = -9868
mb._version = (15, 4)
lib.update_sound(sid, hotkey_stop="Alt+Shift+F4")
pump(0.05)
check("macos: eventInternalErr on Option/Shift-only -> same clear reason",
      mctrl.failed_bindings().get(f"stop/{sid}", "").startswith("macOS non consente"))
fc.status_for[(0x60, MAC_CMD)] = -50
lib.update_sound(sid, hotkey_stop="Ctrl+F5")
pump(0.05)
check("macos: other status -> 'refused (error N)'",
      mctrl.failed_bindings().get(f"stop/{sid}") == "Rifiutata dal sistema (errore -50)",
      str(mctrl.failed_bindings()))


# layout reverse map with fake TIS/UCKeyTranslate (French-like: A/Q swapped, & on the 1 key)
class FakeTIS(FakeCarbon):
    def TISCopyCurrentKeyboardLayoutInputSource(self): return 11
    def TISGetInputSourceProperty(self, src, key): return 22 if (src, key) == (11, 33) else None
    def LMGetKbdType(self): return 40


class FakeCS:
    layout = {(0x0C, 0): "a", (0x00, 0): "q", (0x12, 0): "&", (0x12, 2): "1", (0x0C, 2): "A",
              (0x0C, 8): "æ"}

    def UCKeyTranslate(self, layout, kvk, action, modstate, kbd, opts, pdead, maxlen, plen, buf):
        assert layout == 44 and action == 0 and kbd == 40 and opts == 1 and maxlen == 8
        ch = self.layout.get((kvk, modstate))
        plen._obj.value = 1 if ch else 0
        if ch:
            buf[0] = ord(ch)
        return 0


class FakeCF:
    def __init__(self): self.released = []
    def CFDataGetBytePtr(self, data): return 44 if data == 22 else None
    def CFRelease(self, ref): self.released.append(ref)


ft, fcf = FakeTIS(), FakeCF()
lb = hn._MacBackend(carbon=ft, cs=FakeCS(), cf=fcf, version=(14, 0))
lb.start()
lb._layout_key = 33
cmap = lb._char_map()
check("macos: layout reverse map", cmap == {"a": (0x0C, 0), "q": (0x00, 0), "&": (0x12, 0),
                                            "1": (0x12, MAC_SHIFT), "A": (0x0C, MAC_SHIFT),
                                            "æ": (0x0C, MAC_OPTION)} and fcf.released == [11],
      str(cmap))
check("macos: register uses the layout map", lb.register(9, *C("Ctrl+A")) is None
      and (0x0C, MAC_CMD, 9) in ft.mine.values())
lb.close()
lb.close()
check("macos: close unregisters and removes the handler once", ft.mine == {} and ft.removed == [77])

mctrl.shutdown()
check("macos: shutdown releases everything", fc.mine == {} and fc.removed == [77])

sys.exit(summary())
