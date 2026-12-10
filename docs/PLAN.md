# Plan — Sound editor effects (Level L2)

## Goal

Make the non-destructive sound editor do more than trim/fades/gain/normalize:
- pitch;
- speed;
- reverse;
- one effect at a time with an intensity slider.

Everything stays non-destructive. The original file is never touched; the edits are applied when
the sound is decoded, previewed and exported (`audio_engine.py`, ffmpeg chain).

Out of scope:
- equalizer (declined);
- several effects at once;
- automation over time;
- effects on the live mic;
- presets saved by the user.

"Works" means:
- the user hears the edited sound in the preview, in playback (headphones and mic) and in the
  exported file;
- it survives a restart;
- the editor stays as responsive as today.

## Decisions

- **D1 — Pitch and speed.** Use ffmpeg `rubberband` (pitch and tempo independent, good quality).
  It is present in the ffmpeg of all four packaged distributions (Ubuntu 24.04, Debian 13,
  Fedora 43, Arch), checked 2026-11-30.
  - Fallback when a build lacks it: `asetrate`+`aresample`+`atempo`, which is lower quality but
    core.
  - Detected once per process with `ffmpeg -filters`.
- **D2 — Effects.** One effect slot with an intensity of 0–100 %. It is applied as a wet/dry mix
  (`asplit` … `amix`) inside the existing `-af` chain; branches inside `-af` were checked to work.
  Effects:
  - echo/reverb (`aecho`);
  - telephone/radio (`highpass`+`lowpass`+light `acrusher`);
  - bass boost (`bass`);
  - robot (`afftfilt`, phase zeroed);
  - distortion (`acrusher`).
- **D3 — Chain order.** trim (on the original timeline) → reverse → pitch/speed → resample/format
  → effect → volume (normalize·gain) → limiter → fades. Fades are measured on the result.
- **D4 — Timeline.** The waveform and trim handles stay on the original file. The result length is
  trimmed / speed. A click on the waveform maps the original position to the result: through
  speed, and mirrored when reversed. The result length is shown next to the original length.
- **D5 — Data model.** New edit fields on `Sound`:
  - `pitch_semitones` (float, −12…+12, step 0.5);
  - `speed` (0.5…2.0);
  - `reverse` (bool);
  - `effect` (`""` | `echo` | `telephone` | `bass` | `robot` | `distortion`);
  - `effect_amount` (0–100).

  The defaults mean "no edit". An effect counts only with both a name and an amount > 0
  (`effective_edits`): the editor may keep the chosen effect at 0 %. Older versions keep the
  unknown keys (forward compatibility is already in `config.py`). Unknown values of known keys
  (an effect a newer version adds, an out-of-range pitch) are reset or clamped on load: accepted.
- **D6 — UI.** Two tabs under the waveform:
  - **Base:** Trim, Fades and Volume, unchanged.
  - **Effects:** Pitch (with Reverse), Speed, and Effect (combo + intensity).

  Each control has its own reset to the neutral value.

## Requirements

- **R1** — Pitch ±12 semitones keeps the length. Check: a 440 Hz tone at +12 has its peak at
  880 Hz, with the same duration ±2 %. The fallback (only when ffmpeg lacks rubberband) gets
  ±80 ms, because each `atempo` stage drops its lookahead at the end.
- **R2** — Speed 0.5×–2× keeps the pitch. Check: duration = trimmed / speed ±2 %, and the 440 Hz
  peak is unchanged.
- **R3** — Reverse plays the sound backwards. Check: an asymmetric test signal (a rising sweep)
  comes out falling.
- **R4** — Each effect at 0 % equals no effect, and at 100 % audibly changes the sound. Check: RMS
  difference is 0 at 0 %, and larger than a threshold at 100 %, for every effect. Nothing clips
  (limiter). The echo rings out for 0.42 s after the end, and the engine knows it in advance.
- **R5** — The edits are stored, validated (out-of-range, NaN and wrong types are clamped or
  defaulted) and survive restarts. A config written by 0.2.x loads unchanged.
- **R6** — Preview, playback (headphones + mic) and export use the same chain. Check: an engine
  test compares preview PCM with decode PCM, and export with decode.
