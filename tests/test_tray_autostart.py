"""Start at login (XDG autostart file), --minimized start, tray icon/menu, close to tray, "Esci".

Safe while the user's own Soundboard runs: temp XDG_CONFIG_HOME (never the real ~/.config),
offscreen, own single-instance socket, no PipeWire router (SOUNDBOARD_NO_ROUTER semantics:
start_router=False), KGlobalAccel component "soundboard_test_tray" (no hotkeys configured), no audio.
The tray's availability is injected (offscreen Qt usually reports no tray).
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

from _util import PROJECT, check, pump, sh, summary, wait_for

TMP = tempfile.mkdtemp(prefix="sb_tray_")
XDG = os.path.join(TMP, "xdg")
os.makedirs(XDG)
COMP = "soundboard_test_tray"
os.environ.update({
    "QT_QPA_PLATFORM": "offscreen",
    "XDG_CONFIG_HOME": XDG,
    "SOUNDBOARD_INSTANCE_ID": f"test_tray_{os.getpid()}",
    "SOUNDBOARD_NO_ROUTER": "1",
    "SOUNDBOARD_HOTKEY_COMPONENT": COMP,
})
REAL_AUTOSTART = os.path.expanduser("~/.config/autostart/soundboard.desktop")
real_autostart_before = os.path.exists(REAL_AUTOSTART)

from soundboard import app as sbapp  # noqa: E402  (sets the audio env vars first)
from soundboard import autostart  # noqa: E402

# ---------------------------------------------------------------------- autostart (no Qt)
path = autostart.autostart_path()
check("autostart path is under the temp XDG_CONFIG_HOME",
      str(path) == os.path.join(XDG, "autostart", "soundboard.desktop"), str(path))
check("autostart: disabled initially", not autostart.is_enabled())
autostart.set_enabled(True)
check("autostart: enable creates the file", path.is_file() and autostart.is_enabled())
text = path.read_text(encoding="utf-8")
lines = text.splitlines()
v = subprocess.run(["desktop-file-validate", str(path)], capture_output=True, text=True)
check("autostart: desktop-file-validate passes", v.returncode == 0 and not (v.stdout + v.stderr).strip(),
      (v.stdout + v.stderr).strip())
proj = os.path.realpath(PROJECT)
# plain python3 only when that is this interpreter (not a venv: its python3 symlinks to the system one)
_which = shutil.which("python3")
plain = bool(_which and os.path.realpath(_which) == os.path.realpath(sys.executable)
             and sys.prefix == sys.base_prefix)
want_exec = ("python3" if plain else autostart._escape(autostart._quote_exec_arg(sys.executable))) \
    + " -m soundboard --minimized"
check(f"autostart: Exec={'python3' if plain else 'sys.executable'} -m soundboard --minimized",
      f"Exec={want_exec}" in lines, str([l for l in lines if l.startswith("Exec")]))
check("autostart: Path= is the project dir" + (", space unquoted" if " " in proj else ""),
      f"Path={proj}" in lines, f"{proj!r}")
# an interpreter path with reserved characters: quoted per the Desktop Entry spec, still valid,
# read back by refresh (which keeps an absolute interpreter already in the entry)
odd_py = os.path.join(TMP, 'odd dir $x `y` "z" \\w it\'s', "python3")
os.makedirs(os.path.dirname(odd_py))
with open(odd_py, "w") as fh:
    fh.write("#!/bin/sh\n")
os.chmod(odd_py, 0o755)
autostart.set_enabled(True, odd_py)
odd_exec = [l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("Exec=")]
v = subprocess.run(["desktop-file-validate", str(path)], capture_output=True, text=True)
check("autostart: quoted odd interpreter path validates",
      v.returncode == 0 and not (v.stdout + v.stderr).strip()
      and odd_exec and odd_exec[0].startswith('Exec="'), (v.stdout + v.stderr).strip() + str(odd_exec))
check("autostart: refresh keeps the entry's absolute interpreter",
      autostart.refresh() and autostart._existing_python() == odd_py, str(autostart._existing_python()))
autostart.set_enabled(True)
for key in ("Type=Application", "Name=PoundSad", "Icon=soundboard", "X-GNOME-Autostart-enabled=true",
            "X-KDE-autostart-after=panel"):
    check(f"autostart: {key}", key in lines)
check("autostart: Comment in English + Comment[it]",
      "Comment=Starts PoundSad at login, so global shortcuts work right away" in lines
      and "Comment[it]=Avvia PoundSad all'accesso, così le scorciatoie globali sono subito attive" in lines,
      str([l for l in lines if l.startswith("Comment")]))
check("autostart: file mode 644", (path.stat().st_mode & 0o777) == 0o644, oct(path.stat().st_mode))
# a Path with a space resolves: run the Exec module from Path= (just import it)
r = subprocess.run([sys.executable, "-c", "import soundboard.app, soundboard.tray"], cwd=proj,
                   capture_output=True, text=True, env={**os.environ, "PYTHONPATH": ""})
check("autostart: package importable from Path=", r.returncode == 0, r.stderr[-300:])

path.write_text(text.replace(f"Path={proj}", "Path=/old/place/soundboard"), encoding="utf-8")
check("autostart: refresh rewrites a stale entry", autostart.refresh()
      and f"Path={proj}" in path.read_text(encoding="utf-8").splitlines())
autostart.set_enabled(False)
check("autostart: disable removes the file", not path.exists() and not autostart.is_enabled())
autostart.set_enabled(False)  # idempotent
check("autostart: refresh does not create it", autostart.refresh() is False and not path.exists())

# install.sh: refreshes an existing entry, never creates one. HOME/XDG in a temp dir and stub
# tools, so nothing touches the user's real menu, mime handlers or KDE cache.
stub = os.path.join(TMP, "stubbin")
os.makedirs(stub)
mime_log = os.path.join(TMP, "xdg-mime.log")
for tool in ("update-desktop-database", "xdg-mime", "kbuildsycoca6"):
    with open(os.path.join(stub, tool), "w") as fh:
        log = f'echo "$*" >> "{mime_log}"\n' if tool == "xdg-mime" else ""
        fh.write(f"#!/bin/sh\n{log}exit 0\n")
    os.chmod(os.path.join(stub, tool), 0o755)
fake_home = os.path.join(TMP, "home")
os.makedirs(fake_home)
# PYTHONUSERBASE: a user-site PySide6 (pip --user) must stay importable under the fake HOME,
# or install.sh rightly warns that the interpreter can't import it.
import site  # noqa: E402
inst_env = {**os.environ, "PYTHONUSERBASE": os.environ.get("PYTHONUSERBASE", site.getuserbase()),
            "HOME": fake_home, "XDG_DATA_HOME": os.path.join(fake_home, "share"),
            "XDG_CONFIG_HOME": os.path.join(fake_home, "cfg"), "PATH": stub + ":" + os.environ["PATH"]}
inst_auto = os.path.join(fake_home, "cfg", "autostart", "soundboard.desktop")
r = subprocess.run(["bash", os.path.join(PROJECT, "install.sh")], env=inst_env, capture_output=True,
                   text=True, timeout=60)
check("install.sh: runs", r.returncode == 0, (r.stdout + r.stderr)[-400:])
check("install.sh: does not enable autostart", not os.path.exists(inst_auto))
check("install.sh: registers soundpad:// and wavelink:// links",
      "default soundboard.desktop x-scheme-handler/soundpad x-scheme-handler/wavelink"
      in open(mime_log).read().splitlines()
      and "MimeType=x-scheme-handler/soundpad;x-scheme-handler/wavelink;"
      in open(os.path.join(fake_home, "share", "applications", "soundboard.desktop")).read().splitlines(),
      open(mime_log).read()[-300:])
os.makedirs(os.path.dirname(inst_auto))
with open(inst_auto, "w") as fh:
    fh.write("[Desktop Entry]\nType=Application\nName=Soundboard\nExec=python3 -m soundboard --minimized\n"
             "Path=/moved/away\n")
r = subprocess.run(["bash", os.path.join(PROJECT, "install.sh")], env=inst_env, capture_output=True,
                   text=True, timeout=60)
got = open(inst_auto).read().splitlines()
check("install.sh: regenerates an existing autostart entry",
      r.returncode == 0 and f"Path={proj}" in got and "X-KDE-autostart-after=panel" in got,
      (r.stdout + r.stderr)[-300:])
menu = os.path.join(fake_home, "share", "applications", "soundboard.desktop")
check("install.sh: menu Exec=python3 by default",
      "Exec=python3 -m soundboard %u" in open(menu).read().splitlines())
r = subprocess.run(["bash", os.path.join(PROJECT, "install.sh")], env={**inst_env, "PYTHON": sys.executable},
                   capture_output=True, text=True, timeout=60)
want = f"Exec={autostart._escape(autostart._quote_exec_arg(sys.executable))} -m soundboard %u"
v = subprocess.run(["desktop-file-validate", menu], capture_output=True, text=True)
check("install.sh: PYTHON= puts its absolute path in the menu Exec (valid entry, no warning)",
      r.returncode == 0 and want in open(menu).read().splitlines() and v.returncode == 0
      and "PySide6" not in r.stderr, (r.stdout + r.stderr)[-300:] + (v.stdout + v.stderr))
no_qt = os.path.join(stub, "python-no-pyside6")
with open(no_qt, "w") as fh:
    fh.write("#!/bin/sh\nexit 1\n")
os.chmod(no_qt, 0o755)
r = subprocess.run(["bash", os.path.join(PROJECT, "install.sh")], env={**inst_env, "PYTHON": no_qt},
                   capture_output=True, text=True, timeout=60)
check("install.sh: warns when the interpreter has no PySide6",
      r.returncode == 0 and "cannot import PySide6" in r.stderr and "PYTHON=/path/to/python" in r.stderr,
      (r.stdout + r.stderr)[-300:])

check("parse_args: --minimized + soundpad uri",
      sbapp.parse_args(["--minimized", "soundpad://sound/url/https://x/y.mp3"])
      == ("soundpad://sound/url/https://x/y.mp3", True))
check("parse_args: plain", sbapp.parse_args([]) == (None, False))

# ---------------------------------------------------------------------- Qt
from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QSystemTrayIcon  # noqa: E402

app = QApplication(sys.argv)
from fakes import FakeEngine, FakeHotkeys, FakeRouter, build_library  # noqa: E402
from soundboard import tray as traymod  # noqa: E402
from soundboard.tray import TrayController, close_notice  # noqa: E402
from soundboard.ui.main_window import MainWindow  # noqa: E402

# --- tray logic with fake engine/router/hotkeys
os.makedirs(os.path.join(TMP, "fk"))
lib = build_library(os.path.join(TMP, "fk"), 3)
eng, router = FakeEngine(lib), FakeRouter()
w = MainWindow(lib, eng, router, hotkeys=FakeHotkeys())
w.resize(1100, 760)
quits = []
notes = []
tray = TrayController(lib, eng, w, lambda: quits.append(1), available=True)
tray.notified.connect(notes.append)
card = w.settings_page.startup
pump(0.1)
check("tray: available -> QSystemTrayIcon created", isinstance(tray.icon, QSystemTrayIcon))
check("tray: quitOnLastWindowClosed off while the tray exists", not app.quitOnLastWindowClosed())
check("tray: menu items", [a.text() for a in tray.menu.actions() if not a.isSeparator()]
      == ["Mostra PoundSad", "Pausa", "Ferma tutto", "Ascoltami", "Suona nel microfono",
          "Scorciatoie attive", "Esci"],
      str([a.text() for a in tray.menu.actions()]))
check("tray: Pausa disabled with nothing playing", not tray.act_pause.isEnabled())
eng.trigger(lib.sounds[0].id); tray.sync()
check("tray: Pausa enabled while a sound plays", tray.act_pause.isEnabled()
      and tray.act_pause.text() == "Pausa")
tray.act_pause.trigger(); tray.sync()
check("tray: Pausa pauses, then reads Riprendi", eng.is_paused()
      and tray.act_pause.text() == "Riprendi" and tray.act_pause.isEnabled())
tray.act_pause.trigger(); tray.sync()
check("tray: Riprendi resumes", not eng.is_paused() and tray.act_pause.text() == "Pausa")
eng.stop_all(); eng.calls.clear(); tray.sync()
check("tray: nothing playing offers the last sound", tray.act_pause.isEnabled()
      and tray.act_pause.text() == f"Riproduci «{lib.sounds[0].name}»", tray.act_pause.text())
tray.act_pause.trigger()
check("tray: it replays it", eng.calls == [("toggle_pause", None), ("trigger", lib.sounds[0].id)],
      str(eng.calls))
eng.stop_all(); eng.calls.clear(); tray.sync()
check("tray: checkables reflect settings",
      tray.act_monitor.isChecked() and not tray.act_mic.isChecked() and tray.act_hotkeys.isChecked())
check("tray: mic disabled without a mic source", not tray.act_mic.isEnabled())
check("tray: tooltip has status", tray.icon.toolTip().startswith("PoundSad\n")
      and "Microfono: disattivato" in tray.icon.toolTip(), tray.icon.toolTip())
tray.act_monitor.trigger(); pump(0.05)
check("tray: Ascoltami toggles monitor_enabled", lib.settings.monitor_enabled is False
      and not tray.act_monitor.isChecked())
tray.act_hotkeys.trigger(); pump(0.05)
check("tray: Scorciatoie attive toggles hotkeys_enabled", lib.settings.hotkeys_enabled is False)
check("tray: tooltip follows hotkeys", "Scorciatoie: disattivate" in tray.icon.toolTip())
lib.update_settings(mic_source="easyeffects_source"); pump(0.05)
check("tray: mic enabled once a source is set", tray.act_mic.isEnabled())
tray.act_mic.trigger(); pump(0.05)
check("tray: Suona nel microfono toggles mic_enabled + router target",
      lib.settings.mic_enabled and router.target == "easyeffects_source" and tray.act_mic.isChecked())
check("tray: tooltip mic status", "Microfono: nessuna app sta registrando" in tray.icon.toolTip(),
      tray.icon.toolTip())
# changed elsewhere: library directly and the Settings page switches
lib.update_settings(monitor_enabled=True, hotkeys_enabled=True); pump(0.05)
check("tray: sync after settings changed elsewhere",
      tray.act_monitor.isChecked() and tray.act_hotkeys.isChecked())
w.settings_page.mic_switch.click(); pump(0.05)
check("tray: sync after the Settings page switch", not lib.settings.mic_enabled
      and not tray.act_mic.isChecked())
w.settings_page.hk_switch.click(); pump(0.05)
check("tray: sync after hotkeys switch", not tray.act_hotkeys.isChecked())
lib.update_settings(hotkeys_enabled=True)
eng.calls.clear()
tray.act_stop.trigger()
check("tray: Ferma tutto", ("stop_all", None) in eng.calls)

# show/hide
check("tray: window hidden -> 'Mostra PoundSad'", not w.isVisible()
      and tray.act_toggle.text() == "Mostra PoundSad")
tray.act_toggle.trigger(); pump(0.1)
check("tray: Mostra shows the window", w.isVisible() and tray.act_toggle.text() == "Nascondi")
lib.update_settings(window_geometry=None)
tray._on_activated(QSystemTrayIcon.ActivationReason.Trigger); pump(0.1)
check("tray: left click hides (geometry saved)", not w.isVisible() and lib.settings.window_geometry
      and tray.act_toggle.text() == "Mostra PoundSad")
tray._on_activated(QSystemTrayIcon.ActivationReason.Trigger); pump(0.1)
check("tray: left click shows again", w.isVisible())

# close to tray + one-time notice
check("close: notice not shown yet", lib.settings.tray_notice_shown is False)
lib.update_settings(window_geometry=None)
accepted = w.close(); pump(0.1)
check("close (close_to_tray): window hidden, not closed/quit",
      not accepted and not w.isVisible() and not quits, f"accepted={accepted} quits={quits}")
check("close: geometry saved", bool(lib.settings.window_geometry))
check("close: one-time notice shown", notes == [close_notice()] and notes[0].startswith("PoundSad resta attiva") and lib.settings.tray_notice_shown, str(notes))
tray.show_window(); pump(0.05)
w.close(); pump(0.1)
check("close: notice only once", len(notes) == 1 and not w.isVisible() and not quits)
lib.flush()
lib2 = __import__("soundboard.config", fromlist=["Library"]).Library(os.path.join(TMP, "fk", "cfg"))
check("close: notice flag persisted", lib2.settings.tray_notice_shown is True)
lib.update_settings(close_to_tray=False)
tray.show_window(); pump(0.05)
accepted = w.close(); pump(0.1)
check("close (close_to_tray off): window closes and quit is requested", accepted and quits == [1],
      f"accepted={accepted} quits={quits}")
lib.update_settings(close_to_tray=True)

# "Avvio" card
check("card: tray options enabled with a tray", card.minimized_switch.isEnabled()
      and card.tray_switch.isEnabled() and not card.no_tray.isVisibleTo(card))
check("card: switches reflect settings", card.minimized_switch.isChecked() and card.tray_switch.isChecked()
      and not card.autostart_switch.isChecked())
card.tray_switch.click(); pump(0.05)
check("card: close_to_tray switch", lib.settings.close_to_tray is False)
card.tray_switch.click(); card.minimized_switch.click(); pump(0.05)
check("card: start_minimized switch", lib.settings.close_to_tray and lib.settings.start_minimized is False)
card.minimized_switch.click()
card.autostart_switch.click(); pump(0.05)
check("card: Avvia all'accesso creates the autostart file", autostart.is_enabled()
      and card.autostart_switch.isChecked())
card.autostart_switch.click(); pump(0.05)
check("card: switching it off removes the file", not autostart.is_enabled()
      and not card.autostart_switch.isChecked())
msgs = []
card.message.connect(lambda t, lvl: msgs.append((t, lvl)))
os.rmdir(os.path.join(XDG, "autostart"))   # empty now
with open(os.path.join(XDG, "autostart"), "w") as fh:   # a file where the folder should be
    fh.write("x")
card.autostart_switch.click(); pump(0.05)
check("card: write failure -> error toast, switch reverts",
      msgs and msgs[-1][1] == "error" and "avvio automatico" in msgs[-1][0]
      and not card.autostart_switch.isChecked(), str(msgs))
os.remove(os.path.join(XDG, "autostart"))
card.set_tray_available(False)
check("card: no tray -> tray options disabled + explained", not card.minimized_switch.isEnabled()
      and not card.tray_switch.isEnabled() and card.no_tray.isVisibleTo(card))

# "Esci"
tray.act_quit.trigger()
check("tray: Esci calls the quit function", quits == [1, 1] and tray.quitting)
tray.show_window(); pump(0.05)
check("tray: while quitting, close is accepted", w.close() and not w.isVisible())
tray.shutdown()
w.deleteLater(); pump(0.1)


# ---------------------------------------------------------------------- real app (build/launch)
# Components.shutdown is the clean exit (router sink removed, hotkeys inactive, config flushed);
# count how often its body really runs. (Engine, hotkeys and library also hook aboutToQuit
# themselves; their shutdowns are idempotent.)
_orig_shutdown = sbapp.Components.shutdown
shutdown_runs = []


def _counting_shutdown(self):
    if not self._done:
        shutdown_runs.append(id(self))
    return _orig_shutdown(self)


sbapp.Components.shutdown = _counting_shutdown


def dispose(parts) -> None:
    parts.shutdown()
    parts.window.hide()
    parts.window.deleteLater()
    pump(0.2)
    app.setQuitOnLastWindowClosed(True)   # one tray per process in real life


def new_cfg(name: str) -> str:
    return os.path.join(TMP, name)


def launch(name, **kw):
    kw.setdefault("start_router", False)
    return sbapp.launch(app, config_path=new_cfg(name), **kw)


def run_child(args, timeout=20.0):
    """`python3 -m soundboard <args>` with the same (test) instance id; pumps our event loop."""
    p = subprocess.Popen([sys.executable, "-m", "soundboard", *args], cwd=PROJECT,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    end = time.monotonic() + timeout
    while p.poll() is None and time.monotonic() < end:
        pump(0.05)
    if p.poll() is None:
        p.kill()
        p.wait()
        return None
    pump(0.2)
    return p.returncode


# 1) --minimized, start_minimized True, tray -> only the tray icon
parts = launch("a1", minimized=True, tray_available=True)
pump(0.3)
from soundboard.audio_engine import AudioEngine  # noqa: E402
from soundboard.hotkeys import HotkeyController  # noqa: E402
check("--minimized + tray: no window shown", not parts.window.isVisible())
check("--minimized: engine + hotkey controller exist",
      isinstance(parts.engine, AudioEngine) and isinstance(parts.hotkeys, HotkeyController))
check("--minimized: hotkeys use the test component", parts.hotkeys.component() == COMP)
check("--minimized: tray icon exists", parts.tray.is_available() and not app.quitOnLastWindowClosed())
check("--minimized: settings card told the tray exists", parts.window.settings_page.startup.tray_switch.isEnabled())
parts.window.settings_page.startup.message.emit("prova errore", "error"); pump(0.05)
check("build: card errors reach the window toast", parts.window.toast._text.text() == "prova errore"
      and parts.window.toast.isVisibleTo(parts.window))
rc = run_child(["--minimized"])
check("second launch --minimized: exits, window stays hidden", rc == 0 and not parts.window.isVisible(),
      f"rc={rc}")
rc = run_child([])
check("second launch (menu): 'show' shows the hidden window", rc == 0
      and wait_for(lambda: parts.window.isVisible(), 3), f"rc={rc}")
pump(0.1)
check("tray menu follows: 'Nascondi'", parts.tray.act_toggle.text() == "Nascondi")
parts.tray.hide_window(); pump(0.1)
seen = []
parts.importer.import_url = lambda uri: seen.append(uri) or True
rc = run_child(["--minimized", "soundpad://sound/url/https://example.invalid/a.mp3"])
check("second launch with soundpad:// uri: forwarded + window shown",
      rc == 0 and wait_for(lambda: bool(seen), 3) and parts.window.isVisible()
      and seen == ["soundpad://sound/url/https://example.invalid/a.mp3"], f"rc={rc} seen={seen}")
dispose(parts)

# 2) --minimized but start_minimized False -> window
lib_cfg = new_cfg("a2")
from soundboard.config import Library  # noqa: E402
pre = Library(lib_cfg)
pre.update_settings(start_minimized=False)
pre.flush()
del pre
parts = sbapp.launch(app, config_path=lib_cfg, minimized=True, start_router=False, tray_available=True)
pump(0.2)
check("--minimized + start_minimized False: window shown", parts.window.isVisible())
dispose(parts)

# 3) normal start with a tray -> window
parts = launch("a3", minimized=False, tray_available=True)
pump(0.2)
check("normal start: window shown", parts.window.isVisible())
dispose(parts)

# 4) --minimized, the panel's tray appears a moment later (login race)
traymod.TRAY_WAIT_MS = 1500
flag = {"on": False}
parts = launch("a4", minimized=True, tray_available=lambda: flag["on"])
pump(0.3)
check("tray late: waiting, no window yet", parts.tray.waiting_for_tray() and not parts.window.isVisible()
      and not parts.tray.is_available())
flag["on"] = True
check("tray late: icon created when the tray appears",
      wait_for(parts.tray.is_available, 2) and not parts.window.isVisible())
pump(1.6)
check("tray late: window still hidden after the wait", not parts.window.isVisible())
dispose(parts)

# 5) --minimized, no tray at all -> the window appears after the wait
parts = launch("a5", minimized=True, tray_available=False)
pump(0.2)
check("no tray: quitOnLastWindowClosed stays on", app.quitOnLastWindowClosed())
check("no tray: window appears after the wait", wait_for(parts.window.isVisible, 3))
dispose(parts)


def run_exec(actions, failsafe_ms=5000, failsafe_code=99):
    """Run the real event loop: `actions` = [(ms, fn)]; returns exec()'s exit code."""
    for ms, fn in actions:
        QTimer.singleShot(ms, fn)
    QTimer.singleShot(failsafe_ms, lambda: app.exit(failsafe_code))
    t0 = time.monotonic()
    rc = app.exec()
    return rc, time.monotonic() - t0


