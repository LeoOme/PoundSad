"""Start at login: an XDG autostart entry (Linux), the ``Run`` registry key (Windows) or a
LaunchAgent (macOS).

Windows: the value ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\PoundSad``
(``platform_support.WINDOWS_RUN_VALUE``; the installer's "start at login" task and its
uninstaller use the same name) holds ``"<PoundSad.exe>" --minimized``. macOS:
``~/Library/LaunchAgents/<MAC_BUNDLE_ID>.plist`` with ``RunAtLoad``. In both cases the entry
existing means start at login is enabled, and ``refresh()`` re-points it at the current
executable (the app was moved or updated).

Linux:

The file ``$XDG_CONFIG_HOME/autostart/soundboard.desktop`` (default ``~/.config/autostart``) is the
single source of truth: it exists <=> start at login is enabled. No Qt here, so install.sh can use it:

    python3 -m soundboard.autostart --refresh   # rewrite the file if enabled (project dir moved)
    python3 -m soundboard.autostart --enable | --disable | --status

Installed from a distribution package, the launcher (``/usr/bin/poundsad``) exports
``POUNDSAD_LAUNCHER``: the entry then runs ``poundsad --minimized`` and has no ``Path=``.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from . import APP_NAME

FILE_NAME = "soundboard.desktop"
EXEC = "python3 -m soundboard --minimized"   # with the interpreter replaced, see _exec_line()
_ARGS = " -m soundboard --minimized"
_RESERVED = set(" \t\n\"'\\><~|&;$*?#()`")   # Desktop Entry spec, "The Exec key"
LAUNCHER_ENV = "POUNDSAD_LAUNCHER"   # set by the packaged launcher to its own absolute path
COMMENT = "Starts {app} at login, so global shortcuts work right away"   # English source (tr key)


def autostart_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or ""
    root = Path(base) if base and os.path.isabs(base) else Path.home() / ".config"
    return root / "autostart"


def autostart_path() -> Path:
    return autostart_dir() / FILE_NAME


def project_dir() -> Path:
    """Folder that contains the ``soundboard`` package (``python3 -m soundboard`` runs from here)."""
    return Path(__file__).resolve().parent.parent


def packaged_launcher() -> str | None:
    """Absolute path of the installed launcher when running from a distribution package."""
    path = os.environ.get(LAUNCHER_ENV, "")
    return path if path and _executable(path) else None


def _escape(value: str) -> str:
    """Desktop Entry ``string`` escaping. Spaces need none (``Path=`` is not an Exec line)."""
    return (value.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t")
            .replace("\r", "\\r"))


def _python() -> str:
    """Interpreter for ``Exec``: plain ``python3`` when that is the interpreter running now
    (resolved through PATH, not a venv: a venv's python3 is a symlink to the system one but
    has its own packages), otherwise ``sys.executable``. The login session and the menu resolve
    ``python3`` from the system PATH, which may have no PySide6 (venv, pyenv, ...)."""
    exe = sys.executable
    found = shutil.which("python3")
    if not exe or (found and os.path.realpath(found) == os.path.realpath(exe)
                   and sys.prefix == sys.base_prefix):
        return "python3"
    return exe


def _quote_exec_arg(arg: str) -> str:
    """One ``Exec`` argument: double-quoted if it has reserved characters (``"`` `` ` `` ``$``
    ``\\`` escaped inside), ``%`` doubled. The string escaping (_escape) is applied after."""
    if any(c in _RESERVED for c in arg):
        arg = '"' + re.sub(r'(["`$\\])', r"\\\1", arg) + '"'
    return arg.replace("%", "%%")


def _exec_line(python: str | None = None) -> str:
    return _escape(_quote_exec_arg(python or _python()) + _ARGS)


def _unescape(value: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"s": " ", "n": "\n", "t": "\t", "r": "\r"}.get(m[1], m[1]),
                  value)


def _executable(path: str) -> bool:
    return os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def _entry_program() -> str | None:
    """The program in the current entry's ``Exec``, as written there."""
    try:
        lines = autostart_path().read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    for line in lines:
        if line.startswith("Exec="):
            value = _unescape(line[5:])
            if value.startswith('"'):   # quoted argument: \" \` \$ \\ escapes inside
                m = re.match(r'"((?:[^"\\]|\\.)*)"', value)
                if not m:
                    return None
                prog = re.sub(r"\\(.)", r"\1", m[1])
            else:
                prog = value.split(" ", 1)[0]
            return prog.replace("%%", "%")
    return None


