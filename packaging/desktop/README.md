# PoundSad installers for Windows and macOS

A Windows setup program and macOS disk images, built with PyInstaller. Each one holds the app,
Python, the parts of Qt/PySide6 that PoundSad uses, and a static `ffmpeg`. Nothing else needs to
be installed. The Linux packages (.deb, .rpm, Arch) are described in
[../README.md](../README.md).

## Contents

- [Files](#files)
- [Installing](#installing)
- [Building](#building)
- [What CI does](#what-ci-does)
- [What is inside](#what-is-inside)
- [ffmpeg and licenses](#ffmpeg-and-licenses)
- [Signing, SmartScreen and Gatekeeper](#signing-smartscreen-and-gatekeeper)
- [Uninstalling](#uninstalling)
- [Updating the pins](#updating-the-pins)

## Files

| System | File | Built on (GitHub runner) |
|---|---|---|
| Windows 10 1809+ / 11, x64 | `PoundSad-<ver>-windows-x64-setup.exe` | `windows-2025` |
| macOS 14+, Apple silicon | `PoundSad-<ver>-macos-arm64.dmg` | `macos-26` |
| macOS 14+, Intel | `PoundSad-<ver>-macos-x86_64.dmg` | `macos-15-intel` |

The macOS minimum is 14 (Sonoma) because the PySide6 6.12 wheels need it
(`macosx_14_0_universal2`).

| Path | What it does |
|---|---|
| `build.py` | The single entry point: build, smoke test, installer test |
| `fetch_ffmpeg.py` | Downloads the pinned ffmpeg build and checks its SHA-256 |
| `ffmpeg_sources.py` | Builds the source archive of the GPL ffmpeg in the macOS builds |
| `ffmpeg-macos/` | The build server's version list and configure line of each macOS ffmpeg |
| `make_icons.py` | `data/soundboard.svg` → `poundsad.ico`, `poundsad.icns` (PySide6 only) |
| `poundsad.spec` | PyInstaller spec, shared by Windows, macOS and a Linux test build |
| `launcher.py` | PyInstaller entry script (`soundboard.app.main()`) |
| `windows/poundsad.iss` | Inno Setup 6 script |
| `macos/build_dmg.sh` | Signs the app and makes the .dmg; notarizes it when configured |
| `macos/entitlements.plist` | Hardened-runtime entitlements, used only with a Developer ID |
| `licenses/` | GPLv3 and LGPLv3 texts, shipped in the bundle |
| `requirements.in` | Build dependencies (direct, pinned) |
| `requirements.txt` | Generated from `requirements.in`: every dependency pinned, with hashes |
| `../../.github/workflows/desktop.yml` | CI |

## Installing

**Windows:** run the setup program. By default it installs for the current user, without
admin rights, into `%LOCALAPPDATA%\Programs\PoundSad`. The first page also offers an install
for all users, which needs admin rights and goes into `C:\Program Files\PoundSad`.

The installer has these options:
- a desktop shortcut (off by default);
- start at login (off on a first install). This is the same setting as the one in the app: on an
  upgrade the checkbox shows what is set now, and unchecking it turns it off. A silent upgrade
  keeps the current setting;
- open `soundpad://` links with PoundSad (on by default, **off when another app already opens
  them**).

A running PoundSad is asked to quit first. If it is still open after 10 s, usually because the
sound editor asks whether to save changes, the installer asks you to answer it and choose
**Retry** (or cancel): it never ends PoundSad with unsaved changes. Only a silent install or
uninstall, where nobody can answer, ends it.

PoundSad's name is a play on Soundpad, and both use the `soundpad://` scheme. When Soundpad (or any
other app) already opens those links, the installer offers the option unchecked, so it never takes
them over without being asked. A silent install follows `/TASKS` (or the default: on). You can
switch later in **Settings → Apps → Default apps**, where PoundSad is listed, and the uninstaller
removes the handler only if it still points to PoundSad.

**macOS:** open the .dmg and drag **PoundSad** onto **Applications**. The first time, use
right-click → **Open** (see [Gatekeeper](#signing-smartscreen-and-gatekeeper)). macOS then asks
for microphone access. PoundSad needs it to pass your real microphone through.

## Building

Each system builds its own installer: there is no cross-compiling. From the repository root:

```sh
python -m venv .venv-desktop
# Windows: .venv-desktop\Scripts\activate    macOS: source .venv-desktop/bin/activate
python -m pip install -r packaging/desktop/requirements.txt
python packaging/desktop/build.py --smoke-test        # -> dist/
python packaging/desktop/build.py test-installer      # optional: install, run, uninstall
```

Requirements:
- **Windows:** Python 3.10–3.13 x64 from python.org, and
  [Inno Setup 6](https://jrsoftware.org/isdl.php) (`winget install JRSoftware.InnoSetup`).
  `build.py` finds `ISCC.exe` in the usual folders, or uses the path in the `ISCC` variable.
- **macOS:** Python 3.10–3.13 from python.org or Homebrew, and the Xcode command line tools
  (`xcode-select --install`) for `codesign`, `hdiutil` and `iconutil`. The build is for the
  machine's own architecture. To build for Intel on Apple silicon, use an x86_64 Python under
  Rosetta.
- Network access: pip, and the ffmpeg download (cached in `build/desktop/cache`).

`build.py` options:
- `--no-installer`: stop after PyInstaller.
- `--ffmpeg-dir DIR`: use a folder made by `fetch_ffmpeg.py`.
- `--no-ffmpeg`: bundle no ffmpeg. The app then uses the one on `PATH`.
- `--dist` / `--build-dir`: output folders. The defaults are `dist/` and `build/desktop/`, which
  `.gitignore` already ignores.
- `smoke [APP]`: only run the smoke test of a built app.

The steps also work one at a time:

```sh
python packaging/desktop/fetch_ffmpeg.py --dest build/desktop/ffmpeg     # --list: the pins
python packaging/desktop/make_icons.py --out build/desktop/icons
POUNDSAD_FFMPEG_DIR=build/desktop/ffmpeg POUNDSAD_ICON_DIR=build/desktop/icons \
    pyinstaller --noconfirm --clean packaging/desktop/poundsad.spec
iscc /DAppVersion=0.2.0 /DVersionNumeric=0.2.0.0 /DSourceDir=dist\PoundSad ^
     /DOutputDir=dist /DIconFile=build\desktop\icons\poundsad.ico packaging\desktop\windows\poundsad.iss
packaging/desktop/macos/build_dmg.sh dist/PoundSad.app dist
```

On Linux, `build.py --no-installer --smoke-test` makes `dist/PoundSad/` with the same spec. That
is a quick check of the spec, not a Linux release.

### Smoke test

`build.py --smoke-test` and `build.py smoke` start the built program with
`SOUNDBOARD_SMOKE_TEST=1`, `QT_QPA_PLATFORM=offscreen` and a throwaway config. The app builds
its window and engine. It runs `ffmpeg -version`, writes one line such as
`SMOKE OK ffmpeg=<path> ffmpeg_version='ffmpeg version 9.1 …' …` to stdout and to the file
named by `SOUNDBOARD_SMOKE_TEST_OUT`, then quits. The file is needed because a windowed Windows
program has no stdout.

The test fails in any of these cases:
- the exit code isn't 0;
- the line doesn't start with `SMOKE OK`;
- the output has a Python traceback;
- on Windows and macOS, ffmpeg isn't the copy inside the bundle.

## What CI does

[`.github/workflows/desktop.yml`](../../.github/workflows/desktop.yml) runs on **workflow_dispatch**
(Actions → Desktop installers → Run workflow) and on **`v*` tag pushes**. It has three jobs:
`windows-2025`, `macos-26` (arm64) and `macos-15-intel` (x86_64). Each job:

1. sets up Python 3.12 (`actions/setup-python`, with the pip cache on `requirements.txt`);
2. on tags, checks that the tag is `v` + `__version__` in `soundboard/__init__.py`;
3. installs `requirements.txt`, and restores the ffmpeg download cache;
4. runs `build.py --smoke-test`, which does fetch → icons → PyInstaller → smoke test → installer;
5. runs `build.py test-installer`:
   - **Windows:** a silent per-user install into a temporary folder with a space in its name. It
     checks the Run value and the `soundpad` handler, smoke-tests the installed app, uninstalls
     silently, and checks that the files and registry values are gone.
   - **macOS:** it mounts the .dmg, checks the `Applications` link, and copies the app out as a
     drag to Applications would. Then it runs `codesign --verify --deep --strict` and
     smoke-tests the copy.
6. uploads the installer and its `.sha256` file as the artifact `installer-<name>` (kept 30 days).

A separate Linux job builds the source archive of the macOS ffmpeg with `ffmpeg_sources.py`
(see [ffmpeg and licenses](#ffmpeg-and-licenses)). It uploads the archive as the artifact
`ffmpeg-sources` (kept 30 days, like the installers).

On a tag, a last job attaches every installer, the ffmpeg source archive and their checksums to
the GitHub Release of the tag. It runs only when every build and the source archive succeeded.
It creates the release if needed (a tag with a `-` makes a pre-release), or adds the files to an
existing release, for example one that already has the Linux packages.

Optional macOS secrets for Developer ID signing and notarization:

| Secret | Content |
|---|---|
| `MACOS_CERTIFICATE_P12` | base64 of the "Developer ID Application" certificate + key (.p12) |
| `MACOS_CERTIFICATE_PASSWORD` | its password |
| `MACOS_SIGN_IDENTITY` | e.g. `Developer ID Application: Name (TEAMID)` |
| `MACOS_NOTARY_KEY_P8` | base64 of an App Store Connect API key (.p8) |
| `MACOS_NOTARY_KEY_ID`, `MACOS_NOTARY_ISSUER` | its key id and issuer id |

Without them the build is ad-hoc signed and not notarized.

## What is inside

PyInstaller "onedir" build, without a console window:

```
Windows  PoundSad\PoundSad.exe
         PoundSad\_internal\                 (sys._MEIPASS)
macOS    PoundSad.app/Contents/MacOS/PoundSad
         PoundSad.app/Contents/Frameworks/   (sys._MEIPASS; data files are links into Resources/)
```

Under `sys._MEIPASS`:
- `soundboard/…` and `soundboard/locales/it/*.json`: `i18n.py` finds them next to itself.
- `ffmpeg/ffmpeg(.exe)`, with `THIRD_PARTY.txt`, `LICENSE-ffmpeg.txt` and the GPL/LGPL texts.
  `platform_support.ffmpeg_exe()` looks here first.
- `data/soundboard.svg`.
- `licenses/`: PoundSad's MIT license, the LGPLv3/GPLv3 texts, the Python license, and
  `THIRD_PARTY.txt`, which lists Qt, PySide6, the FFmpeg libraries of Qt Multimedia, Python
  and the PyInstaller bootloader.
- Qt: only the modules the app imports. Those are QtCore, QtGui, QtWidgets, QtMultimedia,
  QtNetwork and QtDBus, plus the libraries their plugins load. Qt Multimedia's FFmpeg backend
  links Qt Quick/QML, so those stay.
  - The spec excludes the other Qt modules (WebEngine, 3D, Charts, Pdf, Sql, Test and others).
  - It drops the virtual keyboard and PDF plugins, and the Qt translations other than Italian.

The Windows `ffmpeg.exe` alone is 132 MB, and about 40 MB inside the compressed setup program.
The macOS ffmpeg is 67 MB (arm64) or 95 MB (x86_64).

The installers and the app share these identifiers. If any of them changes, change it in both
places:
- `io.github.leoome.poundsad`: the macOS bundle id. The LaunchAgent for start at login is
  `~/Library/LaunchAgents/io.github.leoome.poundsad.plist`.
- `soundpad`: the URL scheme. On macOS it is in `CFBundleURLTypes`; the app gets the links as
  `QFileOpenEvent`.
- The Windows Run value `PoundSad`.
- The AppUserModelID `LeoOme.PoundSad`.

The macOS `Info.plist` also has:
- `NSMicrophoneUsageDescription`;
- `LSMinimumSystemVersion` 14.0;
- `NSHighResolutionCapable`;
- dark mode support;
- the en/it localizations.

It also declares audio files (`CFBundleDocumentTypes`, rank *Alternate*: PoundSad is offered in
**Open With** and accepts files dropped on its Dock icon, but never becomes the default app).
The app adds files it receives as `QFileOpenEvent` to the library. `MAC_DECLARE_AUDIO_DOCUMENTS`
in the spec turns this off.

## ffmpeg and licenses

PoundSad (MIT) runs ffmpeg as a separate program. Shipping it next to the app is aggregation:
the MIT license of the app does not change. The ffmpeg license text and a pointer to its source
code ship with it, in `ffmpeg/THIRD_PARTY.txt`. For the macOS builds (GPL), that pointer is
the source archive attached to the release; see below.

| Target | Build | Version | License |
|---|---|---|---|
| `win-x64` | [BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds) `autobuild-2026-10-31-12-59`, `win64-lgpl-9.0` (static) | n9.0.2-39-g7adfbe40dc | LGPL-3.0 |
| `macos-arm64` | [Martin Riedl's build server](https://ffmpeg.martin-riedl.de), release `1795207104_9.1` (static) | 9.1 | GPL-3.0 |
| `macos-x64` | Martin Riedl's build server, release `1795212433_9.1` (static) | 9.1 | GPL-3.0 |

Every download is a fixed release URL pinned to its SHA-256 (`fetch_ffmpeg.py --list`):
- BtbN keeps month-end builds for two years.
- Martin Riedl's versioned release folders stay online (the 7.1 builds from January 2025 still
  download).

The Windows build is the LGPL variant. It still has every encoder the export needs:
- `libmp3lame` (LGPL), `libvorbis` and `libopus` (BSD);
- the native `aac`, `flac` and `pcm_s16le` encoders.

No LGPL static build exists for macOS, so the macOS builds are GPL-3.0. They include x264/x265,
which PoundSad doesn't use.

**Source code of the macOS ffmpeg.** Whoever distributes a GPL program must also make its
complete source available. A link to upstream isn't enough: if the build server dropped the
build or changed its scripts, the link would no longer lead to the right code. So every release
carries `ffmpeg-9.1-macos-sources.tar` (about 300 MB), made by `ffmpeg_sources.py`:
- FFmpeg 9.1 and the source of each of the 32 libraries linked into it, as downloaded from
  upstream, each pinned by SHA-256 (forge-generated archives by a digest of their content);
- Martin Riedl's build scripts, at the commit that made the builds;
- the Rust crates of rav1e (`cargo vendor --locked`);
- the build server's version lists (`ffmpeg-macos/`), a README and `SHA256SUMS`.

Both macOS builds come from the same sources, so one archive covers them. x264 has no releases:
the build scripts download its master branch, and the binary doesn't record the commit. The
archive has the master commit at the build date (unchanged from September 2025 to after the
builds). The app's `THIRD_PARTY.txt` links the archive of its own release.

Old releases must keep their source archive while their .dmg files are downloadable.

Not covered yet: the Windows ffmpeg is LGPL-3.0, which builds on the GPLv3 and asks the same
for its source. Its `THIRD_PARTY.txt` points to the FFmpeg commit and to BtbN's build scripts,
which change over time; it has no archive of its own (open item in `docs/PLAN.md`).

The binaries are static (macOS: only system libraries, minimum macOS 12). They don't depend on
the bundled Qt: Qt Multimedia ships its own FFmpeg libraries (LGPL-2.1+).

## Signing, SmartScreen and Gatekeeper

**Windows:** the setup program and `PoundSad.exe` are not code-signed, because that needs a
paid certificate. SmartScreen shows "Windows protected your PC" for new unsigned downloads:
click **More info → Run anyway**. The warning goes away as a release gets downloads, or right
away with an EV/OV certificate (`signtool sign` on both exes) or Azure Trusted Signing.
Antivirus software sometimes flags PyInstaller apps. UPX is off to make that less likely.

**macOS without an Apple Developer ID** (the default): the app has an ad-hoc signature
(`codesign -s -`). Apple silicon requires one. Gatekeeper still blocks it the first time,
because it is downloaded and not notarized. Users must do one of these:
- right-click **PoundSad** in Applications → **Open** → **Open**;
- on macOS 15 and later, after the first refusal: **System Settings → Privacy & Security →
  Open Anyway**;
- run `xattr -dr com.apple.quarantine /Applications/PoundSad.app` in Terminal.

With an ad-hoc signature, macOS may ask for microphone permission again after each update. The
signature changes with every build.

**macOS with a Developer ID** (paid Apple Developer Program): set `MACOS_SIGN_IDENTITY`.
- `build_dmg.sh` then signs every binary from the inside out, with the hardened runtime and
  `macos/entitlements.plist` (microphone input, executable memory for ctypes callbacks).
- It then signs the .dmg.
- If the `MACOS_NOTARY_*` variables are set, it notarizes the .dmg with `xcrun notarytool` and
  staples the ticket. The variables are listed at the top of the script; the keychain profile,
  API key and Apple ID methods all work. A notarized .dmg opens without warnings.

## Uninstalling

**Windows:** **Settings → Apps → Installed apps → PoundSad → Uninstall**, or *Uninstall
PoundSad* in the Start menu. The uninstaller:
- closes a running PoundSad, as the installer does (it waits for an unsaved-changes question);
- removes the program, the shortcuts, the start-at-login value (also when the app's own setting
  wrote it) and the `soundpad://` handler, if it still points to this installation;
- asks whether to delete your data, `%APPDATA%\soundboard` (settings, sound library,
  shortcuts). The default answer is **No**. A silent uninstall always keeps it.

Sounds downloaded from the web, in `Music\soundboard`, are never deleted.

**macOS:** first turn off **Start at login** in PoundSad's settings, which removes
`~/Library/LaunchAgents/io.github.leoome.poundsad.plist`. Then quit PoundSad and drag
`/Applications/PoundSad.app` to the Trash. If the app is already gone, delete that LaunchAgent
file by hand. Your data is in `~/Library/Application Support/soundboard`. Delete it too for a
complete removal.

## Updating the pins

- **ffmpeg:** pick a new release on the source pages above. Copy its URL and SHA-256 into
  `TARGETS` in `fetch_ffmpeg.py`. BtbN shows the hash as `digest` in the release API; Martin
  Riedl publishes `ffmpeg.zip.sha256`. Then:
  - run `fetch_ffmpeg.py --target … --dest /tmp/x` for each target;
  - check the encoders: run `ffmpeg -hide_banner -encoders` on the target system, or read
    `codecs.txt` on the build server;
  - update the table above. The CI cache key follows `fetch_ffmpeg.py`, so CI downloads the new
    build;
  - for a new macOS build, pin its sources too: the steps are at the top of
    `ffmpeg_sources.py`, and `tests/test_ffmpeg_sources.py` checks the pins against the build
    server's version list.
- **PySide6 / PyInstaller:** update `requirements.in`, then regenerate `requirements.txt` (the
  command is at the top of `requirements.in`). If the PySide6 macOS wheels change
  their minimum macOS, update `MAC_MIN_SYSTEM` in `poundsad.spec`.
- **Runners:** GitHub supports Intel macOS runners only until the macOS 15 image is retired,
  announced for fall 2027 (`macos-26-intel` exists, but no date is given for it). After that,
  either drop the Intel .dmg or build a universal2 app on arm64.