def counting(parts):
    """Count the real shutdown steps (each must run exactly once)."""
    counts = {"engine": 0, "router": 0, "hotkeys": 0, "flush": 0}
    for key, obj, meth in (("engine", parts.engine, "shutdown"), ("router", parts.router, "shutdown"),
                           ("hotkeys", parts.hotkeys, "shutdown"), ("flush", parts.library, "flush")):
        orig = getattr(obj, meth)

        def wrapper(*a, _orig=orig, _key=key, **k):
            counts[_key] += 1
            return _orig(*a, **k)
        setattr(obj, meth, wrapper)
    return counts


# 6) close with close_to_tray (real loop): hidden, the app keeps running
parts = launch("b1", tray_available=True)
pump(0.2)
rc, _ = run_exec([(100, parts.window.close)], failsafe_ms=800, failsafe_code=77)
check("loop: close_to_tray -> app keeps running (hidden)", rc == 77 and not parts.window.isVisible(),
      f"rc={rc}")
dispose(parts)

# 7) close with close_to_tray False and a tray -> quits, full shutdown once
parts = launch("b2", tray_available=True)
parts.library.update_settings(close_to_tray=False)
pump(0.2)
cnt = counting(parts)
rc, dt = run_exec([(100, parts.window.close)])
check("loop: close_to_tray off -> quits", rc == 0 and dt < 4, f"rc={rc} dt={dt:.1f}")
check("loop: Components.shutdown ran once", shutdown_runs.count(id(parts)) == 1 and cnt["router"] == 1
      and cnt["engine"] >= 1 and cnt["hotkeys"] >= 1, str(cnt))
