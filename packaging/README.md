# PoundSad packages

Native packages for four Linux distributions, and an AppImage for immutable systems. Each one is built and tested in containers with
podman, so nothing is installed on the build machine and no root is needed.

## Contents

- [Packages](#packages)
- [Installing](#installing)
- [Building](#building)
- [What is inside](#what-is-inside)
- [Dependencies](#dependencies)
- [Testing](#testing)
- [Not covered](#not-covered)

## Packages

| Distribution | File | Tested on |
|---|---|---|
| Ubuntu 24.04 and later | `poundsad_<ver>-1.ubuntu24.04_amd64.deb` | Ubuntu 24.04, Ubuntu 26.04 |
| Debian 13 (trixie) and later | `poundsad_<ver>-1.debian13_amd64.deb` | Debian 13 |
| Fedora 43 and later | `poundsad-<ver>-1.fc43.x86_64.rpm` | Fedora 43, the latest Fedora |
| Arch Linux | `poundsad-<ver>-1-x86_64.pkg.tar.zst` | Arch Linux (rolling) |
| Fedora Atomic, Bazzite, other immutable systems | `PoundSad-<ver>-x86_64.AppImage` | Fedora Kinoite 43, Bazzite 45 |

All of them are x86_64 only.

## Installing

| Distribution | Command |
|---|---|
| Ubuntu / Debian | `sudo apt install ./poundsad_*.deb` |
| Fedora | `sudo dnf install ./poundsad-*.rpm` |
| Fedora Atomic / Bazzite | the AppImage: open it with Gear Lever, or `chmod +x` and run it |
| Arch Linux | `sudo pacman -U poundsad-*.pkg.tar.zst` |

The package manager installs the dependencies from the distribution's repositories.

Don't recommend layering the `.rpm` with `rpm-ostree` on Atomic systems: Bazzite's documentation
calls it a last resort (slower system updates, and a dependency conflict blocks them).

After installing:
- PoundSad appears in the application menu.
- `soundpad://` links (the add buttons on uwupad.me) and `wavelink://` links (the
  "Add to Wave Link" button on myinstants.com) open it. If another app already handles them,
  pick PoundSad as the default with
  `xdg-mime default soundboard.desktop x-scheme-handler/soundpad x-scheme-handler/wavelink`.
- From a terminal, `poundsad` starts the app, and `poundsad-import FILE…` hands files to a
  running PoundSad (see [IMPORT_PROTOCOL.md](../docs/IMPORT_PROTOCOL.md)).

Settings, sounds and shortcuts are the same as with a source install: `~/.config/soundboard`,
`~/Music/soundboard`. Uninstalling the package does not remove them.

## Building

```sh
packaging/build.sh                  # the four packages and the AppImage, into dist/
packaging/build.sh fedora arch      # some of them
NO_STAGE=1 packaging/build.sh ...   # reuse build/stage from the previous run
packaging/test.sh                   # install each one in clean containers and test it
```

Requirements: podman, Python 3 with pip, `ldd`, and network access. The build downloads the
PySide6 wheels from PyPI and the container images from Docker Hub and the Fedora registry.

The build has two steps:

1. **`stage.py`** builds `build/stage`, the tree that every package shares:
   - the app goes to `/usr/lib/poundsad/soundboard`;
   - PySide6 goes to `/usr/lib/poundsad/vendor`;
   - the launchers go to `/usr/bin`;
   - the menu entry, icon, docs and licenses go to `/usr/share`.
2. **`container-build.sh`** runs once for each distribution, inside a container of that
   distribution, and wraps the tree as `.deb`, `.rpm` or `.pkg.tar.zst`. For the AppImage,
   **`appimage/build-in-container.sh`** packs the same tree instead.

Images are listed in `images.sh`: the build images and the test matrix.

## What is inside

**Launcher:** `/usr/bin/poundsad` runs the system `python3` with
`PYTHONPATH=/usr/lib/poundsad:/usr/lib/poundsad/vendor`.
- `-s` ignores the user's own site-packages, so a PySide6 installed with `pip --user` can't mix
  with the bundled one.
- `-P` never imports a `soundboard` folder from the current directory.
- It also sets `POUNDSAD_LAUNCHER=/usr/bin/poundsad`. With it, "Start at login" writes
  `Exec=/usr/bin/poundsad --minimized` (no `Path=`), and a restart after a language change runs
  the launcher again.

**AppImage:** the official type-2 runtime (a fixed release, checked by SHA-256; statically linked,
so FUSE 2 is not needed) followed by a squashfs of the same tree. `appimage/AppRun` replaces the
launcher: it runs the system's `python3` and sets `POUNDSAD_LAUNCHER` to the `.AppImage` file, so
"Start at login" and restarts run that file. Python, `ffmpeg`, `pactl` and the PipeWire tools
come from the system: nothing can declare them as dependencies here, so the test runs on a real
Atomic image with nothing added. `poundsad-import` is not included.

**PySide6 6.12.0** comes from the official PyPI wheels. They are abi3 wheels (one build for
every Python ≥ 3.10) and need glibc ≥ 2.34. PySide6 is bundled because distributions ship
different, often older, versions, and PoundSad is tested with 6.12.

The wheels hold all of Qt, about 670 MB. `stage.py` keeps only what PoundSad uses, which brings
the installed size to about 140 MB:
- the Python modules the app imports (`KEEP_MODULES`; `tests/test_packaging_mode.py` fails if
  the app starts importing another one);
- the plugins it needs: Wayland/X11, images and SVG, TLS for https downloads, FFmpeg for audio;
- the Qt libraries those load, computed with `ldd`.

**Licenses:** PoundSad is MIT. Qt and PySide6 are LGPLv3, bundled unmodified as shared
libraries. `/usr/share/licenses/poundsad/third-party/` has the license texts and a
`THIRD_PARTY.txt` that names every bundled component and its source.

## Dependencies

The library dependencies are not written by hand. In each build container,
`container-build.sh`:
1. runs `ldd` on every bundled library and plugin;
2. takes the system libraries they link to directly (`DT_NEEDED`);
3. finds the package that owns each one (`dpkg -S`, `rpm -qf` or `pacman -Qqo`).

The build stops if a library can't be resolved.

The external tools PoundSad runs are added by name:
- `python3` ≥ 3.11;
- `ffmpeg`;
- PipeWire tools: `pw-dump`, `pw-link`;
- `pactl`;
- `gdbus`;
- coreutils;
- xdg-utils;
- OpenSSL, which Qt loads at run time for https.

Recommended:
- `pipewire-pulse`, because `pactl` needs it for microphone injection;
- `desktop-file-utils`.

Global shortcuts need KDE Plasma (KGlobalAccel), like the source version.

## Testing

`test.sh` takes clean containers and, for each:
1. installs the package with the distribution's package manager;
2. runs [`smoke_test.py`](smoke_test.py) as a normal user.

For the AppImage nothing is installed. A container has no FUSE, so there the runtime extracts
itself; to test the real mount, run it on a desktop, cut off from the session's D-Bus:
`DBUS_SESSION_BUS_ADDRESS=unix:path=/nonexistent POUNDSAD_APPIMAGE=dist/PoundSad-<ver>-x86_64.AppImage
python3 packaging/smoke_test.py`.

The smoke test checks:
- **Files:** the installed files, and that the menu entry is valid (`desktop-file-validate`).
- **Tools:** every external tool is present.
- **Libraries:** `ldd` resolves every bundled library and plugin.
- **Bundled Qt:** TLS works, every icon image format loads, and FFmpeg decodes an mp3.
- **App:** the window builds offscreen and the import socket listens.
- **Launcher:** `/usr/bin/poundsad` starts the app and its import socket answers;
  `poundsad-import` adds a file; SIGTERM quits cleanly; the sound is saved.
- **Packaged mode:** autostart and restart go through the launcher.

Containers have no sound server and no KDE session. Microphone injection and global shortcuts
are covered by the main test suite (`tests/run_all.sh`) on a real desktop.

## Not covered

- **Windows and macOS:** PoundSad depends on PipeWire for microphone injection and on KDE for
  global shortcuts, so a port would be a separate project.
- **Signed repositories:** the packages are plain files, not published to a signed APT/DNF/AUR
  repository.
- **aarch64:** not built.
