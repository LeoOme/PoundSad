# Changelog

All notable changes to PoundSad. The format follows [Keep a Changelog](https://keepachangelog.com/),
and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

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

[Unreleased]: https://github.com/LeoOme/PoundSad/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/LeoOme/PoundSad/releases/tag/v0.3.0
[0.2.1]: https://github.com/LeoOme/PoundSad/releases/tag/v0.2.1
[0.2.0]: https://github.com/LeoOme/PoundSad/releases/tag/v0.2.0