dispose(parts)

# 8) no tray: closing quits as before
parts = launch("b3", tray_available=False)
pump(0.2)
rc, dt = run_exec([(100, parts.window.close)])
check("loop: no tray -> closing quits", rc == 0 and dt < 4, f"rc={rc} dt={dt:.1f}")
dispose(parts)

# 9) "Esci" from the tray menu, window visible, close_to_tray True
parts = launch("b4", tray_available=True)
pump(0.2)
cnt = counting(parts)
parts.library.update_settings(monitor_volume=0.33)   # pending save: must be flushed at exit
rc, dt = run_exec([(100, parts.tray.act_quit.trigger)])
check("loop: Esci quits (even with close_to_tray)", rc == 0 and dt < 4, f"rc={rc} dt={dt:.1f}")
parts.shutdown()   # main()'s finally: must be a no-op now
check("loop: Esci -> Components.shutdown exactly once (router, engine, hotkeys)",
      shutdown_runs.count(id(parts)) == 1 and cnt["router"] == 1 and cnt["engine"] >= 1
      and cnt["hotkeys"] >= 1, str(cnt))
check("loop: Esci -> hotkeys marked shut down", parts.hotkeys._shut_down)
check("loop: Esci -> config flushed", Library(new_cfg("b4")).settings.monitor_volume == 0.33)
check("loop: Esci -> tray icon hidden", not parts.tray.icon.isVisible())
dispose(parts)

