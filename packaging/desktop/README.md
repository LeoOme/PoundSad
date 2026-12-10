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
| `build_ffmpeg.py` | Builds our minimal LGPL ffmpeg from pinned release tarballs (self-contained) |
| `ffmpeg_bundle.py` | Checks a build and makes the bundle's `ffmpeg/` folder with its licences |
| `ffmpeg_sources.py` | Builds the source archive of that ffmpeg, attached to every release |
| `make_icons.py` | `data/soundboard.svg` → `poundsad.ico`, `poundsad.icns` (PySide6 only) |
| `poundsad.spec` | PyInstaller spec, shared by Windows, macOS and a Linux test build |
| `launcher.py` | PyInstaller entry script (`soundboard.app.main()`) |
| `windows/poundsad.iss` | Inno Setup 6 script |
| `macos/build_dmg.sh` | Signs the app and makes the .dmg; notarizes it when configured |
| `macos/entitlements.plist` | Hardened-runtime entitlements, used only with a Developer ID |
| `licenses/` | GPLv3, LGPLv3 and MinGW-w64 runtime texts, shipped in the bundle |
| `requirements.in` | Build dependencies (direct, pinned) |
| `requirements.txt` | Generated from `requirements.in`: every dependency pinned, with hashes |
| `../../.github/workflows/desktop.yml` | CI: installers and the ffmpeg source archive |
| `../../.github/workflows/ffmpeg.yml` | CI: builds, checks and caches our ffmpeg (reused by the test workflows) |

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

