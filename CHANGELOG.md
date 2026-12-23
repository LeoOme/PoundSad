# Changelog

All notable changes to PoundSad. The format follows [Keep a Changelog](https://keepachangelog.com/),
and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.5.1] — 2026-12-23

### Added

- **AppImage** for Fedora Atomic, Bazzite and other immutable systems
  (`PoundSad-<version>-x86_64.AppImage`): nothing to install, no reboot. It bundles PySide6 and
  uses the system's Python, ffmpeg and PipeWire tools. One built from the 0.5.0 code was added to
  the 0.5.0 release on 2026-12-23.

### Changed

- The documentation no longer suggests layering the `.rpm` with `rpm-ostree` on those systems.

### Fixed

- The Linux packages now include the license texts of the bundled Qt, PySide6 and FFmpeg libraries
  (LGPL 3.0, GPL 3.0, LGPL 2.1), with a list of the components and their sources.
- Linux: *Start at login* repairs its entry when PoundSad is started from a new place and the
  program the entry names no longer exists (e.g. a moved AppImage).
- AppImage: restarting PoundSad from the app no longer leaves the previous copy mounted.

## [0.5.0] — 2026-12-23

### Added

- **Pause/Resume.** A toolbar button, a tray menu entry and a global shortcut (Settings →
  Shortcuts; one key toggles) pause the sounds that are playing exactly where they are, and resume
  them from there. *Stop all* still stops them for good. A sound started while others are paused
  plays normally; the editor preview is not paused. Paused sounds show a pause mark on their
  tile. When nothing is playing, the same button, tray entry and shortcut play the last sound
  again.
- **Timeline.** A slim bar above the board shows where the selected sound is; click or drag it to
  move back and forth, on the microphone too. Only the selected sound moves, whatever else is
  playing; it also works while the sound is paused or looping. The bar is off while the selected
  sound isn't playing.