# 10) Ctrl+Q quits from the window
parts = launch("b5", tray_available=True)
pump(0.2)
parts.window.activateWindow()
QTest.qWaitForWindowActive(parts.window, 1000)


def press_ctrl_q():
    QTest.keyClick(parts.window, Qt.Key_Q, Qt.ControlModifier)


cnt = counting(parts)
rc, dt = run_exec([(150, press_ctrl_q)])
check("loop: Ctrl+Q quits", rc == 0 and dt < 4 and shutdown_runs.count(id(parts)) == 1,
      f"rc={rc} dt={dt:.1f} {cnt}")
dispose(parts)

# 11) SIGTERM / SIGHUP with a window that refuses to close (editor with unsaved edits):
# app.quit() would be cancelled; the signal path must quit anyway and run the full shutdown.
import signal  # noqa: E402
from PySide6.QtWidgets import QDialog  # noqa: E402


class RefusingDialog(QDialog):
    def reject(self):   # like AudioEditorDialog.reject() when the user keeps editing
        refused.append(1)


def run_exec_once(actions, failsafe_ms=5000, failsafe_code=99):
    """run_exec whose failsafe is cancelled afterwards (no stray app.exit in later loops)."""
    fs = QTimer()
    fs.setSingleShot(True)
    fs.timeout.connect(lambda: app.exit(failsafe_code))
    fs.start(failsafe_ms)
    for ms, fn in actions:
        QTimer.singleShot(ms, fn)
    t0 = time.monotonic()
    rc = app.exec()
    fs.stop()
    return rc, time.monotonic() - t0