**macOS:** open the .dmg and drag **PoundSad** onto **Applications**. The first time, macOS
blocks it: see [Gatekeeper](#signing-smartscreen-and-gatekeeper). macOS then asks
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
  (`xcode-select --install`) for `codesign`, `hdiutil`, `iconutil` and the ffmpeg build, plus
  `brew install nasm pkgconf`. The build is for the machine's own architecture. To build for
  Intel on Apple silicon, use an x86_64 Python under Rosetta.
- Network access: pip, and the ffmpeg source tarballs (cached in `build/desktop/cache/sources`).

ffmpeg: on macOS `build.py` builds it the first time (about 10 minutes) into
`build/desktop/ffmpeg-build-<target>/` and reuses it while `build_ffmpeg.py` is unchanged. The
Windows ffmpeg is cross-compiled on Linux, so a Windows build needs one made there: the
`ffmpeg-build-win-x64` artifact of a CI run, or, on Linux with mingw-w64 (in a container):

```sh
python packaging/desktop/build_ffmpeg.py --target win-x64 --dest build/desktop/ffmpeg-build-win-x64
```

`build.py` options:
- `--no-installer`: stop after PyInstaller.
- `--ffmpeg-build DIR`: bundle this `build_ffmpeg.py --dest` folder (checked first: current
  pins and script, LGPL, only system libraries).
- `--no-ffmpeg`: bundle no ffmpeg. The app then uses the one on `PATH`.
- `--dist` / `--build-dir`: output folders. The defaults are `dist/` and `build/desktop/`, which
  `.gitignore` already ignores.
- `smoke [APP]`: only run the smoke test of a built app.

The steps also work one at a time:

```sh
python packaging/desktop/build_ffmpeg.py --target macos-arm64 --dest build/desktop/ffmpeg-build  # --list: the pins
python packaging/desktop/ffmpeg_bundle.py --build build/desktop/ffmpeg-build --dest build/desktop/ffmpeg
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
(Actions → Desktop installers → Run workflow), on **`v*` tag pushes**, and on work branches that
change the packaging.

First it calls [`ffmpeg.yml`](../../.github/workflows/ffmpeg.yml), which builds our ffmpeg for
each target: `win-x64` cross-compiled on `ubuntu-24.04` (mingw-w64), `macos-arm64` on
`macos-26`, `macos-x64` on `macos-15-intel`. A build is cached per target and version of
`build_ffmpeg.py` and `ffmpeg.yml`, so it is only rebuilt when those change. Every run checks it
with `tests/test_ffmpeg_build.py` (on macOS also every audio pipeline of the app) and uploads it
as the artifact `ffmpeg-build-<target>`; a failed build uploads its log as `ffmpeg-log-<target>`.
The test workflows (`tests.yml`, `macos-arm64.yml`) call it too, and run the app's pipelines
with that ffmpeg on Windows and macOS.

Then three installer jobs: `windows-2025`, `macos-26` (arm64) and `macos-15-intel` (x86_64).
Each job:

1. sets up Python 3.12 (`actions/setup-python`, with the pip cache on `requirements.txt`);
2. on tags, checks that the tag is `v` + `__version__` in `soundboard/__init__.py`;
3. installs `requirements.txt`, and downloads its `ffmpeg-build-<target>` artifact;
4. runs `build.py --smoke-test --ffmpeg-build …`, which does ffmpeg folder → icons →
   PyInstaller → smoke test → installer;
5. runs `build.py test-installer`:
   - **Windows:** a silent per-user install into a temporary folder with a space in its name. It
     checks the Run value and the `soundpad` handler, smoke-tests the installed app, uninstalls
     silently, and checks that the files and registry values are gone.
   - **macOS:** it mounts the .dmg, checks the `Applications` link, and copies the app out as a
     drag to Applications would. Then it runs `codesign --verify --deep --strict` and
     smoke-tests the copy.
6. uploads the installer and its `.sha256` file as the artifact `installer-<name>` (kept 30 days).

A separate Linux job builds the source archive of that ffmpeg with `ffmpeg_sources.py`, with
the `BUILDINFO.txt` of the three builds (see [ffmpeg and licenses](#ffmpeg-and-licenses)). It
uploads the archive as the artifact `ffmpeg-sources` (kept 30 days, like the installers).

On a tag, a last job attaches every installer, the ffmpeg source archive and their checksums to
the GitHub Release of the tag. It runs only when every build and the source archive succeeded.
It creates the release if needed (a tag with a `-` makes a pre-release), or adds the files to an
existing release, for example one that already has the Linux packages; an existing release
keeps its notes (GitHub's generated notes only go into a release the job creates). Then it writes one
`SHA256SUMS` for every file of the release (the Linux packages included, the per-file `.sha256`
left out) and uploads it, replacing any earlier one. Upload the Linux packages before this job
ends, or re-run it afterwards: a warning says when the release has none yet.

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
- `ffmpeg/ffmpeg(.exe)`, with `THIRD_PARTY.txt`, `BUILDINFO.txt`, `LICENSE-<library>.txt`
  for FFmpeg and each library in it, the GPL/LGPL texts and, on Windows, the MinGW-w64 runtime
  notices. `platform_support.ffmpeg_exe()` looks here first.
- `data/soundboard.svg`.
- `licenses/`: PoundSad's MIT license, the LGPLv3/GPLv3 texts, the Python license, and
  `THIRD_PARTY.txt`, which lists Qt, PySide6, the FFmpeg libraries of Qt Multimedia, Python
  and the PyInstaller bootloader.
- Qt: only the modules the app imports. Those are QtCore, QtGui, QtWidgets, QtMultimedia,
  QtNetwork and QtDBus, plus the libraries their plugins load. Qt Multimedia's FFmpeg backend
  links Qt Quick/QML, so those stay.
  - The spec excludes the other Qt modules (WebEngine, 3D, Charts, Pdf, Sql, Test and others).
  - It drops the virtual keyboard and PDF plugins, and the Qt translations other than Italian.

The bundled ffmpeg is about 11 MB on every target (the third-party builds used before were
67–132 MB). The installers are about 44 MB (Windows) and 46/51 MB (macOS arm64/x86_64).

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
the MIT license of the app does not change.

The installers bundle our own ffmpeg build, made by `build_ffmpeg.py` in CI. It is FFmpeg 9.1
with only what PoundSad uses:
- every demuxer, parser and audio decoder, but no video decoders (the app always passes `-vn`);
- every audio filter except external ones (`rubberband` is GPL, so the app falls back to
  `atempo`/`asetrate` for pitch and speed);
- the export encoders (`libmp3lame`, `libvorbis`, `libopus`, `flac`, `aac`, `pcm_s16le`) and
  their muxers;
- the `file` and `pipe` protocols, and only the `ffmpeg` program.

It links statically these release tarballs, each pinned by SHA-256 (`build_ffmpeg.py --list`):

| Source | Version | License |
|---|---|---|
| FFmpeg | 9.1 | LGPL-2.1-or-later, built with `--enable-version3` |
| LAME | 3.101 | LGPL-2.0-or-later |
| libogg | 1.3.6 | BSD-3-Clause |
| libvorbis | 1.3.7 | BSD-3-Clause |
| Opus | 1.6.1 | BSD-3-Clause |
| zlib | 1.4 | Zlib |

Nothing GPL-only or non-free is enabled, so the program as a whole is **LGPL-3.0-or-later** on
every target, like the bundled Qt. It depends only on the operating system's libraries:
`build_ffmpeg.py` refuses a build that links anything else, has the wrong CPU, or (macOS) needs
a newer macOS than the app's 14. Windows uses Win32 threads and a static libgcc, so there is no
MinGW DLL; the build needs a MinGW compiler with the win32 thread model (Ubuntu's default) and
refuses a posix one, which would link winpthreads in silently.

The bundle's `ffmpeg/` folder holds every license involved: `LICENSE-<library>.txt` from each
tarball (the BSD licenses ask for their text in binary copies), the GPLv3/LGPLv3 texts, and on
Windows the notices of the MinGW-w64 runtime start-up code the compiler links in
(`licenses/COPYING.MinGW-w64-runtime.txt`, mingw-w64 v11.0.1). Its `THIRD_PARTY.txt` names
them all and links the source archive: in the build of a `v*` tag, the file attached to that
release; in other builds (branches, local), the releases page.

**Source code.** The LGPL asks whoever distributes the program to make its complete source
available. Every release carries `ffmpeg-9.1-sources.tar` (about 27 MB), made by
`ffmpeg_sources.py`:
- the six tarballs above, unchanged, in `upstream/`;
- `build_ffmpeg.py`, which is self-contained (standard library only);
- `BUILDINFO-<target>.txt` of each release build: configure line, compiler, the script's SHA-256;
- a README with the rebuild steps, and `SHA256SUMS`.

The archive is byte-for-byte reproducible. `python3 build_ffmpeg.py --target … --dest out
--cache upstream` rebuilds from it without network access; that was checked for `win-x64`
(same configure line, sources and compiler). Old releases must keep their source archive while
their installers are downloadable.

The program doesn't depend on the bundled Qt: Qt Multimedia ships its own FFmpeg libraries
(LGPL-2.1+). Linux packages use the distribution's ffmpeg.

## Signing, SmartScreen and Gatekeeper

**Windows:** the setup program and `PoundSad.exe` are not code-signed, because that needs a
paid certificate. SmartScreen shows "Windows protected your PC" for new unsigned downloads:
click **More info → Run anyway**. The warning goes away as a release gets downloads, or right
away with an EV/OV certificate (`signtool sign` on both exes) or Azure Trusted Signing.
Antivirus software sometimes flags PyInstaller apps. UPX is off to make that less likely.

**macOS without an Apple Developer ID** (the default): the app has an ad-hoc signature
(`codesign -s -`). Apple silicon requires one. Gatekeeper still blocks it the first time,
because it is downloaded and not notarized. Users must do one of these:
- on macOS 15 and later, after the first refusal: **System Settings → Privacy & Security →
  Open Anyway** (right-click → Open no longer bypasses Gatekeeper there);
- on macOS 14: right-click **PoundSad** in Applications → **Open** → **Open**;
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

- **ffmpeg and its libraries:** in `SOURCES` of `build_ffmpeg.py`, change the version, URLs and
  SHA-256 of the release tarball. Check the hash against the project's own signature or checksum
  list (FFmpeg, zlib and libvorbis sign their releases; xiph publishes `SHA256SUMS`). Then:
  - build `linux` locally (in a container) and run `tests/test_ffmpeg_build.py` with
    `POUNDSAD_FFMPEG_BUILD` pointing at it: every supported format, edit, effect and export;
  - update the table above. The CI cache key follows `build_ffmpeg.py`, so CI rebuilds every
    target, and `check_build` refuses builds made by the old script;
  - a new FFmpeg version also renames the source archive (`ffmpeg-<version>-sources.tar`).
- **MinGW-w64 runtime notices:** when the CI runner's mingw-w64 changes major version, replace
  `licenses/COPYING.MinGW-w64-runtime.txt` with that release's text and update its SHA-256 in
  `ffmpeg_bundle.py`.
- **PySide6 / PyInstaller:** update `requirements.in`, then regenerate `requirements.txt` (the
  command is at the top of `requirements.in`). If the PySide6 macOS wheels change
  their minimum macOS, update `MAC_MIN_SYSTEM` in `poundsad.spec`.
- **Runners:** GitHub supports Intel macOS runners only until the macOS 15 image is retired,
  announced for fall 2027 (`macos-26-intel` exists, but no date is given for it). After that,
  either drop the Intel .dmg or build a universal2 app on arm64.
