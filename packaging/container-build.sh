#!/usr/bin/env bash
# Runs INSIDE a podman container of the target distribution (see build.sh):
#   container-build.sh <ubuntu|debian|fedora|arch>
# /src = the project (read-only), /src/build/stage = the staged tree (stage.py), /out = dist/.
# Builds the native package. The system library dependencies are not hand-written: every ELF
# file of the bundled PySide6 is run through ldd here, each system library it needs is mapped to
# the package that owns it in this distribution, and the build fails if one can't be resolved.
set -euo pipefail
target="$1"
STAGE=/src/build/stage
VERSION="$(cat /src/build/VERSION)"
PKGREL=1
SUMMARY="Low-latency soundboard that plays sounds into your microphone (PipeWire)"
DESC="PoundSad is a soundboard for Linux desktops with PipeWire. It plays sounds in your
headphones and mixes them into the microphone your voice apps already record from, without
a virtual microphone, so filters such as Easy Effects stay on. Grid and list views, custom
icons, overlap/stop policies, loops, KDE global shortcuts, a non-destructive audio editor,
soundpad:// and wavelink:// web import and a local import socket for other apps."
URL="https://github.com/LeoOme/PoundSad"
MAINTAINER="LeoOme <195440284+LeoOme@users.noreply.github.com>"

say() { printf '\n== %s\n' "$*"; }

# Candidate runtime libraries (only so that ldd can resolve; the real list is computed below).
case "$target" in
ubuntu|debian)
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends binutils file \
        libxkbcommon0 libxkbcommon-x11-0 libxcb1 libxcb-cursor0 libxcb-icccm4 libxcb-image0 \
        libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 libxcb-xkb1 libxcb-randr0 libxcb-sync1 \
        libxcb-xfixes0 libxcb-shm0 libxcb-render0 libxcb-util1 libxcb-glx0 libxcb-xinput0 \
        libx11-6 libx11-xcb1 libxrandr2 libxext6 libxrender1 libsm6 libice6 libegl1 libgl1 libopengl0 \
        libglx0 libfontconfig1 libfreetype6 libdbus-1-3 libwayland-client0 libwayland-cursor0 \
        libwayland-egl1 libpulse0 libdrm2 libgbm1 zlib1g libzstd1 libgssapi-krb5-2 \
        libglib2.0-0t64 >/dev/null
    owner() { dpkg -S "$1" 2>/dev/null | head -1 | cut -d: -f1; }
    ;;
fedora)
    dnf -y -q install --setopt=install_weak_deps=False rpm-build binutils file libxkbcommon libxkbcommon-x11 libxcb \
        xcb-util-cursor xcb-util-wm xcb-util-image xcb-util-keysyms xcb-util-renderutil xcb-util \
        libX11 libX11-xcb libXrandr libXext libXrender libSM libICE libglvnd-egl libglvnd-glx \
        libglvnd-opengl mesa-libEGL mesa-libGL fontconfig freetype dbus-libs libwayland-client \
        libwayland-cursor libwayland-egl pulseaudio-libs libdrm mesa-libgbm zlib-ng-compat \
        libzstd krb5-libs glib2 >/dev/null
    owner() { rpm -qf --qf '%{NAME}\n' "$1" 2>/dev/null | head -1; }
    ;;
arch)
    pacman -Syu --noconfirm --needed base-devel binutils file libxkbcommon libxkbcommon-x11 \
        libxcb xcb-util-cursor xcb-util-wm xcb-util-image xcb-util-keysyms xcb-util-renderutil \
        xcb-util libx11 libxrandr libxext libxrender libsm libice libglvnd mesa fontconfig freetype2 dbus \
        wayland libpulse libdrm zlib zstd krb5 glib2 >/dev/null
    owner() { pacman -Qqo "$1" 2>/dev/null | head -1; }
    ;;
*) echo "unknown target $target" >&2; exit 2 ;;
esac

