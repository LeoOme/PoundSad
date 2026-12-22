#!/usr/bin/env python3
"""Smoke test of an INSTALLED PoundSad package (run by test.sh inside a clean container of the
target distribution, as a normal user, after the package manager installed it with its deps).

    python3 smoke_test.py            exit 0: every check passed

It checks the installed files, the external tools the app calls, that every bundled library
resolves on this distribution (ldd), the bundled Qt (TLS, image formats, FFmpeg audio decoding),
the app itself (window built offscreen, import socket), and the real launcher end to end.
No audio device, PipeWire daemon or KDE session is needed (none exists in a container).
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

APPDIR = "/usr/lib/poundsad"
results: list[tuple[str, bool]] = []


def check(name: str, ok, info: str = "") -> bool:
    results.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{info}]" if info and not ok else ""), flush=True)
    return bool(ok)


TMP = tempfile.mkdtemp(prefix="poundsad-smoke-")
RUNTIME = os.path.join(TMP, "run")
os.makedirs(RUNTIME, mode=0o700)
ENV = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_RUNTIME_DIR=RUNTIME,
           XDG_CONFIG_HOME=os.path.join(TMP, "config"), XDG_DATA_HOME=os.path.join(TMP, "data"),
           XDG_MUSIC_DIR=os.path.join(TMP, "music"), HOME=os.path.join(TMP, "home"),
           SOUNDBOARD_NO_ROUTER="1", SOUNDBOARD_LANG="en")
os.makedirs(ENV["HOME"])
os.environ.update(ENV)

# ------------------------------------------------------------------ files
def _docs_excluded() -> bool:
    """Minimal container images skip docs: Ubuntu via dpkg path-exclude, Arch via NoExtract,
    Fedora via tsflags=nodocs."""
    try:
        if any(ln.replace(" ", "").startswith("tsflags=") and "nodocs" in ln
               for ln in open("/etc/dnf/dnf.conf")):
            return True
    except OSError:
        pass
    try:
        if any(ln.strip().startswith("NoExtract") and "usr/share/doc" in ln
               for ln in open("/etc/pacman.conf")):
            return True
    except OSError:
        pass
    d = "/etc/dpkg/dpkg.cfg.d"
    try:
        return any("path-exclude" in open(os.path.join(d, f)).read() and "/usr/share/doc" in
                   open(os.path.join(d, f)).read() for f in os.listdir(d))
    except OSError:
        return False



for path in ("/usr/bin/poundsad", "/usr/bin/poundsad-import"):
    check(f"{path} is executable", os.access(path, os.X_OK))
for path in (f"{APPDIR}/soundboard/__main__.py", f"{APPDIR}/vendor/PySide6/QtCore.abi3.so",
             "/usr/share/applications/soundboard.desktop",
             "/usr/share/icons/hicolor/scalable/apps/soundboard.svg",
             "/usr/share/doc/poundsad/IMPORT_PROTOCOL.md", "/usr/share/licenses/poundsad/LICENSE"):
    if path.startswith("/usr/share/doc/") and _docs_excluded():
        continue   # minimal container images (Ubuntu's) tell dpkg to skip /usr/share/doc
    check(f"installed: {path}", os.path.isfile(path))
desktop = open("/usr/share/applications/soundboard.desktop").read()
check("desktop entry: Exec=poundsad %u, soundpad:// + wavelink:// handlers",
      "Exec=poundsad %u" in desktop and "MimeType=x-scheme-handler/soundpad;x-scheme-handler/wavelink;" in desktop)
if shutil.which("desktop-file-validate"):
    v = subprocess.run(["desktop-file-validate", "/usr/share/applications/soundboard.desktop"],
                       capture_output=True, text=True)
    check("desktop entry validates", v.returncode == 0, v.stdout + v.stderr)

# ------------------------------------------------------------------ tools (package dependencies)
for tool in ("ffmpeg", "pw-dump", "pw-link", "pactl", "gdbus", "tail", "timeout", "xdg-mime"):
    check(f"tool available: {tool}", shutil.which(tool), "missing dependency")

# ------------------------------------------------------------------ every bundled library resolves
unresolved = []
for root, _dirs, files in os.walk(f"{APPDIR}/vendor"):
    for f in files:
        p = os.path.join(root, f)
        if ".so" not in f or os.path.islink(p):
            continue
        out = subprocess.run(["ldd", p], capture_output=True, text=True).stdout
        unresolved += [f"{f}: {ln.strip()}" for ln in out.splitlines() if "not found" in ln]
check("ldd: every bundled library and plugin resolves", not unresolved, "; ".join(unresolved[:8]))

# ------------------------------------------------------------------ bundled Qt
sys.path[:0] = [APPDIR, f"{APPDIR}/vendor"]
import PySide6  # noqa: E402
check("PySide6 is the bundled one, 6.12.0",
      PySide6.__file__.startswith(f"{APPDIR}/vendor/") and PySide6.__version__ == "6.12.0",
      f"{PySide6.__file__} {PySide6.__version__}")
import soundboard  # noqa: E402
check("soundboard is the installed one", soundboard.__file__.startswith(f"{APPDIR}/"), soundboard.__file__)

from soundboard import app as sbapp  # noqa: E402  (sets the audio env vars first)
from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtGui import QImageReader  # noqa: E402
from PySide6.QtMultimedia import QAudioDecoder, QMediaDevices  # noqa: E402,F401
from PySide6.QtNetwork import QSslSocket  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

qapp = QApplication(["poundsad-smoke"])
check("TLS available (https downloads)", QSslSocket.supportsSsl(), QSslSocket.sslLibraryVersionString())
fmts = {bytes(f).decode() for f in QImageReader.supportedImageFormats()}
check("image formats for icons: png jpg webp gif bmp svg",
      {"png", "jpg", "webp", "gif", "bmp", "svg"} <= fmts, str(sorted(fmts)))

tone = os.path.join(TMP, "tone.mp3")
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.5",
                "-ac", "2", tone], check=True)
dec = QAudioDecoder()
frames = [0]
done = [False]
dec.bufferReady.connect(lambda: frames.__setitem__(0, frames[0] + dec.read().frameCount()))
dec.finished.connect(lambda: done.__setitem__(0, True))
dec.error.connect(lambda *_: done.__setitem__(0, True))
dec.setSource(QUrl.fromLocalFile(tone))
dec.start()
end = time.monotonic() + 15
while not done[0] and time.monotonic() < end:
    qapp.processEvents()
    time.sleep(0.01)
check("bundled FFmpeg backend decodes an mp3", frames[0] > 20000, f"frames={frames[0]} {dec.errorString()}")

# ------------------------------------------------------------------ editor effects with this distro's ffmpeg
from soundboard import audio_engine as ae  # noqa: E402
from soundboard.config import EDIT_DEFAULTS  # noqa: E402

need = {"rubberband", "areverse", "aecho", "afftfilt", "acrusher", "bass", "highpass", "lowpass",
        "asplit", "amix", "alimiter", "afade", "atrim", "astats", "atempo", "asetrate"}
missing = sorted(need - ae._ffmpeg_filters())
check("ffmpeg has every filter the editor uses (rubberband included)", not missing, str(missing))
fx_job = ae._EditedDecodeJob("fx", tone, ae.normalize_edits({
    **EDIT_DEFAULTS, "pitch_semitones": 12.0, "speed": 0.5, "reverse": True, "effect": "echo",
    "effect_amount": 50, "fade_out_ms": 100, "normalize": True}))
fx_job.start()
end = time.monotonic() + 30
while fx_job.data is None and fx_job.error_message is None and time.monotonic() < end:
    qapp.processEvents()
    time.sleep(0.01)
fx_secs = fx_job.data.size() / 4 / 48000 if fx_job.data is not None else 0.0
check("pitch +12, 0.5x, reverse, echo, fade, normalize: decodes (0.5 s -> 1.42 s)",
      fx_job.error_message is None and abs(fx_secs - 1.42) < 0.08, f"{fx_job.error_message} {fx_secs:.3f}s")
for name in ("telephone", "bass", "robot", "distortion"):
    j = ae._EditedDecodeJob(name, tone, ae.normalize_edits({**EDIT_DEFAULTS, "effect": name, "effect_amount": 80}))
    j.start()
    end = time.monotonic() + 30
    while j.data is None and j.error_message is None and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    check(f"effect {name} decodes", j.error_message is None and j.data is not None and j.data.size() > 0,
          str(j.error_message))

# ------------------------------------------------------------------ the app, in process
parts = sbapp.build(os.path.join(TMP, "cfg-inproc"), start_router=False)
check("app builds its main window offscreen", parts.window is not None)
from soundboard.import_server import ImportServer  # noqa: E402
srv = ImportServer(parts.library, download_dir=os.path.join(TMP, "dl"))
check("import socket listens", srv.start())
parts.shutdown()
srv.shutdown()

# ------------------------------------------------------------------ packaged mode
env_pkg = dict(ENV, POUNDSAD_LAUNCHER="/usr/bin/poundsad")
code = ("from soundboard import autostart, app; print(json.dumps([autostart.desktop_entry(), "
        "app.restart_argv()]))")
r = subprocess.run(["/usr/bin/python3", "-s", "-c", "import json\n" + code], env=dict(
    env_pkg, PYTHONPATH=f"{APPDIR}:{APPDIR}/vendor"), capture_output=True, text=True)
entry, argv = json.loads(r.stdout) if r.returncode == 0 else ("", [])
check("autostart entry runs the launcher (no Path=)",
      "Exec=/usr/bin/poundsad --minimized" in entry and "Path=" not in entry, r.stderr[-300:] or entry)
check("restart re-runs the launcher", argv == ["/usr/bin/poundsad"], str(argv))

# ------------------------------------------------------------------ the launcher, end to end
log = open(os.path.join(TMP, "app.log"), "w")
proc = subprocess.Popen(["/usr/bin/poundsad"], env=ENV, stdout=log, stderr=subprocess.STDOUT,
                        cwd=ENV["HOME"])
sock = os.path.join(RUNTIME, "poundsad", "import.sock")


def answers() -> bool:
    s = socket.socket(socket.AF_UNIX)
    try:
        s.settimeout(1)
        s.connect(sock)
        s.sendall(b'{"v":1,"op":"hello"}\n')
        return b'"ok":true' in s.recv(65536)
    except OSError:
        return False
    finally:
        s.close()


end = time.monotonic() + 40
while time.monotonic() < end and proc.poll() is None and not answers():
    time.sleep(0.2)
check("poundsad starts and its import socket answers", answers(),
      f"rc={proc.poll()} " + open(os.path.join(TMP, "app.log")).read()[-800:])
r = subprocess.run(["/usr/bin/poundsad-import", "--name", "Smoke", tone], env=ENV,
                   capture_output=True, text=True, timeout=60)
check("poundsad-import adds a file to the running app", r.returncode == 0 and "added: Smoke" in r.stdout,
      r.stdout + r.stderr)
proc.send_signal(signal.SIGTERM)
try:
    rc = proc.wait(20)
except subprocess.TimeoutExpired:
    proc.kill()
    rc = "timeout"
log.close()
cfg = os.path.join(ENV["XDG_CONFIG_HOME"], "soundboard", "config.json")
saved = json.load(open(cfg)) if os.path.isfile(cfg) else {}
check("SIGTERM: clean exit, socket removed", rc == 0 and not os.path.exists(sock),
      f"rc={rc} " + open(os.path.join(TMP, "app.log")).read()[-800:])
check("the imported sound was saved in the library",
      any(s.get("name") == "Smoke" for s in saved.get("sounds", [])), str(saved)[:300])

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed" + (f"  FAILED: {', '.join(failed)}" if failed else ""))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)
