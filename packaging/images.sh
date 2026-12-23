# Container images used to build and to test the packages (sourced by build.sh and test.sh).
declare -A BUILD_IMAGE=(
    [ubuntu]=docker.io/library/ubuntu:24.04
    [debian]=docker.io/library/debian:13
    [fedora]=registry.fedoraproject.org/fedora:43
    [arch]=docker.io/library/archlinux:latest
    [appimage]=registry.fedoraproject.org/fedora:43     # only packs: any distribution would do
)
# Clean systems each package is installed on by test.sh: "<package kind> <image>".
TEST_MATRIX=(
    "deb:ubuntu24.04 docker.io/library/ubuntu:24.04"
    "deb:ubuntu24.04 docker.io/library/ubuntu:26.04"
    "deb:debian13 docker.io/library/debian:13"
    "rpm registry.fedoraproject.org/fedora:43"
    "rpm registry.fedoraproject.org/fedora:latest"
    "arch docker.io/library/archlinux:latest"
    "appimage quay.io/fedora/fedora-kinoite:43"     # a real Atomic system, nothing added (7 GB)
)