pump(5.2)   # let the failsafe timers of the run_exec() calls above expire first
refused = []
saved_handlers = {n: signal.getsignal(getattr(signal, n)) for n in sbapp._QUIT_SIGNALS}
tick = QTimer()
tick.timeout.connect(lambda: None)   # lets Python run signal handlers, as in main()
tick.start(50)

parts = launch("c0", tray_available=True)
pump(0.2)
dlg = RefusingDialog(parts.window)
states = []


def modal():   # nested event loop, as MainWindow opens the editor (dlg.exec())
    states.append(dlg.exec())


rc, _ = run_exec_once([(50, modal), (300, parts.request_quit)], failsafe_ms=1500, failsafe_code=77)
check("refusing modal editor: app.quit() is cancelled (the bug's premise)", rc == 77 and refused,
      f"rc={rc} refused={refused}")
dlg.deleteLater()
dispose(parts)

parts = launch("c1", tray_available=True)
pump(0.2)
sbapp.install_signal_handlers(parts)
dlg = RefusingDialog(parts.window)
refused.clear()
states.clear()
rc, dt = run_exec_once([(50, modal), (300, lambda: os.kill(os.getpid(), signal.SIGTERM))])
check("SIGTERM with a refusing modal editor: both loops exit, full shutdown once",
      rc == 0 and dt < 4 and states and shutdown_runs.count(id(parts)) == 1 and parts.tray.quitting
      and not refused, f"rc={rc} dt={dt:.1f} refused={refused} states={states}")
