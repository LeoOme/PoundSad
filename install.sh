#!/usr/bin/env bash
# Adds PoundSad to the KDE application menu (user-local, no root needed) and registers it
# as the handler for soundpad:// links (opened by the add buttons on sites like uwupad.me) and
# wavelink:// links (the "Add to Wave Link" button on myinstants.com).
# To undo the link handlers: remove the x-scheme-handler/soundpad and x-scheme-handler/wavelink
# lines from ~/.config/mimeapps.list.
# Start at login is NOT enabled here (Settings -> Startup in the app); if it already is, its
# autostart entry is rewritten so it points at this folder.
# PYTHON=/path/to/python ./install.sh: the interpreter with PySide6 (venv, pyenv...) for the
# menu entry; by default the entry runs "python3" from the system PATH.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python="${PYTHON:-python3}"
# One Desktop Entry Exec argument: double-quoted unless only safe characters, with \ " ` $
# escaped inside; then the string escaping (\ doubled again) and % written as %%.
desktop_exec_arg() {
    local s="$1"
    if [[ "$s" =~ [^A-Za-z0-9_./+-] ]]; then
        s="${s//\\/\\\\}"; s="${s//\"/\\\"}"; s="${s//\`/\\\`}"; s="${s//\$/\\\$}"
        s="\"$s\""
    fi
    s="${s//\\/\\\\}"
    printf '%s' "${s//%/%%}"
}
exec_python=python3
if [ -n "${PYTHON:-}" ]; then
    abs="$(command -v -- "$PYTHON")" || { echo "Error: PYTHON=$PYTHON not found" >&2; exit 1; }
    case "$abs" in
        /*) ;;
        *) abs="$(cd "$(dirname -- "$abs")" && pwd)/$(basename -- "$abs")" ;;
    esac
    exec_python="$(desktop_exec_arg "$abs")"
fi
if ! "$python" -c 'import PySide6' >/dev/null 2>&1; then
    echo "Warning: $python cannot import PySide6, so the menu entry will not start PoundSad." >&2
    echo "         Use the interpreter that has it: PYTHON=/path/to/python ./install.sh" >&2
fi
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
icons="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
mkdir -p "$apps" "$icons"
install -m644 "$here/data/soundboard.svg" "$icons/soundboard.svg"
cat > "$apps/soundboard.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=PoundSad
GenericName=Soundboard
Comment=Play sounds in your headphones and into your microphone
Comment[it]=Riproduci suoni in cuffia e nel microfono
Exec=$exec_python -m soundboard %u
Path=$here
Icon=soundboard
Terminal=false
Categories=AudioVideo;Audio;
Keywords=sound;soundboard;sounds;microphone;suoni;microfono;
Keywords[it]=soundboard;suoni;suono;microfono;
MimeType=x-scheme-handler/soundpad;x-scheme-handler/wavelink;
StartupWMClass=soundboard
DESKTOP
update-desktop-database "$apps" 2>/dev/null || true
xdg-mime default soundboard.desktop x-scheme-handler/soundpad x-scheme-handler/wavelink \
    || echo "Warning: could not register soundpad:// and wavelink:// links (xdg-mime)" >&2
if command -v kbuildsycoca6 >/dev/null 2>&1; then
    kbuildsycoca6 >/dev/null 2>&1 || true   # let KDE see the new handler right away
fi
# Start at login: only refresh an existing entry (the project folder may have moved).
(cd "$here" && "$python" -m soundboard.autostart --refresh) \
    || echo "Warning: could not refresh the start-at-login entry" >&2
echo "Installed: $apps/soundboard.desktop"
echo "Link soundpad:// -> $(xdg-mime query default x-scheme-handler/soundpad)"
echo "Link wavelink:// -> $(xdg-mime query default x-scheme-handler/wavelink)"
