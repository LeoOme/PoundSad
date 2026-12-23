#!/usr/bin/env bash
# Runs INSIDE a podman container (see build.sh): wraps build/stage as an AppImage.
# /src = the project (read-only), /out = dist/.
# An AppImage is the official type-2 runtime (statically linked: no FUSE 2 needed, which Fedora
# Atomic drops from version 44) followed by a squashfs of the AppDir, so no other tool is needed.
set -euo pipefail
RUNTIME_TAG=20251108
RUNTIME_SHA256=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d
RUNTIME_LICENSE_SHA256=aa154fc9070614bbe7921f89db11efd1dba7a1f3a41685958110e2230f9c0ca1
BASE=https://github.com/AppImage/type2-runtime
VERSION="$(cat /src/build/VERSION)"

dnf -y -q install --setopt=install_weak_deps=False squashfs-tools desktop-file-utils >/dev/null
curl -fsSL --retry 3 -o /tmp/runtime "$BASE/releases/download/$RUNTIME_TAG/runtime-x86_64"
echo "$RUNTIME_SHA256  /tmp/runtime" | sha256sum -c --quiet
curl -fsSL --retry 3 -o /tmp/runtime-license \
    "https://raw.githubusercontent.com/AppImage/type2-runtime/$RUNTIME_TAG/LICENSE"
echo "$RUNTIME_LICENSE_SHA256  /tmp/runtime-license" | sha256sum -c --quiet

dir=/tmp/AppDir
rm -rf "$dir"; mkdir "$dir"
cp -a /src/build/stage/. "$dir/"
rm -rf "$dir/usr/bin"       # the packages' launchers: they point at /usr/lib/poundsad
install -m755 /src/packaging/appimage/AppRun "$dir/AppRun"
sed 's/^Exec=poundsad /Exec=AppRun /' "$dir/usr/share/applications/soundboard.desktop" \
    > "$dir/soundboard.desktop"
echo "X-AppImage-Version=$VERSION" >> "$dir/soundboard.desktop"
cp "$dir/soundboard.desktop" "$dir/usr/share/applications/soundboard.desktop"
desktop-file-validate "$dir/soundboard.desktop"
cp "$dir/usr/share/icons/hicolor/scalable/apps/soundboard.svg" "$dir/soundboard.svg"
ln -s soundboard.svg "$dir/.DirIcon"
install -m644 /tmp/runtime-license \
    "$dir/usr/share/licenses/poundsad/third-party/AppImage-type2-runtime-LICENSE"

mksquashfs "$dir" /tmp/app.squashfs -root-owned -noappend -no-progress -quiet \
    -comp zstd -Xcompression-level 19 -b 256K
out="/out/PoundSad-$VERSION-x86_64.AppImage"
cat /tmp/runtime /tmp/app.squashfs > /tmp/out.AppImage
install -m755 /tmp/out.AppImage "$out"
echo "== built $(basename "$out")"