- **R7** — Editor UI: Effects tab, controls, resets, result length, click-to-listen mapping,
  unsaved-changes prompt, keyboard use. Check: offscreen UI tests.
- **R8** — The list view duration and the "edited" marker reflect speed, reverse and effects.
- **R9** — No regression. Check: `tests/run_all.sh` all green (with PoundSad closed), the package
  smoke test on the container matrix, and Nagare CI green.

## Steps

### Step 1 · Engine and data model — status: done (confirmed by the user 2026-11-30)

- **Covers:** R1–R6. **Depends on:** —. **Risk:** sensitive (the audio path of every sound).
- **Work:**
  - `config.py` fields and validation;
  - `audio_engine.py` chain (D1–D3), with expected-length handling for the two-pass decode and
    fades on the result;
  - rubberband detection with fallback;
  - tests in `tests/test_engine_fx.py` (new) and `tests/test_config_edits.py`, measured on real
    decoded PCM. Preview, playback and export share `_EditedDecodeJob`.
- **Also:** a project `CLAUDE.md` (level L2, verify command, test rules).
- **Done when:**
  - [x] R1–R6 checks green (`test_engine_fx.py` 57/57, `test_config_edits.py` 72/72);
  - [x] `tests/run_all.sh` green (full, with PoundSad closed; Nagare integration 18/18);
  - [x] clean-context review approved (minor notes fixed or documented);
  - [x] the user has listened to a few edited sounds (13 exported variants: "they sound good").

### Step 2 · Editor UI — status: done (confirmed by the user 2026-11-30)

- **Covers:** R7, R8. **Depends on:** Step 1. **Risk:** normal.
- **Work:**
  - tabs in `ui/editor.py`;
  - Effects controls with resets and the result length;
  - the preview position mapping (D4). The engine reports the preview position as
    trim start + offset in the result, which matches neither timeline once speed or reverse is
    set: map it in the editor (or report result-relative positions);
  - the duration and edited marker in `sound_views.py`;
  - Italian catalog;
  - offscreen tests in `tests/test_editor_ui.py`;
  - updated screenshot.
- **Done when:**
  - [x] UI tests green (`test_editor_ui.py` 147/147, full `run_all.sh` green incl. Nagare 18/18);
  - [x] review approved (round 1: 3 important issues fixed with regression tests, round 2: 1 more fixed);
  - [x] the user has tried it on the real desktop ("funziona tutto").

### Step 3 · Docs, packaging, release prep — status: done; released as v0.3.0 (2026-11-30)

- **Covers:** R9. **Depends on:** Step 2.
- **Work:**
  - look at `test_hotkeys_watchdog.py` "actions changed: old watchdog killed, new one spawned":
    failed once in ~8 runs on 2026-11-30 (timing; the hotkeys code was not touched). Not
    reproduced in 20 standalone runs: the check now reports which condition failed;
  - README (EN/IT) and ARCHITECTURE;
  - the package smoke test checks the ffmpeg filters;
  - full suite plus the container matrix;
  - a CHANGELOG entry.
- **Release:** only on the user's explicit "pubblica".
- **Done when:**
  - [x] all checks green (run_all.sh full incl. Nagare 18/18; packages: 6/6 container systems,
        with the new ffmpeg-filter and effects checks);
  - [x] review approved (minor doc/changelog notes fixed);
  - [x] the user has confirmed.
- **Release (on "pubblica"):** bump to 0.3.0, date the CHANGELOG section, rebuild and retest the
  packages, commit, tag v0.3.0, GitHub release with the 4 packages + SHA256SUMS.

---

# Contributed: Windows and macOS port (experimental)

Not a planned step: PR #3 by ilkebabbaro (branch `port-windows-macos`, from v0.3.0), merged into
`main` on 2026-11-30 (merge commit `f33f23f`). The details are in the PR, the CHANGELOG
(`[Unreleased]`), `docs/ARCHITECTURE.md` and `packaging/desktop/README.md`.

- **What it adds:**
  - `platform_support.py` (OS paths, bundled ffmpeg, launch command);
  - `device_router.py` (sounds into a user-installed virtual cable, the real mic mixed in, no driver);
  - `hotkeys_native.py` (RegisterHotKey / Carbon);
  - the import transport on Windows (per-user named pipe) and macOS (`$TMPDIR`, `getpeereid`);
  - Windows installer (Inno Setup) and macOS DMG (`packaging/desktop/`);
  - CI: `tests.yml` (Linux offscreen + native backends on Windows/macOS), `desktop.yml`
    (installers, attached to `v*` releases), Dependabot.
