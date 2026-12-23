"""Packaged mode (packaging/): autostart and restart through /usr/bin/poundsad, launcher scripts,
and the trimmed PySide6 of the packages still holding every Qt module the app imports.
No Qt event loop, no audio, no KDE: safe to run while PoundSad is open."""
import os
import re
import shutil
import subprocess
import sys
import tempfile

from _util import PROJECT, check, summary

TMP = tempfile.mkdtemp(prefix="sb_pkg_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "cfg")
os.environ.pop("POUNDSAD_LAUNCHER", None)

from soundboard import app as sbapp  # noqa: E402
from soundboard import autostart  # noqa: E402

# ------------------------------------------------------------------ from source (no launcher)
check("from source: no packaged launcher", autostart.packaged_launcher() is None)
entry = autostart.desktop_entry()
check("from source: Exec runs python -m soundboard, with Path=",
      re.search(r"^Exec=.* -m soundboard --minimized$", entry, re.M) and "\nPath=" in entry, entry)
check("from source: restart runs python -m soundboard", sbapp.restart_argv()[1:] == ["-m", "soundboard"])

# ------------------------------------------------------------------ packaged
launcher = os.path.join(TMP, "usr bin", "poundsad")   # a space: quoting is exercised too
os.makedirs(os.path.dirname(launcher))
with open(launcher, "w") as fh:
    fh.write("#!/bin/sh\nexit 0\n")
os.chmod(launcher, 0o755)
os.environ["POUNDSAD_LAUNCHER"] = launcher
check("packaged: launcher detected", autostart.packaged_launcher() == launcher)
entry = autostart.desktop_entry()
exec_line = [ln for ln in entry.splitlines() if ln.startswith("Exec=")]
check("packaged: Exec=<launcher, quoted> --minimized and no Path=",
      exec_line == [f'Exec="{launcher}" --minimized'] and "\nPath=" not in entry, str(exec_line))
check("packaged: restart runs the launcher", sbapp.restart_argv() == [launcher])
autostart.set_enabled(True)
check("packaged: enabling writes the launcher entry",
      f'Exec="{launcher}" --minimized' in autostart.autostart_path().read_text())
if shutil.which("desktop-file-validate"):
    v = subprocess.run(["desktop-file-validate", str(autostart.autostart_path())], capture_output=True, text=True)
    check("packaged: autostart entry validates", v.returncode == 0 and not (v.stdout + v.stderr).strip(),
          v.stdout + v.stderr)
# an entry written from source is rewritten by refresh() in packaged mode
os.environ.pop("POUNDSAD_LAUNCHER")
autostart.set_enabled(True)
os.environ["POUNDSAD_LAUNCHER"] = launcher
check("packaged: refresh turns a source entry into the launcher entry",
      autostart.refresh() and f'Exec="{launcher}" --minimized' in autostart.autostart_path().read_text())
for bad in ("relative/poundsad", os.path.join(TMP, "missing"), os.path.join(TMP, "cfg")):
    os.environ["POUNDSAD_LAUNCHER"] = bad
    check(f"ignored launcher value: {os.path.basename(bad)}", autostart.packaged_launcher() is None)
noexec = os.path.join(TMP, "noexec")
open(noexec, "w").close()
os.environ["POUNDSAD_LAUNCHER"] = noexec
check("ignored launcher value: not executable", autostart.packaged_launcher() is None)
entry_file = autostart.autostart_path()
before = entry_file.read_text()
os.environ["POUNDSAD_LAUNCHER"] = os.path.join(TMP, "missing")
try:
    autostart.set_enabled(True)
    raised = ""
except OSError as exc:
    raised = str(exc)
check("AppImage moved while running: enabling fails with a message, entry untouched",
      "spostato" in raised and entry_file.read_text() == before, raised)

# ------------------------------------------------------------------ repair() at startup
moved = os.path.join(TMP, "new place", "PoundSad.AppImage")
os.makedirs(os.path.dirname(moved))
shutil.copy(launcher, moved)
os.environ["POUNDSAD_LAUNCHER"] = moved
check("repair: an entry whose program exists is left alone", not autostart.repair()
      and entry_file.read_text() == before)
os.remove(launcher)
check("repair: its program is gone, the entry points at the running one", autostart.repair()
      and f'Exec="{moved}" --minimized' in entry_file.read_text(), entry_file.read_text())
source_entry = "[Desktop Entry]\nType=Application\nExec=python3 -m soundboard --minimized\nPath=/x\n"
entry_file.write_text(source_entry)
check("repair: an entry run from source is left alone", not autostart.repair()
      and entry_file.read_text() == source_entry)
autostart.set_enabled(False)
check("repair: start at login stays off", not autostart.repair() and not entry_file.exists())
os.environ.pop("POUNDSAD_LAUNCHER")

# ------------------------------------------------------------------ AppImage runtime's pipe
r_fd, w_fd = os.pipe()
os.set_inheritable(w_fd, True)
sbapp._own_appimage_pipe()
check("not an AppImage: inherited pipes untouched", os.get_inheritable(w_fd))
os.environ["APPIMAGE"] = os.environ["POUNDSAD_LAUNCHER"] = moved
sbapp._own_appimage_pipe()
check("AppImage: the runtime's pipe is not passed on", not os.get_inheritable(w_fd)
      and w_fd in sbapp._appimage_pipes)
os.environ.pop("APPIMAGE"); os.environ.pop("POUNDSAD_LAUNCHER")
sbapp._appimage_pipes.clear()
os.close(r_fd); os.close(w_fd)

# ------------------------------------------------------------------ packaging files
pkg = os.path.join(PROJECT, "packaging")
text = open(os.path.join(pkg, "common", "poundsad")).read()
check("launcher: system python3 with -s -P, bundled PySide6 on PYTHONPATH, POUNDSAD_LAUNCHER",
      "exec /usr/bin/python3 -s -P -m soundboard" in text and "$APPDIR/vendor" in text
      and "POUNDSAD_LAUNCHER=/usr/bin/poundsad" in text)
text = open(os.path.join(pkg, "common", "poundsad-import")).read()
check("poundsad-import runs the stdlib client", "-m soundboard.import_client" in text)
desk = os.path.join(pkg, "common", "soundboard.desktop")
check("menu entry: Exec=poundsad %u, soundpad:// + wavelink:// handlers",
      "Exec=poundsad %u" in open(desk).read() and "x-scheme-handler/soundpad;x-scheme-handler/wavelink;" in open(desk).read())
if shutil.which("desktop-file-validate"):
    v = subprocess.run(["desktop-file-validate", desk], capture_output=True, text=True)
    check("menu entry validates", v.returncode == 0 and not (v.stdout + v.stderr).strip(), v.stdout + v.stderr)
for script in ("build.sh", "test.sh", "container-build.sh", "images.sh", "appimage/AppRun",
               "appimage/build-in-container.sh"):
    r = subprocess.run(["bash", "-n", os.path.join(pkg, script)], capture_output=True, text=True)
    check(f"{script}: bash syntax", r.returncode == 0, r.stderr)

# every PySide6 module the app imports survives the trim in stage.py
sys.path.insert(0, pkg)
import stage  # noqa: E402

used = set()
for root, _d, files in os.walk(os.path.join(PROJECT, "soundboard")):
    for f in files:
        if f.endswith(".py"):
            used |= set(re.findall(r"PySide6\.(Qt[A-Za-z]+)", open(os.path.join(root, f)).read()))
check("stage.py keeps every Qt module the app imports", used and used <= stage.KEEP_MODULES,
      f"used={sorted(used)} kept={sorted(stage.KEEP_MODULES)}")
check("stage.py version matches soundboard.__version__",
      stage.version() == __import__("soundboard").__version__)

shutil.rmtree(TMP, ignore_errors=True)
sys.exit(summary())
