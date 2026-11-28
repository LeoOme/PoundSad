"""Start at login through an XDG autostart entry.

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
    if path and os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK):
        return path
    return None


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


def _existing_python() -> str | None:
    """Absolute interpreter of the current entry's ``Exec`` if it is still executable (refresh
    keeps the interpreter the app was started with), else None."""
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
            prog = prog.replace("%%", "%")
            if os.path.isabs(prog) and os.path.isfile(prog) and os.access(prog, os.X_OK):
                return prog
            return None
    return None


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


def is_enabled() -> bool:
    return autostart_path().is_file()


def set_enabled(on: bool, python: str | None = None) -> None:
    """Create (or rewrite) / remove the autostart entry. Raises OSError on failure.
    ``python``: interpreter for ``Exec`` (default: _python())."""
    path = autostart_path()
    if not on:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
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
    if is_enabled():
        set_enabled(True, None if packaged_launcher() else _existing_python())
        return True
    return False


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
                print(tr("Start at login updated: {path}", path=autostart_path()))
            return 0
        elif arg != "--status":
            print(tr("Usage: {command}",
                     command="python3 -m soundboard.autostart [--status|--enable|--disable|--refresh]"),
                  file=sys.stderr)
            return 2
    except OSError as exc:
        print(tr("Couldn't change start at login ({path}): {error}", path=autostart_path(), error=exc),
              file=sys.stderr)
        return 1
    print(tr("Start at login: on ({path})", path=autostart_path()) if is_enabled()
          else tr("Start at login: off ({path})", path=autostart_path()))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
