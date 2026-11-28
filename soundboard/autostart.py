"""Start at login through an XDG autostart entry.

The file ``$XDG_CONFIG_HOME/autostart/soundboard.desktop`` (default ``~/.config/autostart``) is the
single source of truth: it exists <=> start at login is enabled. No Qt here, so install.sh can use it:

    python3 -m soundboard.autostart --refresh   # rewrite the file if enabled (project dir moved)
    python3 -m soundboard.autostart --enable | --disable | --status
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import APP_NAME

FILE_NAME = "soundboard.desktop"
EXEC = "python3 -m soundboard --minimized"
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


def _escape(value: str) -> str:
    """Desktop Entry ``string`` escaping. Spaces need none (``Path=`` is not an Exec line)."""
    return (value.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t")
            .replace("\r", "\\r"))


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


def desktop_entry() -> str:
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        f"Name={APP_NAME}",
        *_comment_lines(),
        f"Exec={EXEC}",
        f"Path={_escape(str(project_dir()))}",
        "Icon=soundboard",
        "Terminal=false",
        "X-GNOME-Autostart-enabled=true",
        # Plasma: start after the panel, so the tray icon has somewhere to go.
        "X-KDE-autostart-after=panel",
        "",
    ])


def is_enabled() -> bool:
    return autostart_path().is_file()


def set_enabled(on: bool) -> None:
    """Create (or rewrite) / remove the autostart entry. Raises OSError on failure."""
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
            fh.write(desktop_entry())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def refresh() -> bool:
    """Rewrite the entry if autostart is enabled (e.g. the project folder moved). Returns is_enabled()."""
    if is_enabled():
        set_enabled(True)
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
