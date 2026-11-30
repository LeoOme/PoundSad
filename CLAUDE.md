# PoundSad
Level: L2 (public repo; Nagare depends on its import protocol) | Purpose: Linux soundboard that plays
into the real mic (PipeWire, no virtual mic); Windows/macOS builds play into a virtual cable (experimental)
| Stack: Python 3.10+, PySide6 6.12, ffmpeg, PipeWire, KDE (Linux) · RegisterHotKey/Carbon (Windows/macOS)

## Commands
- Verify: `tests/run_all.sh` (quit PoundSad first, or the audio/PipeWire/KDE tests SKIP;
  `NAGARE_DIR=<nagare checkout>` for the Nagare integration test)
- Run: `python3 -m soundboard` · Packages: `packaging/build.sh` then `packaging/test.sh` (podman)
- Windows/macOS: only CI can run them (`.github/workflows/tests.yml` native jobs, macOS arm64
  weekly in `macos-arm64.yml`, `tests/test_native_backends.py`; installers: `desktop.yml`,
  `packaging/desktop/README.md`)

## Where
- Current plan and status: docs/PLAN.md (read only the current step) · Architecture: docs/ARCHITECTURE.md
- Import protocol (public contract, used by Nagare): docs/IMPORT_PROTOCOL.md

## Project rules
- Internal ids stay: package `soundboard`, `~/.config/soundboard`, KGlobalAccel component "soundboard",
  sink `soundboard_inject`, `soundboard.desktop` (user data and Nagare's detection depend on them).
- Never run audio/PipeWire/KDE tests while the user's PoundSad is open; new tests must auto-skip or
  use fakes (fake mic `sbtest_mic`, null sinks `sbtest_*`, private `$XDG_RUNTIME_DIR`).
- `tests/test_nagare_integration.py` (path, name, NAGARE_DIR, exit 0/1/2) is a stable interface run by
  Nagare's CI: announce changes on github.com/ilkebabbaro/nagare first.
- Edits are non-destructive: the source file is never written; every edit goes through the ffmpeg chain
  in audio_engine.py (decode = preview = export).
- New UI strings: English source + Italian in soundboard/locales/it/*.json (test_i18n checks).
- OS differences live in `platform_support.py` (paths, ffmpeg_exe, no_window_kwargs) and the per-OS
  modules (pipewire_router/device_router, hotkeys/hotkeys_native); run ffmpeg via `ffmpeg_exe()`.
- Git identity is repo-local (GitHub noreply email). Commit only when asked; push/release only on an
  explicit "push"/"pubblica".
