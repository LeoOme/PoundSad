#!/usr/bin/env bash
# Build the Linux packages with podman (no root, nothing installed on this machine):
#   packaging/build.sh [ubuntu] [debian] [fedora] [arch] [appimage]     (default: all)
# Output: dist/  (.deb for Ubuntu 24.04+ and Debian 13+, .rpm for Fedora, .pkg.tar.zst for Arch,
# .AppImage for Fedora Atomic / Bazzite and other immutable systems)
# Set NO_STAGE=1 to reuse build/stage from a previous run.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(dirname "$here")"
source "$here/images.sh"
targets=("$@"); [ ${#targets[@]} -gt 0 ] || targets=(ubuntu debian fedora arch appimage)

[ "${NO_STAGE:-0}" = 1 ] || python3 "$here/stage.py"
mkdir -p "$root/dist"
for t in "${targets[@]}"; do
    image="${BUILD_IMAGE[$t]:?unknown target $t}"
    echo "=== $t ($image)"
    script=container-build.sh; [ "$t" != appimage ] || script=appimage/build-in-container.sh
    # label=disable: the project folder is mounted as it is, without relabeling it for SELinux.
    podman run --rm --security-opt label=disable \
        -v "$root:/src:ro" -v "$root/dist:/out" "$image" \
        bash "/src/packaging/$script" "$t"
done
ls -l "$root/dist"