say "resolving system libraries ($target)"
declare -A pkgs=()
missing=()
# Only the DIRECT dependencies (DT_NEEDED) of the bundled files become package dependencies (their
# own dependencies come with those packages); ldd says where each one resolves.
while IFS= read -r -d '' f; do
    head -c4 "$f" | grep -q $'\x7fELF' || continue
    declare -A where=()
    while IFS= read -r line; do
        if [[ "$line" =~ ^[[:space:]]*([^[:space:]]+)\ =\>\ not\ found ]]; then
            where["${BASH_REMATCH[1]}"]="NOTFOUND"
        elif [[ "$line" =~ ^[[:space:]]*([^[:space:]]+)\ =\>\ (/[^\(]+)\ \(0x ]]; then
            where["$(basename "${BASH_REMATCH[1]}")"]="${BASH_REMATCH[2]}"   # Arch: loader by path
        elif [[ "$line" =~ ^[[:space:]]*(/[^[:space:]]+)\ \(0x ]]; then   # the dynamic loader
            where["$(basename "${BASH_REMATCH[1]}")"]="${BASH_REMATCH[1]}"
        fi
    done < <(ldd "$f" 2>/dev/null || true)
    while read -r need; do
        lib="${where[$need]:-NOTFOUND}"
        if [ "$lib" = NOTFOUND ]; then
            missing+=("$need (needed by ${f#"$STAGE"})"); continue
        fi
        [[ "$lib" == "$STAGE"/* ]] && continue          # bundled
        real="$(readlink -f "$lib")"
        p="$(owner "$real")"; [ -n "$p" ] || p="$(owner "$lib")"
        [ -n "$p" ] || p="$(owner "/usr${lib#/usr}")"
        if [ -n "$p" ]; then pkgs["$p"]=1; else missing+=("$lib (no owning package)"); fi
    done < <(readelf -d "$f" 2>/dev/null | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p')
    unset where
done < <(find "$STAGE/usr/lib/poundsad/vendor" -type f -name '*.so*' -print0)
if [ ${#missing[@]} -gt 0 ]; then
    printf 'UNRESOLVED: %s\n' "${missing[@]}" | sort -u >&2
    exit 1
fi
libdeps=("${!pkgs[@]}")
# minus the packages the templates already require by name (tools that are also libraries)
printf '%s\n' glib2 libpulse pulseaudio-libs | sort > /tmp/fixed
printf '%s\n' "${libdeps[@]}" | sort | comm -23 - /tmp/fixed > "/tmp/libdeps"
echo "$(wc -l < /tmp/libdeps) library packages: $(tr '\n' ' ' < /tmp/libdeps)"

mkdir -p /out
case "$target" in
ubuntu|debian)
    tag="$(. /etc/os-release && echo "${ID}${VERSION_ID}")"
    tools="python3 (>= 3.11), ffmpeg, pipewire-bin, pulseaudio-utils, libglib2.0-bin, coreutils, xdg-utils"
    tls="$(if apt-cache show libssl3t64 >/dev/null 2>&1; then echo libssl3t64; else echo libssl3; fi)"
    deps="$tools, $tls"
    while read -r p; do
        case "$p" in libc6) deps="$deps, libc6 (>= 2.34)" ;; *) deps="$deps, $p" ;; esac
    done < /tmp/libdeps
    root=/tmp/debroot
    rm -rf "$root"; mkdir -p "$root/DEBIAN"
    cp -a "$STAGE/." "$root/"
    size=$(du -sk --exclude=DEBIAN "$root" | cut -f1)
    {
        echo "Package: poundsad"
        echo "Version: ${VERSION}-${PKGREL}~${tag}"
        echo "Architecture: amd64"
        echo "Maintainer: $MAINTAINER"
        echo "Installed-Size: $size"
        echo "Depends: $deps"
        echo "Recommends: pipewire-pulse, desktop-file-utils"
        echo "Suggests: plasma-workspace"
        echo "Section: sound"
        echo "Priority: optional"
        echo "Homepage: $URL"
        echo "Description: $SUMMARY"
        printf '%s\n' "$DESC" | sed 's/^/ /'
    } > "$root/DEBIAN/control"
    # file name with "." where the version has "~": GitHub release assets can't hold a "~"
    out="/out/poundsad_${VERSION}-${PKGREL}.${tag}_amd64.deb"
    dpkg-deb --root-owner-group -Zxz --build "$root" "$out" >/dev/null
    say "built $(basename "$out")"; dpkg-deb -f "$out" Depends
    ;;
fedora)
    top=/tmp/rpm; rm -rf "$top"; mkdir -p "$top"/{SPECS,SOURCES,BUILD,RPMS,SRPMS}
    cp -a "$STAGE" "$top/SOURCES/stage"
    sed 's/^/Requires:       /' /tmp/libdeps > /tmp/reqs
    printf '%s\n' "$DESC" > /tmp/desc
    sed -e "s|@VERSION@|$VERSION|g" -e "s|@RELEASE@|$PKGREL|g" -e "s|@SUMMARY@|$SUMMARY|" \
        -e "s|@DATE@|$(LC_ALL=C date -u +'%a %b %d %Y')|" -e "s|@URL@|$URL|" -e '/@LIBREQUIRES@/{r /tmp/reqs' -e 'd}' -e '/@DESCRIPTION@/{r /tmp/desc' -e 'd}' \
        /src/packaging/rpm/poundsad.spec.in > "$top/SPECS/poundsad.spec"
    rpmbuild -bb --quiet --define "_topdir $top" "$top/SPECS/poundsad.spec"
    cp "$top"/RPMS/x86_64/*.rpm /out/
    say "built $(basename "$top"/RPMS/x86_64/*.rpm)"; rpm -qpR "$top"/RPMS/x86_64/*.rpm | tr '\n' ' '; echo
    ;;
arch)
    useradd -m builder 2>/dev/null || true
    work=/tmp/arch; rm -rf "$work"; mkdir -p "$work/src"
    cp -a "$STAGE" "$work/src/stage"
    deps="$(tr '\n' ' ' < /tmp/libdeps)"
    sed -e "s|@VERSION@|$VERSION|" -e "s|@RELEASE@|$PKGREL|" -e "s|@SUMMARY@|$SUMMARY|" \
        -e "s|@URL@|$URL|" -e "s|@LIBDEPS@|$deps|" /src/packaging/arch/PKGBUILD.in > "$work/PKGBUILD"
    chown -R builder "$work"
    (cd "$work" && runuser -u builder -- env PKGEXT=.pkg.tar.zst SRCDEST="$work/src" \
        makepkg --nodeps --noextract --force --nocheck >/dev/null)
    cp "$work"/poundsad-*.pkg.tar.zst /out/
    say "built $(basename "$work"/poundsad-*.pkg.tar.zst)"
    ;;
esac
