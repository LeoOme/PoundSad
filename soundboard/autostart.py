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

FILE_NAME = "soundboard.desktop"
EXEC = "python3 -m soundboard --minimized"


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


def desktop_entry() -> str:
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=Soundboard",
        "Comment=Avvia la Soundboard all'accesso, così le scorciatoie globali sono subito attive",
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
    arg = argv[0] if argv else "--status"
    try:
        if arg == "--enable":
            set_enabled(True)
        elif arg == "--disable":
            set_enabled(False)
        elif arg == "--refresh":
            if refresh():
                print(f"Avvio automatico aggiornato: {autostart_path()}")
            return 0
        elif arg != "--status":
            print("Uso: python3 -m soundboard.autostart [--status|--enable|--disable|--refresh]",
                  file=sys.stderr)
            return 2
    except OSError as exc:
        print(f"Impossibile modificare l'avvio automatico ({autostart_path()}): {exc}", file=sys.stderr)
        return 1
    print(f"Avvio all'accesso: {'attivo' if is_enabled() else 'disattivato'} ({autostart_path()})")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