- **myinstants.com import.** The *Add to Wave Link* button on a myinstants.com sound page opens a
  `wavelink://` link, which PoundSad now handles like the `soundpad://` links: the sound is
  downloaded and added under the name shown on the page. On Linux, `install.sh` and the packages
  register the link; on Windows and macOS (where it belongs to Elgato's Wave Link) drag the button
  into the window.

### Fixed

- **Others could stop hearing the sounds properly until PoundSad was restarted (Linux).** Failed
  attempts to connect a channel to a recording app were counted for the whole session, and after
  three that channel was never connected again, even if it had worked in between. The count now
  starts over when the connection succeeds or the app closes its recording, and PoundSad keeps
  retrying every 10 seconds.

## [0.4.0] — 2026-12-10

### Added

- **Windows and macOS (experimental).** An installer for Windows 10/11 x64 (Inno Setup, per-user,
  no admin rights) and disk images for macOS (Apple silicon and Intel). They bundle Python, Qt and
  ffmpeg, and install no driver.
  - Microphone: the sounds go into a virtual audio cable that the user installs (VB-CABLE,
    Voicemeeter, BlackHole, Loopback; found automatically), and the real microphone can be mixed
    into the cable (*Your voice*). Windows and macOS have no equivalent of PipeWire's links.
    If the microphone or the cable stops working (sleep and resume, a driver reset, another app
    taking the device), the voice is restarted by itself, and the error is shown once.
  - Global shortcuts with the system API (`RegisterHotKey`, Carbon hot keys); a key held by
    another app is reported, never taken. A key the system didn't register in time is retried by
    itself.
  - Start at login (`Run` registry value, LaunchAgent), `soundpad://` links, files dropped on the
    Dock icon, the import socket for Nagare (a per-user named pipe on Windows).
  - Pitch and speed use `asetrate`+`atempo` there: the bundled ffmpeg builds have no rubberband.
  - Installers: on an upgrade the Windows installer keeps the start-at-login setting, and asks a
    running PoundSad to quit instead of ending it (it waits for an unsaved-changes question).
    The macOS app signs its bundled ffmpeg too.
  - The bundled ffmpeg is PoundSad's own build: FFmpeg 9.1 with only what the app uses, about
    11 MB, LGPL-3.0 on Windows and macOS. Every release carries its complete source code
    (`ffmpeg-9.1-sources.tar`, about 27 MB: the release tarballs of FFmpeg and its libraries, and
    the build script), and the app's `ffmpeg/THIRD_PARTY.txt` links it.
- `--quit` asks a running PoundSad to quit normally (the Windows installer uses it).
- CI: the test suite on Ubuntu, plus the real system backends on Windows and macOS Intel
  (`.github/workflows/tests.yml`) and, weekly, on macOS Apple silicon
  (`.github/workflows/macos-arm64.yml`), with the bundled ffmpeg running every audio pipeline of
  the app; installers built and tested on every `v*` tag (`.github/workflows/desktop.yml`), which also
  writes the release's `SHA256SUMS` over every file, Linux packages included;
  Dependabot for the workflows' actions.

## [0.3.0] — 2026-11-30

### Added

- **Effects in the audio editor**, in a new *Effects* tab next to *Base* (trim, fades, volume):
  - pitch from −12 to +12 semitones, keeping the speed;
  - speed from 0.5× to 2×, keeping the pitch;
  - reverse;
  - one effect at a time with an intensity: echo, telephone, bass boost, robot, distortion.

  Like every edit, they are non-destructive, and the preview, playback (headphones and mic) and
  export all use them.
- The editor shows the result's length when speed or echo changes it. Clicking the waveform
  previews from that point, also with speed or reverse set.
- The tooltip of the detail panel's *Edited* badge lists pitch, speed, reverse and the effect. The
  list view's duration follows the speed and the echo tail.
- The package smoke test checks that the distribution's ffmpeg has every filter the editor uses.
- CI: the Nagare integration test runs on every push (`.github/workflows/nagare.yml`).

### Changed

- "Restore original" also clears the effects.
- Space in the editor activates the focused button, check box, tab or menu (when reached with Tab).
  Otherwise it plays or stops the preview, as before.

## [0.2.1] — 2026-11-29

### Fixed

- No error notice when an app cancels a file it sent while that file was still waiting in
  PoundSad's queue.

### Added

- `tests/test_nagare_integration.py`: Nagare's real code against PoundSad's import server.

## [0.2.0] — 2026-11-28

### Added

- Packages for Ubuntu 24.04+, Debian 13+, Fedora 43+ (also Fedora Atomic / Bazzite) and Arch
  Linux, with a bundled PySide6 6.12 (`packaging/`).
- A local import socket that lets other apps send files to PoundSad (protocol:
  `docs/IMPORT_PROTOCOL.md`). Used by the Nagare browser extension from 1.1.0.
  `PoundSadClient.abort()` interrupts a send.
- `.weba` files are accepted.

### Fixed

- Many fixes from #1, by @ilkebabbaro:
  - a crash with looping sounds;
  - the internal device can't become the default output;
  - clean quit at logout;
  - a single instance;
  - shortcuts released after a crash;
  - a damaged `config.json` no longer blocks startup.
- The numpad Enter key can be a shortcut again.

## [0.1.0] — 2026-11-28 (untagged)

First version published on GitHub:
- grid and list views, custom icons;
- overlap and stop policies, loops;
- microphone injection without a virtual mic (PipeWire);
- KDE global shortcuts;
- non-destructive audio editor;
- `soundpad://` web import;
- tray and start at login;
- English and Italian.

[Unreleased]: https://github.com/LeoOme/PoundSad/compare/v0.5.1...HEAD
[0.5.1]: https://github.com/LeoOme/PoundSad/releases/tag/v0.5.1
[0.5.0]: https://github.com/LeoOme/PoundSad/releases/tag/v0.5.0
[0.4.0]: https://github.com/LeoOme/PoundSad/releases/tag/v0.4.0
[0.3.0]: https://github.com/LeoOme/PoundSad/releases/tag/v0.3.0
[0.2.1]: https://github.com/LeoOme/PoundSad/releases/tag/v0.2.1
[0.2.0]: https://github.com/LeoOme/PoundSad/releases/tag/v0.2.0