parts.shutdown()   # main()'s finally: no-op
check("SIGTERM: shutdown still once after main()'s finally", shutdown_runs.count(id(parts)) == 1)
dlg.deleteLater()
dispose(parts)

parts = launch("c2", tray_available=True)
pump(0.2)
sbapp.install_signal_handlers(parts)
dlg = RefusingDialog(parts.window)
dlg.show()
refused.clear()


def hup_twice():
    os.kill(os.getpid(), signal.SIGHUP)
    os.kill(os.getpid(), signal.SIGHUP)   # an extra signal must not stack anything


rc, dt = run_exec_once([(100, hup_twice)])
check("SIGHUP (twice) with a refusing window: quits, shutdown once, nothing asked",
      rc == 0 and dt < 4 and not refused and shutdown_runs.count(id(parts)) == 1, f"rc={rc} refused={refused}")
dlg.deleteLater()
dispose(parts)
for n, h in saved_handlers.items():
    signal.signal(getattr(signal, n), h)
tick.stop()

# 12) single-instance lock: a launch that loses the lock waits for the starting instance
lock_path = sbapp._instance_lock_path()
check("instance lock path has the test instance suffix", os.path.basename(lock_path)
      == f"{os.path.basename(sbapp.socket_name())}.lock" and "test_tray_" in lock_path, lock_path)