def _existing_python() -> str | None:
    """Absolute interpreter of the current entry's ``Exec`` if it is still executable (refresh
    keeps the interpreter the app was started with), else None."""
    prog = _entry_program()
    return prog if prog and _executable(prog) else None


def _comment_lines() -> list[str]:
    """``Comment=`` in English plus a ``Comment[<lang>]=`` line per translation, so the entry is
    localized by the desktop whatever language the app runs in."""
    from . import i18n
    lines = [f"Comment={_escape(COMMENT.format(app=APP_NAME))}"]
    for lang in i18n.LANGUAGES:
        text = i18n.load_catalog(lang).get(COMMENT)
        if text:
            try:
                text = text.format(app=APP_NAME)
            except (KeyError, IndexError, ValueError):
                continue
            lines.append(f"Comment[{lang}]={_escape(text)}")
    return lines


def desktop_entry(python: str | None = None) -> str:
    launcher = packaged_launcher()
    if launcher:   # installed package: the launcher finds the app itself, no working dir needed
        run = [f"Exec={_escape(_quote_exec_arg(launcher))} --minimized"]
    else:
        run = [f"Exec={_exec_line(python)}", f"Path={_escape(str(project_dir()))}"]
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        f"Name={APP_NAME}",
        *_comment_lines(),
        *run,
        "Icon=soundboard",
        "Terminal=false",
        "X-GNOME-Autostart-enabled=true",
        # Plasma: start after the panel, so the tray icon has somewhere to go.
        "X-KDE-autostart-after=panel",
        "",
    ])


# ============================================================================ Windows
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_winreg = None   # the winreg module, loaded lazily (tests inject a fake)


def _reg():
    global _winreg
    if _winreg is None:
        import winreg
        _winreg = winreg
    return _winreg


def _win_quote(arg: str) -> str:
    """One argument of a Windows command line (CommandLineToArgvW rules)."""
    if arg and not any(c in arg for c in ' \t"'):
        return arg
    out, backslashes = ['"'], 0
    for c in arg:
        if c == "\\":
            backslashes += 1
            continue
        if c == '"':
            out.append("\\" * (backslashes * 2 + 1) + '"')
        else:
            out.append("\\" * backslashes + c)
        backslashes = 0
    out.append("\\" * (backslashes * 2) + '"')
    return "".join(out)


def windows_command() -> str:
    """Command stored in the Run key. From source (no installer) ``pythonw -m soundboard``
    needs the project folder on sys.path, and a Run entry has no working directory: ``-c``."""
    from .platform_support import app_command, is_frozen
    argv = app_command()
    if not is_frozen() and argv[1:] == ["-m", "soundboard"]:
        code = (f"import sys; sys.path.insert(0, {str(project_dir())!r}); "
                "from soundboard.app import main; sys.exit(main())")
        argv = [argv[0], "-c", code]
    return " ".join(_win_quote(a) for a in argv) + " --minimized"


def _win_is_enabled() -> bool:
    from .platform_support import WINDOWS_RUN_VALUE
    reg = _reg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, _RUN_KEY, 0, reg.KEY_READ) as key:
            reg.QueryValueEx(key, WINDOWS_RUN_VALUE)
            return True
    except OSError:
        return False


def _win_set_enabled(on: bool) -> None:
    from .platform_support import WINDOWS_RUN_VALUE
    reg = _reg()
    if not on:
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, _RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
                reg.DeleteValue(key, WINDOWS_RUN_VALUE)
        except FileNotFoundError:
            pass
        return
    with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, _RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
        reg.SetValueEx(key, WINDOWS_RUN_VALUE, 0, reg.REG_SZ, windows_command())