- **Linux:** behaviour unchanged; the import protocol on Linux is identical.

## CI changes after the merge (2026-11-30)

- **PR #4** (Dependabot, merge `de4a432`): `nagare.yml` moves to `actions/checkout@v7` and
  `actions/setup-python@v7`, the versions the port's workflows already use. Its triggers have no
  `pull_request_target`/`workflow_run`, so checkout v7's new restriction does not apply.
- **macOS arm64 runners:** GitHub often has none free and cancels the job before any step runs
  ("not acquired by Runner"), which made the Tests run fail on 3 pushes out of 3.
  - `continue-on-error` on that job (`628006b`) did not help: a job cancelled for lack of a runner
    still fails the run.
  - Fix (`5d1578b`): the macOS arm64 native tests moved to `.github/workflows/macos-arm64.yml`,
    weekly (Mondays 06:17 UTC) and on demand (workflow_dispatch). `tests.yml` keeps Linux,
    Windows x64 and macOS x86_64 on every push and PR. The steps are copied from `tests.yml`'s
    native job: keep the two in sync.
  - When the weekly run is cancelled that way, re-run it (Actions → macOS arm64 tests).
  - Checked: on `5d1578b` Tests, Nagare integration and a manual macOS arm64 run are all green.
- **Not changed:** `desktop.yml` still builds the macOS arm64 DMG on every `v*` tag. A missing
  arm64 runner there blocks the release job: re-run the cancelled job before the release is final.

## Review of `hotkeys_native.py` and `device_router.py` (2026-11-30)

Two clean-context reviews (one per module), then a review of the fixes in two rounds (round 2: no
issues). All findings verified in the code and fixed, each with tests on fakes
(`test_platform_port.py` +18, `test_hotkeys_native.py` +8):

- `device_router.py`, passthrough (real mic mixed into the cable):
  - **important:** a stream that died without the device list changing (driver or audio service
    reset, sleep/resume, exclusive mode, format change) went unnoticed while the UI still said
    the voice was mixed in. Now the streams' errors are watched, plus 3 s without audio from the
    microphone; a dead or failed run is restarted every time (2 s, doubling up to 60 s; reset by
    a 30 s run or a new choice), and the error is shown once per episode;
  - a late failure of a replaced start left the mic going into the cable after "don't mix": every
    start now has a generation number and stale reports are ignored;
  - shutdown: the worker stops and ends its thread itself; a stuck thread is kept alive
    (`_STUCK_THREADS`, as in `audio_engine.py`) instead of aborting the process;
  - the cable's recording-side name was wrong for "Hi-Fi Cable Input", "CABLE-A Input" and other
    spellings (case-sensitive replace);
  - doc: a full cable drops new audio (not the oldest); unused `MAX_QUEUE_MS` removed.