_rt = os.environ.get("XDG_RUNTIME_DIR", "")
if _rt and os.path.isabs(_rt) and os.path.isdir(_rt):
    check("single-instance socket is a full path in $XDG_RUNTIME_DIR",
          sbapp.socket_name() == os.path.join(_rt, f"soundboard-single-instance-test_tray_{os.getpid()}")
          and os.path.dirname(lock_path) == _rt, sbapp.socket_name())
os.environ["XDG_RUNTIME_DIR"] = "relative/dir"
check("single-instance socket: bare name without a usable $XDG_RUNTIME_DIR",
      sbapp.socket_name() == f"soundboard-single-instance-test_tray_{os.getpid()}", sbapp.socket_name())
if _rt:
    os.environ["XDG_RUNTIME_DIR"] = _rt
else:
    del os.environ["XDG_RUNTIME_DIR"]
check("instance lock: taken", sbapp._try_instance_lock() and sbapp._instance_lock_fd is not None)
check("instance lock fd is not inherited (released at exec / restart)",
      not os.get_inheritable(sbapp._instance_lock_fd))
holder = {}
QTimer.singleShot(2500, lambda: holder.setdefault("parts", launch("c3", minimized=True, tray_available=True)))
t0 = time.monotonic()
rc = run_child([])   # this process holds the lock and only listens after 2.5 s ("still building")
dt = time.monotonic() - t0
parts = holder.get("parts")
check("lock held, not listening yet: second launch waits, forwards 'show', exits 0",
      rc == 0 and dt > 2.5 and parts is not None and wait_for(lambda: parts.window.isVisible(), 3),
      f"rc={rc} dt={dt:.1f}")
