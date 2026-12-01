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
  - [ ] the first `desktop.yml` run of the ffmpeg source archive (real downloads, cargo
        vendor) on a work branch;
  - [ ] keep each release's source archive as long as its .dmg files are downloadable;
  - [ ] the Windows ffmpeg (LGPL-3.0) has the same source obligation and only links upstream
        (BtbN's changing build scripts): no archive yet, to decide (review 2026-12-01);
  - [ ] Nagare's copy of `import_client.py` to be updated once the port is released: announce it
        on github.com/ilkebabbaro/nagare;
  - [ ] release: version bump and dated CHANGELOG section, only on the user's explicit
        "pubblica". A `v*` tag now also builds and attaches the Windows/macOS installers.
