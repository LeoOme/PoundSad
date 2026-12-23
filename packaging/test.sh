#!/usr/bin/env bash
# Install each package from dist/ in a clean container of its distribution (the package manager
# pulls the dependencies) and run packaging/smoke_test.py there as a normal user.
#   packaging/test.sh            every entry of TEST_MATRIX (images.sh)
#   packaging/test.sh fedora     only the packages tested on an image whose name contains "fedora"
#   packaging/test.sh appimage   only the AppImage
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(dirname "$here")"
source "$here/images.sh"
filter="${1:-}"
fail=0
for entry in "${TEST_MATRIX[@]}"; do
    kind="${entry%% *}"; image="${entry#* }"
    if [ -n "$filter" ]; then
        if [ "$kind" = appimage ]; then [ "$filter" = appimage ] || continue
        else [[ "$image" == *"$filter"* ]] || continue; fi
    fi
    case "$kind" in
        deb:*) pkg="$(ls "$root"/dist/poundsad_*."${kind#deb:}"_amd64.deb 2>/dev/null | tail -1)"
               install='export DEBIAN_FRONTEND=noninteractive; apt-get update -qq && apt-get install -y -qq "/pkg/$P" >/dev/null 2>&1' ;;
        rpm)   pkg="$(ls "$root"/dist/poundsad-*.x86_64.rpm 2>/dev/null | tail -1)"
               install='dnf -y -q install util-linux shadow-utils "/pkg/$P" >/dev/null 2>&1' ;;
        arch)  pkg="$(ls "$root"/dist/poundsad-*-x86_64.pkg.tar.zst 2>/dev/null | tail -1)"
               install='pacman -Syu --noconfirm -q >/dev/null 2>&1 && pacman -U --noconfirm "/pkg/$P" >/dev/null 2>&1' ;;
        # Nothing is installed: the system must have all it needs. No FUSE in a container: the
        # runtime extracts itself instead of mounting.
        appimage) pkg="$(ls "$root"/dist/PoundSad-*-x86_64.AppImage 2>/dev/null | tail -1)"
               install='export POUNDSAD_APPIMAGE="/pkg/$P" APPIMAGE_EXTRACT_AND_RUN=1' ;;
    esac
    if [ -z "$pkg" ]; then echo "=== $image: no package for $kind in dist/ (run build.sh)"; fail=1; continue; fi
    echo "=== $image  <-  $(basename "$pkg")"
    out="$(podman run --rm --security-opt label=disable -e P="$(basename "$pkg")" \
        -v "$root/dist:/pkg:ro" -v "$here/smoke_test.py:/smoke_test.py:ro" "$image" bash -c "
            set -e
            $install
            useradd -m tester 2>/dev/null || true
            cp /smoke_test.py /tmp/smoke_test.py && chmod 644 /tmp/smoke_test.py
            cd /tmp && runuser -u tester -- /usr/bin/python3 /tmp/smoke_test.py" 2>&1)"
    rc=$?
    printf '%s\n' "$out" | grep -E '^(FAIL|[0-9]+/[0-9]+ passed)|[Ee]rror' | grep -v '^PASS' || true
    if [ $rc -ne 0 ]; then
        fail=1
        printf '%s\n' "$out" | grep -E 'passed' >/dev/null || printf '%s\n' "$out" | tail -15
    fi
done
exit $fail