if parts is not None:
    dispose(parts)
os.close(sbapp._instance_lock_fd)
sbapp._instance_lock_fd = None
# restart = exec of the same process: the lock is released by exec and taken again
code = ("import os, sys; from soundboard import app as a; ok = a._try_instance_lock(); "
        "os.execv(sys.executable, [sys.executable, '-c', 'import sys; from soundboard import app as a; "
        "sys.exit(0 if a._try_instance_lock() else 3)']) if ok else sys.exit(2)")
r = subprocess.run([sys.executable, "-c", code], cwd=PROJECT, capture_output=True, text=True, timeout=30)
check("instance lock: re-taken after exec (request_restart)", r.returncode == 0, f"rc={r.returncode} {r.stderr[-300:]}")
try:
    os.unlink(lock_path)
except OSError:
    pass

# ---------------------------------------------------------------------- cleanliness
out = sh(f"gdbus call --session --dest org.kde.kglobalaccel --object-path /component/{COMP} "
         "--method org.kde.kglobalaccel.Component.shortcutNames 2>&1")
check("KGlobalAccel test component has no actions", "@as []" in out or "([],)" in out
      or "No such object" in out or "UnknownObject" in out or "does not exist" in out
      or "ServiceUnknown" in out,   # no KDE at all (CI): nothing can be left registered
      out.strip()[:200])
check("real ~/.config/autostart untouched", os.path.exists(REAL_AUTOSTART) == real_autostart_before)

shutil.rmtree(TMP, ignore_errors=True)
sys.exit(summary())