- `hotkeys_native.py`: a key that timed out (the Windows hotkey thread didn't answer in 1 s) was
  stored as refused and never retried. Now it is retried by a timer (2 s to 60 s); after one
  timeout the rest of that sync doesn't wait on the thread again, and Library changes don't
  re-send those keys while the retry is pending (each wait blocked the GUI). "Backend gone"
  stays a verdict.
- Checked: `tests/run_all.sh` 22/22 with PoundSad closed, incl. Nagare integration 18/18 (v1.2.0).

## Review of the installer files (2026-12-01)

Review of `packaging/desktop/` (Inno Setup script, DMG script, `build.py`, requirements,
`desktop.yml`): seven minor findings, six fixed in `0dc9a71` after a clean-context review of the
fixes (it caught one bug, fixed before the commit):

- Windows installer, start at login: an upgrade turned it back on after the user had switched
  it off in the app. The checkbox now shows the current setting and unchecking it removes the
  `Run` value. Silent installs follow `/TASKS` (also for the `soundpad://` handler: the page
  presets ran in silent mode too and overrode it);
- Windows installer, closing PoundSad: it asks the app to quit (`--quit`) and, if it is still
  open after 10 s (an unsaved-changes question), asks the user to answer and Retry or Cancel.
  Only a silent install or uninstall ends it;
- macOS: every bundled Mach-O file is signed, ffmpeg included, without entitlements;
- `build.py`: the smoke test expects a bundled ffmpeg exactly when the build bundled one;
- build dependencies: `requirements.in` (direct pins) → `requirements.txt` (universal lock with
  hashes, `uv pip compile --universal --generate-hashes`);
- `desktop.yml`: `softprops/action-gh-release` pinned to a commit; the macOS signing keychain and
  keys are deleted right after the build.
- Checked: `desktop.yml` on the work branch (Windows x64, macOS arm64 and x86_64: build, silent
  install with `/TASKS=startatlogin,urlhandler`, smoke test) and CI on `main` after the merge
  (Tests, Nagare, Dependabot) all green.

The seventh finding: the macOS ffmpeg is GPL-3.0 and only a link to upstream pointed to its
source. Decision (user, 2026-12-01): attach the complete source to every release.
- `packaging/desktop/ffmpeg_sources.py` builds `ffmpeg-9.1-macos-sources.tar` (about 300 MB,
  reproducible): FFmpeg 9.1, the 32 libraries linked into it (the build server's
  `versions.txt`, kept in `packaging/desktop/ffmpeg-macos/`, plus libogg), Martin Riedl's build
  scripts at commit `78d7b7d`, rav1e's Rust crates (`cargo vendor --locked`), README and
  `SHA256SUMS`. Release tarballs are pinned by SHA-256, forge-generated archives by a digest of
  their content (forges may recompress them).
- x264 has no releases and the binary doesn't record its commit: pinned to x264's master head
  at the build date, `0480cb05` (unchanged from 2025-09-10 until after the builds).
- `desktop.yml`: a Linux job builds the archive on every run; the release job needs it and
  attaches it. The app's `THIRD_PARTY.txt` links `releases/download/v<version>/<archive>`.
- Tests: `tests/test_ffmpeg_sources.py` (offline; pins vs the version lists, digests, mirrors,
  a reproducible archive), in `run_all.sh` and the Linux CI job.

## Status — merged; not released

- **Verified:**
  - [x] PR CI green on Linux, Windows x64, macOS arm64, macOS x86_64, and Nagare (v1.2.0, main);
  - [x] CI on `main` after the CI changes (`5d1578b`): all green, incl. a manual macOS arm64 run;
  - [x] `tests/run_all.sh` on `main` after the merge, PoundSad closed: 22/22 scripts green, incl.
        Nagare integration 18/18 against both Nagare v1.2.0 and main (2026-11-30);
  - [x] review before merge limited to workflows, import protocol, config and docs;
        `hotkeys_native.py` and `device_router.py`, then the installer files, reviewed
        afterwards (sections above).
- **Open:**
  - [ ] on real Windows/macOS hardware (CI runners have no sound card):
    - sounds reaching a virtual cable;
    - the real mic mixed into the cable;
    - the passthrough restarting by itself after sleep/resume or a driver reset, and the 3 s
      no-audio threshold giving no false alarms;
    - a physical hotkey press;
    - Windows installer: an upgrade over an installed PoundSad (start-at-login checkbox) and
      the unsaved-changes path when it closes the app;
  - [x] the first `desktop.yml` run of the ffmpeg source archive: green (then 329 MB for the
        GPL builds; with our own ffmpeg 27.5 MB, `ffmpeg-9.1-sources.tar`);
  - [ ] keep each release's source archive as long as its .dmg files are downloadable;
  - [x] the Windows ffmpeg (LGPL-3.0) has the same source obligation and only links upstream
        (BtbN's changing build scripts). Decided 2026-12-01: our own minimal ffmpeg, see
        "Own minimal LGPL ffmpeg" below (done, on `main` since 2026-12-07: one small source
        archive for every target);
  - [ ] Nagare's copy of `import_client.py` to be updated once the port is released: announce it
        on github.com/ilkebabbaro/nagare;
  - [ ] release v0.4.0, only on the user's explicit "pubblica" (the `v*` tag also builds and
        attaches the Windows/macOS installers and `ffmpeg-9.1-sources.tar`):
    - [x] prepared locally 2026-12-10, uncommitted: version 0.4.0 (pyproject, `__init__`,
          IMPORT_PROTOCOL example), CHANGELOG section dated 2026-12-10 (redate on release day);
    - [x] `tests/run_all.sh` 22/22 scripts (Nagare skipped; green in CI); Linux packages 0.4.0
          rebuilt and retested: 6/6 container systems green (2026-12-10);
    - [x] desktop.yml's release job now rewrites SHA256SUMS over every file of the release
          (user's choice 2026-12-10, instead of updating it by hand);
    - [ ] on "pubblica": commit, tag v0.4.0, push; right away the GitHub release with the 4
          Linux packages and bilingual notes; desktop.yml adds the installers, the ffmpeg
          sources and SHA256SUMS (check it lists all 8 files).

# Own minimal LGPL ffmpeg for Windows and macOS (size L)

## Goal
The installers bundle third-party ffmpeg builds: BtbN win64-lgpl (63 libraries, ~90 sources
pinned by git commit on 11 hosts, Rust, the mingw toolchain) and Martin Riedl's GPL macOS build
(the 329 MB source archive). Their complete corresponding source is large and fragile to
collect. PoundSad needs far less: build ffmpeg ourselves in CI from a handful of release
tarballs, so the binary is LGPL-3.0 on every OS and its complete source is a small archive.
Decision (user, 2026-12-01): option 1 of three (vs replicating BtbN's sources, or deferring),
for both Windows and macOS. Linux keeps using the distribution's ffmpeg (unchanged).

## What the app needs from ffmpeg (from `soundboard/`)
- Input: the audio of every `config.SUPPORTED_MEDIA_EXTS` file (audio and video containers,
  always `-vn -sn -dn`): all native demuxers, audio decoders and parsers. No video decoders.
- Filters (`audio_engine.py`, `waveform.py`): the native audio filters; `rubberband` stays off
  (GPL), the app already falls back when `-filters` doesn't list it.
- Export: libmp3lame, libvorbis, libopus, flac, aac, pcm_s16le; muxers mp3, ogg, opus, wav,
  flac, ipod; plus s16le in/out on pipes. Protocols: file and pipe only (downloads are Python).

## Decisions
- D1 Sources: FFmpeg 9.1, LAME 3.101, libogg 1.3.6, libvorbis 1.3.7, Opus 1.6.1, zlib 1.4
  release tarballs, pinned by SHA-256 (checked 2026-12-01 against the upstream GPG signatures
  of FFmpeg, zlib and libvorbis, xiph's SHA256SUMS, SourceForge's SHA-1 of LAME); built static,
  `--disable-autodetect`, nothing else linked but the OS libraries. LAME 4.0 (2026-11-06) is too
  new: 3.101 is the last of the stable series.
- D2 Configure profile: `--disable-everything`, then enable all demuxers, audio decoders,
  parsers and audio filters, the export encoders/muxers above, file/pipe protocols; only the
  `ffmpeg` program. Licence stays LGPL (no `--enable-gpl`/`nonfree`).
- D3 Windows: cross-compiled on Ubuntu with mingw-w64, `--enable-w32threads` (no winpthreads),
  static libgcc. macOS: native clang on the arm64 and x86_64 runners, minimum macOS 14 (the app's).
- D4 One script, `packaging/desktop/build_ffmpeg.py` (targets win-x64, macos-arm64,
  macos-x64, linux for tests), reusing the download/pin code of `fetch_ffmpeg.py`.
- D5 CI builds it once per pin change (actions/cache keyed on the script); installers and the
  native test jobs use that build instead of downloading BtbN/Riedl.
- D6 Source archive: `ffmpeg-<ver>-sources.tar`, one for all targets: the 5 tarballs, the build
  script, README (how to rebuild, toolchain versions) and SHA256SUMS. Attached to every release.

## Requirements
- R1 The built ffmpeg decodes every supported extension (fixtures made by the system ffmpeg),
  runs every filter chain the app builds, and exports every format: a test checks it.
- R2 `ffmpeg -version` shows no `--enable-gpl`/`--enable-nonfree`; Windows `ffmpeg.exe` imports
  only Windows system DLLs, macOS `ffmpeg` only `/usr/lib` and `/System` (checked in CI).
- R3 Installers bundle it with LGPL texts and a THIRD_PARTY.txt linking the source archive.
- R4 The source archive is reproducible and rebuilds the same configuration (README steps).
- R5 Existing CI (Tests, desktop.yml, Nagare) stays green.

## Steps
### Step 1 · Build script and local verification — status: done (confirmed by the user 2026-12-06)
`build_ffmpeg.py` with pins and the profile; linux target built locally in podman, mingw
cross-build in podman; `tests/test_ffmpeg_build.py` (R1, R2; skips without a built ffmpeg) run
against the local build.
- Done: `packaging/desktop/build_ffmpeg.py`, `tests/test_ffmpeg_build.py` (in `run_all.sh`),
  `tests/media/` (25 samples of 0.5 s, one per supported format, made by `make_media.sh`:
  committed because the Windows/macOS jobs have no other ffmpeg).
- Checked in podman (Fedora 43, GCC 15, MinGW GCC 15): linux build (11.5 MB) 109/109, all
  pipelines of the app; win-x64 build (11.8 MB, imports bcrypt, KERNEL32, msvcrt, SHELL32
  only) 44/44, static checks (it doesn't run here; wine hung in a headless container).
- Build fixes found on the way: LAME 3.101 needs `-Wno-error=incompatible-pointer-types` with
  GCC 14+; autoconf must use the plain `pkg-config` (Fedora's MinGW wrapper hides our prefix);
  the s16le muxer is `pcm_s16le` in configure (the test caught it: no PCM on the pipe).
- Dropped by configure, unused by the app's formats: the external filters (rubberband…), `ahx`
  and 8 rare ADPCM decoders FFmpeg builds only with `--enable-gpl`.
- Clean-context review: approved, minor findings; fixed: environment isolation, Opus hardening
  off on MinGW, zlib from its GitHub release first, CPU/minimum-macOS/delay-import checks, the
  waveform and playback argument lists tested. For step 2: keep the build log on failure (CI
  passes `--work`, uploads `build.log`); the macOS targets are untried until CI. For step 3:
  THIRD_PARTY must name the statically linked toolchain runtime (libgcc, mingw-w64 CRT).
  Not done: byte-identical binaries (the work path is in the configure line; R4 asks for the
  same configuration, not the same bytes).
### Step 2 · CI and installers — status: done (confirmed by the user 2026-12-06)
`desktop.yml` and `tests.yml` build and use our ffmpeg; `fetch_ffmpeg.py` loses the BtbN/Riedl
pins; `ffmpeg_sources.py` makes the small archive; versions files and cargo vendoring removed.
Checked by a work-branch run (installers, native tests on Windows/macOS with our ffmpeg).
- Done (local):
  - `build_ffmpeg.py` is self-contained (the download helpers moved in): the source archive
    ships it alone, and it finds the tarballs in `upstream/` (`--cache upstream`). A build also
    gets `LICENSE-<library>.txt` from each tarball (the BSD licences ask for them in binary
    copies) and the script's SHA-256 in BUILDINFO; `check_build()` refuses a build of other pins
    or another script version, a GPL one, foreign libraries, missing licence texts.
  - `fetch_ffmpeg.py` -> `ffmpeg_bundle.py`: no pins; turns a checked build into the installer's
    `ffmpeg/` folder (program, BUILDINFO, LICENSE-*, GPL/LGPL texts, THIRD_PARTY.txt linking
    `ffmpeg-9.1-sources.tar` of the release). `build.py --ffmpeg-build DIR` (CI: the artifact);
    without it macOS builds ffmpeg itself, Windows asks for one (cross-built on Linux).
  - `ffmpeg_sources.py`: `ffmpeg-9.1-sources.tar` (6 tarballs, `build_ffmpeg.py`,
    `BUILDINFO-<target>.txt` of the release builds, README with rebuild steps, SHA256SUMS),
    reproducible. `ffmpeg-macos/`, cargo vendoring and the BtbN/Riedl pins are gone.
  - New reusable `ffmpeg.yml`: builds a target (win-x64 on ubuntu-24.04 with mingw-w64, macOS
    natively), cached on `build_ffmpeg.py` + `ffmpeg.yml`; runs `test_ffmpeg_build.py` on it
    (macOS: every pipeline); uploads `ffmpeg-build-<target>` (log as `ffmpeg-log-<target>` on
    failure). `desktop.yml` (build + sources jobs), `tests.yml` and `macos-arm64.yml` (native
    jobs, now also running `test_ffmpeg_build.py`: the Windows pipelines run for the first time)
    use it.
  - Tests: `test_ffmpeg_sources.py` rewritten (archive + bundle, offline); `test_ffmpeg_build.py`
    gained `check_build` and download checks; Linux CI runs it offline.
- Checked locally (2026-12-06), in ubuntu:24.04 with CI's packages (MinGW GCC 13): win-x64 build
  11.4 MB, `test_ffmpeg_build` 62/62 on it; bundle and `THIRD_PARTY.txt`; source archive 27.5 MB
  (was 329 MB), byte-identical on a second run, SHA256SUMS valid; R4: rebuilt from the archive
  alone with no network (`--cache upstream`) -> same configure line, sources, compiler, size.
  Found on the way: a cross build also needs a native gcc (configure's helper tools); the
  runner has one, `ffmpeg.yml` now installs it explicitly.
- Work branch `own-ffmpeg` (2026-12-06), all green:
  - Desktop installers: the three ffmpeg builds (macOS for the first time: arm64 and x86_64
    built natively, 127/127 pipelines each), the three installers with their smoke tests (the
    bundled ffmpeg answers `ffmpeg version 9.1-poundsad`), the sources job (`ffmpeg-sources`,
    27 MB, with the three BUILDINFO files).
  - Tests: Linux, and the native jobs with our ffmpeg (from the cache): Windows x64 and macOS
    x86_64 run every pipeline of the app with it, 127/127 each. Nagare integration (manual run
    on the branch): both jobs green.
  - First run failed in the native jobs: `tests/_util.make_tone` used ffmpeg's lavfi device,
    which our build lacks. It now writes the tone with the standard library and only converts
    it with ffmpeg (full local suite green, 22/22 scripts).
  - Installers: about 44 MB (Windows), 46/51 MB (macOS arm64/x86_64); the ffmpeg in them is
    11 MB instead of 67-132 MB.
### Step 3 · Docs and review — status: done (2026-12-07)
`packaging/desktop/README.md`, CHANGELOG, THIRD_PARTY texts; clean-context review of the whole
diff; fixes; CI green.
- Done (local, 2026-12-06):
  - `packaging/desktop/README.md` (files, building, CI, contents, "ffmpeg and licenses", pins),
    CHANGELOG (Unreleased), docstrings: no BtbN/Riedl left.
  - THIRD_PARTY: Windows bundles `licenses/COPYING.MinGW-w64-runtime.txt` (mingw-w64 v11.0.1,
    pinned by SHA-256) and names the MinGW runtime and libgcc (GCC Runtime Library Exception);
    macOS names compiler-rt (Apache-2.0 with LLVM exceptions).
  - Clean-context review (opus): no correctness or licence findings in the YAML/Python beyond:
    the MinGW text not yet in git (now added); local macOS fallback build in a path with spaces
    (work tree now in the temp folder, `build()` refuses spaces); wrong artifact name in an
    error; THIRD_PARTY linking a non-existent release in branch builds (now only on tags,
    `GITHUB_REF_TYPE`); a posix-thread MinGW could link winpthreads unseen (the build now needs
    the win32 thread model, recorded in BUILDINFO); single-URL FFmpeg/LAME and retried 404s (a
    4xx goes to the next mirror; Debian's `ffmpeg_9.1.orig.tar.xz` and SourceForge's master
    host added, both checked byte-identical).
  - Tests: `test_ffmpeg_build` 60/60, `test_ffmpeg_sources` 26/26 offline.
- Committed ec8ee4a, pushed to `own-ffmpeg` (2026-12-06): CI all green, every ffmpeg rebuilt
  (checks 66/66 win-x64, 131/131 per macOS), installers' smoke tests use "9.1-poundsad",
  `ffmpeg-9.1-sources.tar` 27.5 MB with the three BUILDINFO.
- Merged into main (fast-forward) and pushed on 2026-12-07, with the user's OK. Step 3 done.
