"""Operating-system facts and paths shared by every module (no Qt here).

PoundSad started as a Linux (PipeWire + KDE) app; this module is the one place that knows which
system it runs on and where things live there:

* ``IS_LINUX`` / ``IS_WINDOWS`` / ``IS_MACOS``;
* ``is_frozen()``: running from a PyInstaller bundle (the Windows/macOS installers), where
  ``sys.executable`` is the app itself and bundled files are under ``bundle_dir()``;
* ``config_root()``: the per-user folder that holds ``soundboard/`` (XDG on Linux,
  ``%APPDATA%`` on Windows, ``~/Library/Application Support`` on macOS). ``XDG_CONFIG_HOME``
  overrides it everywhere (tests);
* ``runtime_dir()``: a private per-user folder for sockets and lock files, or None;
* ``ffmpeg_exe()``: the ffmpeg program (bundled copy first, then PATH); ``no_window_kwargs()``
  for ``subprocess`` calls of it;
* ``app_command()``: argv that starts the app again (restart, autostart).

Identifiers used by the installers (keep in sync with packaging/desktop/):
``MAC_BUNDLE_ID``, ``WINDOWS_RUN_VALUE`` (HKCU ``...\\CurrentVersion\\Run`` value name) and
``URL_SCHEME``.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"
IS_LINUX = not (IS_WINDOWS or IS_MACOS)

MAC_BUNDLE_ID = "io.github.leoome.poundsad"
WINDOWS_RUN_VALUE = "PoundSad"
URL_SCHEME = "soundpad"

# Environment override for the ffmpeg program (absolute path), mainly for tests and packagers.
FFMPEG_ENV = "SOUNDBOARD_FFMPEG"


def is_frozen() -> bool:
    """True inside a PyInstaller bundle (Windows/macOS installers)."""
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path | None:
    """Folder with the bundled data and helper programs (PyInstaller ``sys._MEIPASS``)."""
    if not is_frozen():
        return None
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(sys.executable))
    return Path(base)


def _abs_env_dir(name: str) -> Path | None:
    value = os.environ.get(name) or ""
    return Path(value) if value and os.path.isabs(value) else None


def config_root() -> Path:
    """Per-user configuration root (the app's own folder is ``config_root() / "soundboard"``).
    ``XDG_CONFIG_HOME`` (absolute) wins on every system, so tests can isolate the config."""
    xdg = _abs_env_dir("XDG_CONFIG_HOME")
    if xdg is not None:
        return xdg
    if IS_WINDOWS:
        appdata = _abs_env_dir("APPDATA")
        return appdata if appdata is not None else Path.home() / "AppData" / "Roaming"
    if IS_MACOS:
        return Path.home() / "Library" / "Application Support"
    return Path.home() / ".config"


def runtime_dir() -> str | None:
    """Private per-user folder for sockets and locks, or None.

    Linux: ``$XDG_RUNTIME_DIR``. macOS: ``$TMPDIR`` (``/var/folders/.../T/``, per user, mode
    0700). Windows: None (local sockets are named pipes there, see ``local_socket_name``)."""
    if IS_WINDOWS:
        return None
    var = "TMPDIR" if IS_MACOS else "XDG_RUNTIME_DIR"
    base = os.environ.get(var) or ""
    if IS_MACOS and os.environ.get("XDG_RUNTIME_DIR"):
        base = os.environ["XDG_RUNTIME_DIR"]   # tests point both systems at a temp dir
    if base and os.path.isabs(base) and os.path.isdir(base):
        return base.rstrip("/") or "/"
    return None


def user_tag() -> str:
    """Short, filename-safe id of the current user: suffix of global names (Windows named pipes
    live in one machine-wide namespace)."""
    if hasattr(os, "getuid"):
        return str(os.getuid())
    name = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    safe = "".join(c for c in name if c.isalnum() or c in "-_.")[:40]
    return safe or "user"


def local_socket_name(base: str) -> str:
    """Name for a ``QLocalServer``: a full path in ``runtime_dir()`` when there is one (only
    this user can reach it), otherwise the bare name; on Windows the bare name gets the user
    tag, because named pipes are machine wide (the server also restricts access to the user)."""
    if IS_WINDOWS:
        return f"{base}-{user_tag()}"
    rd = runtime_dir()
    path = os.path.join(rd, base) if rd else base
    return path if len(os.fsencode(path)) < 104 else base   # sun_path: 104 on macOS, 108 Linux


def ffmpeg_exe() -> str:
    """The ffmpeg program: ``$SOUNDBOARD_FFMPEG``, the copy bundled with the app (installers
    put it in ``<bundle>/ffmpeg/``), then ``ffmpeg`` from PATH."""
    env = os.environ.get(FFMPEG_ENV, "")
    if env and os.path.isabs(env) and os.path.isfile(env):
        return env
    name = "ffmpeg.exe" if IS_WINDOWS else "ffmpeg"
    candidates = []
    bundle = bundle_dir()
    if bundle is not None:
        candidates += [bundle / "ffmpeg" / name, bundle / name]
        exe_dir = Path(os.path.abspath(sys.executable)).parent
        candidates += [exe_dir / "ffmpeg" / name]
        if IS_MACOS:   # PoundSad.app/Contents/MacOS/PoundSad -> Contents/Resources|Frameworks
            candidates += [exe_dir.parent / "Resources" / "ffmpeg" / name,
                           exe_dir.parent / "Frameworks" / "ffmpeg" / name]
    for path in candidates:
        if path.is_file():
            return str(path)
    found = shutil.which("ffmpeg")
    if found:
        return found
    if IS_MACOS:   # apps started from Finder/launchd don't get Homebrew's PATH
        for path in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
            if os.path.isfile(path):
                return path
    return "ffmpeg"


def no_window_kwargs() -> dict:
    """``subprocess`` keyword arguments for a console helper (ffmpeg) started by the GUI: on
    Windows a windowed app that runs a console program flashes a console window otherwise.
    (QProcess already does this by itself.)"""
    if IS_WINDOWS:
        return {"creationflags": 0x08000000}   # CREATE_NO_WINDOW
    return {}


def app_command() -> list[str]:
    """argv that starts the app (no arguments): the bundled executable when frozen, the
    distribution launcher on Linux packages, else ``python -m soundboard``."""
    if is_frozen():
        return [os.path.abspath(sys.executable)]
    launcher = os.environ.get("POUNDSAD_LAUNCHER", "")
    if launcher and os.path.isabs(launcher) and os.path.isfile(launcher) and os.access(launcher, os.X_OK):
        return [launcher]
    exe = sys.executable or "python3"
    if IS_WINDOWS:   # pythonw.exe: no console window for a GUI app started at login
        w = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.basename(exe).lower() == "python.exe" and os.path.isfile(w):
            exe = w
    return [exe, "-m", "soundboard"]


def mac_app_bundle() -> Path | None:
    """``/Applications/PoundSad.app`` when running from a macOS app bundle, else None."""
    if not (IS_MACOS and is_frozen()):
        return None
    p = Path(os.path.abspath(sys.executable))
    for parent in p.parents:
        if parent.suffix == ".app":
            return parent
    return None