# ============================================================================ macOS
def launch_agent_path() -> Path:
    from .platform_support import MAC_BUNDLE_ID
    return Path.home() / "Library" / "LaunchAgents" / f"{MAC_BUNDLE_ID}.plist"


def launch_agent() -> bytes:
    import plistlib
    from .platform_support import MAC_BUNDLE_ID, app_command, is_frozen
    agent = {
        "Label": MAC_BUNDLE_ID,
        "ProgramArguments": [*app_command(), "--minimized"],
        "RunAtLoad": True,
        "ProcessType": "Interactive",
        "LimitLoadToSessionType": "Aqua",   # GUI login only (not ssh sessions)
    }
    if not is_frozen():
        agent["WorkingDirectory"] = str(project_dir())
    return plistlib.dumps(agent)


def _write_atomic(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


# ============================================================================ dispatch
def entry_location() -> str:
    """Where the entry lives, for messages."""
    from .platform_support import IS_MACOS, IS_WINDOWS, WINDOWS_RUN_VALUE
    if IS_WINDOWS:
        return f"HKEY_CURRENT_USER\\{_RUN_KEY}\\{WINDOWS_RUN_VALUE}"
    if IS_MACOS:
        return str(launch_agent_path())
    return str(autostart_path())


def is_enabled() -> bool:
    from .platform_support import IS_MACOS, IS_WINDOWS
    if IS_WINDOWS:
        return _win_is_enabled()
    if IS_MACOS:
        return launch_agent_path().is_file()
    return autostart_path().is_file()


def set_enabled(on: bool, python: str | None = None) -> None:
    """Create (or rewrite) / remove the autostart entry. Raises OSError on failure.
    ``python``: interpreter for ``Exec`` (Linux; default: _python())."""
    from .platform_support import IS_MACOS, IS_WINDOWS
    if IS_WINDOWS:
        _win_set_enabled(on)
        return
    if IS_MACOS:
        if on:
            _write_atomic(launch_agent_path(), launch_agent())
        else:
            try:
                launch_agent_path().unlink()
            except FileNotFoundError:
                pass
        return
    path = autostart_path()
    if not on:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    if os.environ.get(LAUNCHER_ENV) and not packaged_launcher():
        # An AppImage moved while it runs: the entry would point into its temporary mount.
        from .i18n import tr
        raise OSError(tr("PoundSad's file was moved or deleted: quit PoundSad and start it from "
                         "its new place"))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(desktop_entry(python))
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def refresh() -> bool:
    """Rewrite the entry if autostart is enabled (e.g. the project folder moved). Returns is_enabled().
    An absolute interpreter already in the entry is kept (install.sh runs this with the system
    python3, the app may run in a venv)."""
    from .platform_support import IS_LINUX
    if is_enabled():
        if IS_LINUX:
            set_enabled(True, None if packaged_launcher() else _existing_python())
        else:
            set_enabled(True)
        return True
    return False


def repair() -> bool:
    """Called when an installed package or AppImage starts: if start at login is enabled but the
    program it runs is gone (the AppImage was moved or renamed), point it at this one. An entry
    that still works, maybe of another copy of the app, is left alone. True if rewritten."""
    if not packaged_launcher() or not is_enabled():
        return False
    prog = _entry_program()
    if prog is None or not os.path.isabs(prog) or _executable(prog):
        return False
    set_enabled(True)
    return True


def _main(argv: list[str]) -> int:
    from .i18n import tr
    arg = argv[0] if argv else "--status"
    try:
        if arg == "--enable":
            set_enabled(True)
        elif arg == "--disable":
            set_enabled(False)
        elif arg == "--refresh":
            if refresh():
                print(tr("Start at login updated: {path}", path=entry_location()))
            return 0
        elif arg != "--status":
            print(tr("Usage: {command}",
                     command="python3 -m soundboard.autostart [--status|--enable|--disable|--refresh]"),
                  file=sys.stderr)
            return 2
    except OSError as exc:
        print(tr("Couldn't change start at login ({path}): {error}", path=entry_location(), error=exc),
              file=sys.stderr)
        return 1
    print(tr("Start at login: on ({path})", path=entry_location()) if is_enabled()
          else tr("Start at login: off ({path})", path=entry_location()))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
