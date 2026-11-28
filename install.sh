#!/usr/bin/env bash
# Adds PoundSad to the KDE application menu (user-local, no root needed) and registers it
# as the handler for soundpad:// links ("Add to Soundpad" on sites like uwupad.me).
# To undo the link handler: remove the x-scheme-handler/soundpad line from ~/.config/mimeapps.list.
# Start at login is NOT enabled here (Settings -> Startup in the app); if it already is, its
# autostart entry is rewritten so it points at this folder.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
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
Exec=python3 -m soundboard %u
Path=$here
Icon=soundboard
Terminal=false
Categories=AudioVideo;Audio;
Keywords=sound;soundboard;sounds;microphone;soundpad;suoni;microfono;
Keywords[it]=soundboard;suoni;suono;microfono;soundpad;
MimeType=x-scheme-handler/soundpad;
StartupWMClass=soundboard
DESKTOP
update-desktop-database "$apps" 2>/dev/null || true
xdg-mime default soundboard.desktop x-scheme-handler/soundpad \
    || echo "Warning: could not register soundpad:// links (xdg-mime)" >&2
if command -v kbuildsycoca6 >/dev/null 2>&1; then
    kbuildsycoca6 >/dev/null 2>&1 || true   # let KDE see the new handler right away
fi
# Start at login: only refresh an existing entry (the project folder may have moved).
(cd "$here" && python3 -m soundboard.autostart --refresh) \
    || echo "Warning: could not refresh the start-at-login entry" >&2
echo "Installed: $apps/soundboard.desktop"
echo "Link soundpad:// -> $(xdg-mime query default x-scheme-handler/soundpad)"
