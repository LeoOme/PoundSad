#!/bin/bash
# Sign PoundSad.app and wrap it in a disk image: dist/PoundSad-<version>-macos-<arch>.dmg
#
#   packaging/desktop/macos/build_dmg.sh [dist/PoundSad.app] [output dir]
#
# Usually run by packaging/desktop/build.py after PyInstaller. macOS only (codesign, hdiutil).
#
# Signing:
#   * default: ad-hoc signature (codesign -s -). Free, no Apple account. Gatekeeper does not
#     trust it: the first time, users right-click the app > Open (macOS 15+: System Settings >
#     Privacy & Security > "Open Anyway"), or run
#         xattr -dr com.apple.quarantine /Applications/PoundSad.app
#   * MACOS_SIGN_IDENTITY="Developer ID Application: Name (TEAMID)": real signature with the
#     hardened runtime and macos/entitlements.plist (the identity must be in the keychain).
#
# Notarization (only with MACOS_SIGN_IDENTITY; needs a paid Apple Developer account). One of:
#   * MACOS_NOTARY_PROFILE: a keychain profile made with `xcrun notarytool store-credentials`;
#   * MACOS_NOTARY_KEY (path of the .p8 App Store Connect API key), MACOS_NOTARY_KEY_ID,
#     MACOS_NOTARY_ISSUER;
#   * MACOS_NOTARY_APPLE_ID, MACOS_NOTARY_TEAM_ID, MACOS_NOTARY_PASSWORD (app-specific password).
# The ticket is then stapled to the .dmg, so it opens without warnings, also offline.
#
# Other variables: POUNDSAD_DMG_ARCH (arm64 / x86_64; default: the app's main binary).
set -euo pipefail

APP=${1:-dist/PoundSad.app}
OUT=${2:-$(dirname "$APP")}
APP=${APP%/}
HERE=$(cd "$(dirname "$0")" && pwd)
ENTITLEMENTS="$HERE/entitlements.plist"
IDENTITY=${MACOS_SIGN_IDENTITY:-}

[[ "$(uname -s)" == Darwin ]] || { echo "build_dmg.sh: macOS only" >&2; exit 2; }
[[ -d "$APP/Contents/MacOS" ]] || { echo "build_dmg.sh: $APP is not an app bundle" >&2; exit 2; }

plist() { /usr/libexec/PlistBuddy -c "Print :$1" "$APP/Contents/Info.plist"; }
NAME=$(plist CFBundleName)
VERSION=$(plist CFBundleShortVersionString)
EXE="$APP/Contents/MacOS/$(plist CFBundleExecutable)"
ARCH=${POUNDSAD_DMG_ARCH:-$(lipo -archs "$EXE" | tr ' ' '\n' | sort | paste -sd+ -)}
[[ "$ARCH" == "arm64+x86_64" ]] && ARCH=universal
DMG="$OUT/$NAME-$VERSION-macos-$ARCH.dmg"
echo "== $NAME $VERSION ($ARCH): $APP -> $DMG"

# ------------------------------------------------------------------ sign
# Downloaded files carry quarantine/Finder attributes that codesign rejects.
xattr -cr "$APP"
if [[ -z "$IDENTITY" ]]; then
    echo "== ad-hoc signature (no MACOS_SIGN_IDENTITY)"
    codesign --force --deep --sign - "$APP"
else
    echo "== signing with: $IDENTITY"
    sign() { codesign --force --timestamp --options runtime --sign "$IDENTITY" "$@"; }
    # inside out: every Mach-O file outside framework bundles, then the frameworks, then the
    # app itself (the only one that gets the entitlements, with the helper ffmpeg program)
    while IFS= read -r -d '' f; do
        case "$f" in *.framework/*) continue ;; esac
        [[ "$f" == "$EXE" ]] && continue
        if file -b "$f" | grep -q "Mach-O"; then
            if [[ "$(basename "$f")" == ffmpeg ]]; then
                sign --entitlements "$ENTITLEMENTS" "$f"
            else
                sign "$f"
            fi
        fi
    done < <(find "$APP/Contents" -type f -print0)
    while IFS= read -r -d '' fw; do
        sign "$fw"
    done < <(find "$APP/Contents" -type d -name "*.framework" -prune -print0)
    sign --entitlements "$ENTITLEMENTS" "$APP"
fi
codesign --verify --deep --strict --verbose=2 "$APP"
codesign --display --verbose=2 "$APP" 2>&1 | grep -E "^(Identifier|Signature|TeamIdentifier|Runtime)" || true

# ------------------------------------------------------------------ disk image
STAGE=$(mktemp -d "${TMPDIR:-/tmp}/poundsad-dmg.XXXXXX")
trap 'rm -rf "$STAGE"' EXIT
ditto "$APP" "$STAGE/$(basename "$APP")"
ln -s /Applications "$STAGE/Applications"
mkdir -p "$OUT"
rm -f "$DMG"
# hdiutil sometimes fails with "Resource busy" right after a build: retry
for attempt in 1 2 3; do
    if hdiutil create -volname "$NAME $VERSION" -srcfolder "$STAGE" -fs HFS+ \
        -format UDZO -imagekey zlib-level=9 -ov "$DMG"; then
        break
    fi
    [[ $attempt == 3 ]] && exit 1
    sleep 5
done
[[ -n "$IDENTITY" ]] && codesign --force --timestamp --sign "$IDENTITY" "$DMG"
hdiutil verify "$DMG"

# ------------------------------------------------------------------ notarize
if [[ -n "$IDENTITY" ]]; then
    notary=()
    if [[ -n "${MACOS_NOTARY_PROFILE:-}" ]]; then
        notary=(--keychain-profile "$MACOS_NOTARY_PROFILE")
    elif [[ -n "${MACOS_NOTARY_KEY:-}" ]]; then
        notary=(--key "$MACOS_NOTARY_KEY" --key-id "${MACOS_NOTARY_KEY_ID:?}" --issuer "${MACOS_NOTARY_ISSUER:?}")
    elif [[ -n "${MACOS_NOTARY_APPLE_ID:-}" ]]; then
        notary=(--apple-id "$MACOS_NOTARY_APPLE_ID" --team-id "${MACOS_NOTARY_TEAM_ID:?}"
                --password "${MACOS_NOTARY_PASSWORD:?}")
    fi
    if (( ${#notary[@]} )); then
        echo "== notarizing (this takes a few minutes)"
        xcrun notarytool submit "$DMG" "${notary[@]}" --wait --timeout 30m
        xcrun stapler staple "$DMG"
        xcrun stapler validate "$DMG"
        spctl --assess --type open --context context:primary-signature --verbose=2 "$DMG" || true
    else
        echo "== not notarized (no MACOS_NOTARY_* variables): Gatekeeper will warn on first open"
    fi
fi
echo "== $DMG ($(du -h "$DMG" | cut -f1))"
