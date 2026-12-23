<a id="top"></a>

# PoundSad

**A low-latency soundboard that plays sounds into your microphone. On Linux it needs no virtual microphone; Windows and macOS builds are [experimental](#en-windows-macos).**

[🇬🇧 English](#english) · [🇮🇹 Italiano](#italiano)

![PoundSad, grid view](docs/screenshots/main-grid.png)

<a id="english"></a>

## 🇬🇧 English

PoundSad is a PySide6 desktop app for PipeWire. Your friends on Discord hear the sounds mixed into your voice. You keep your mic filters (for example Easy Effects), and your voice apps need no settings change.

| List view | Audio editor | Editor effects | Settings |
|---|---|---|---|
| ![List view](docs/screenshots/main-list.png) | ![Audio editor](docs/screenshots/editor.png) | ![Editor effects](docs/screenshots/editor-effects.png) | ![Settings](docs/screenshots/settings.png) |

> **Status:** young project, built and tested on one setup: **KDE Plasma 6 on Wayland, Bazzite (Fedora Atomic), PipeWire + WirePlumber**. Other desktops and distros should work, except global shortcuts, which need KDE (see [Limitations](#en-limitations)).

**Contents:** [Features](#en-features) · [Requirements](#en-requirements) · [Installation](#en-installation) · [Usage](#en-usage) · [How mic injection works](#en-how) · [Troubleshooting](#en-troubleshooting) · [Limitations](#en-limitations) · [Tests](#en-tests) · [Project structure](#en-structure) · [Contributing](#en-contributing) · [License](#en-license) · [Disclaimer](#en-disclaimer)

<a id="en-features"></a>

### Features

- **Sound board** with grid and list views, search, and drag-to-reorder. Each sound has a custom icon: an image you choose, or a tile with the first letter of its name.
- **Drag and drop** audio files from your file manager (mp3, wav, ogg, opus, flac, m4a, aac, webm, …).
- **Video files work too** (mp4, mkv, mov, …). Only the audio track is played.
- **Playback policies**, set globally and overridable per sound:
  - the same sound again: *overlap*, *restart* or *play/stop* toggle;
  - other sounds: keep playing, or *stop the others*;
  - *loop* until stopped, with no gap.
- **Low latency.** Each sound is decoded once to PCM and cached in memory. Every playing voice is its own PipeWire stream, and PipeWire does the mixing.
- **Microphone injection without a virtual mic.** Pick the source your voice apps already record from (e.g. *Easy Effects Source*). PoundSad links its audio into every app recording from it. See [How mic injection works](#en-how).
- **Hear myself:** choose the output device, with separate volumes for you and for the microphone.
- **Global shortcuts** through KDE's KGlobalAccel: play and stop per sound, *Stop all* and *Pause/Resume*. They work while a game or another window has focus. Keys already used by KDE or another app are refused, never stolen.
- **Non-destructive audio editor:** waveform with zoom, trim handles, fade in/out, gain, normalize, a preview that plays only in your headphones (never into the mic), and export to mp3 / ogg / opus / wav / flac / m4a. The original file is never modified.
- **Effects in the editor:** pitch (±12 semitones, same speed), speed (0.5×–2×, same pitch), reverse, and one effect with an intensity: echo, telephone, bass boost, robot or distortion.
- **Web import:** the add buttons on sites like [uwupad.me](https://uwupad.me) open `soundpad://` links, and the *Add to Wave Link* button on [myinstants.com](https://www.myinstants.com) opens a `wavelink://` link. PoundSad handles both. You can also drag a link to an audio file from your browser into the window. Downloads go to a folder you choose.
- **Import from other apps:** programs such as the [Nagare](https://github.com/ilkebabbaro/nagare) browser extension can send their downloads straight into PoundSad through a local socket. See [Receiving files from other apps](#en-import-api).
- **Tray icon**, close to tray, and optional start at login (minimized to the tray).
- **Single instance:** opening a link or launching the app again brings the running window forward.
- **English and Italian UI.** It follows your desktop language, or you can pick one in Settings.

[↑ Back to top](#top)

<a id="en-requirements"></a>

### Requirements

| | |
|---|---|
| OS | Linux with **PipeWire**, **pipewire-pulse** and **WirePlumber** |
| Python | **3.10 or newer** (tested with 3.15) |
| Qt bindings | **PySide6 with QtMultimedia** (tested with 6.12) |
| Tools | `ffmpeg`, `ffprobe`, `pactl`, `pw-dump`, `pw-link` |
| Desktop | **KDE Plasma 6** for global shortcuts. Everything else is desktop independent. |

Why Python 3.10: the code needs 3.9 or newer (it uses `str.removeprefix`), the test suite needs 3.10, and current PySide6 releases (6.10 and later) require Python 3.10 or newer anyway.

Tested only on KDE Plasma 6.8, Wayland, Bazzite (Fedora 45 base), PipeWire 1.6, PySide6 6.12, Python 3.15. X11, GNOME and other distributions have not been tested. Reports are welcome.

[↑ Back to top](#top)

<a id="en-installation"></a>

### Installation

#### From a package

There are packages for Ubuntu 24.04+, Debian 13+, Fedora 43+ and Arch Linux, and an [AppImage](#en-appimage) for Fedora Atomic, Bazzite and other immutable systems. The packages bundle the tested PySide6, and the package manager installs everything else:

| Distribution | Command |
|---|---|
| Ubuntu / Debian | `sudo apt install ./poundsad_*.deb` |
| Fedora | `sudo dnf install ./poundsad-*.rpm` |
| Fedora Atomic / Bazzite | the [AppImage](#en-appimage), nothing to install |
| Arch Linux | `sudo pacman -U poundsad-*.pkg.tar.zst` |

Then start PoundSad from the application menu, or with `poundsad`. To build the packages yourself, run `packaging/build.sh` (needs podman). Details are in [packaging/README.md](packaging/README.md).

<a id="en-appimage"></a>

#### AppImage (Fedora Atomic, Bazzite and other immutable systems)

Download `PoundSad-<version>-x86_64.AppImage`, then either:

- open it with [Gear Lever](https://flathub.org/apps/it.mijorus.gearlever), which adds it to the application menu, or
- make it executable and run it: `chmod +x PoundSad-*.AppImage && ./PoundSad-*.AppImage`.

It bundles the tested PySide6 and uses the system's Python (3.11 or later), `ffmpeg`, `pactl` and PipeWire tools, which Fedora Kinoite and Bazzite already include. `soundpad://` and `wavelink://` links need the menu entry. If *Start at login* is on and you move or rename the file (Gear Lever can do it too), quit PoundSad and start it once from its new place: the login entry is updated (with 0.5.0, turn the option off and on again instead).

Avoid layering the `.rpm` with `rpm-ostree`: [Bazzite's documentation](https://docs.bazzite.gg/Installing_and_Managing_Software/rpm-ostree/) calls it a last resort, because layered packages slow system updates down and can block them.

<a id="en-windows-macos"></a>

#### Windows and macOS (experimental)

There is an installer for Windows 10/11 (x64, `PoundSad-<version>-windows-x64-setup.exe`) and a disk image for macOS (`PoundSad-<version>-macos-<arm64|x86_64>.dmg`). They bundle Python, Qt and ffmpeg, and install **no driver**. How to build them is in [packaging/desktop/README.md](packaging/desktop/README.md).

What is different from Linux:

- **Microphone.** Windows and macOS don't let an app add audio to another app's microphone, and only a driver can create a new microphone. So PoundSad plays the "mic copy" of the sounds into a **virtual audio cable** you install yourself, for free: [VB-CABLE](https://vb-audio.com/Cable/) on Windows, [BlackHole](https://existential.audio/blackhole/) on macOS (Voicemeeter and Loopback work too). PoundSad finds the cable by itself. In Discord, choose the cable's recording side (`CABLE Output`, `BlackHole 2ch`) as the microphone, and in PoundSad choose your real microphone under **Your voice**: it is mixed into the cable, so the others hear you and the sounds together. Without a cable, everything else works. OBS needs no cable: add PoundSad with *Application Audio Capture*.
- **Global shortcuts** use the system API (`RegisterHotKey` on Windows, Carbon hot keys on macOS). No KDE is needed. A key that another app already holds is reported in the shortcut's status.
- **Start at login** is a `Run` registry entry (Windows) or a LaunchAgent (macOS). `soundpad://` links work after installation (on Windows the installer registers them). `wavelink://` links are not registered there, because they belong to Elgato's Wave Link app: drag the *Add to Wave Link* button into the window instead.
- **Editor.** Pitch and speed use ffmpeg's `asetrate`+`atempo` instead of rubberband (the bundled ffmpeg builds don't include it): it works, with a little less quality.
- The installers are not signed yet. Windows SmartScreen asks for confirmation (*More info → Run anyway*). On macOS, the first time: on macOS 15 and later, open the app, then go to *System Settings → Privacy & Security* and click *Open Anyway*; on macOS 14, right-click the app and choose *Open*.

The rest of this section installs from source.

#### 1. Dependencies

**Fedora Workstation / KDE spin:**

```sh
sudo dnf install python3-pyside6 ffmpeg-free pipewire-utils pulseaudio-utils
```

Fedora's `ffmpeg-free` is enough for common formats. For AAC/m4a and some video codecs, install the full `ffmpeg` from RPM Fusion instead.

**Bazzite / Fedora Atomic (Kinoite, Aurora, …):** `ffmpeg`, `pactl` and the PipeWire tools are usually already there. Get PySide6 without layering packages:

```sh
pip install --user PySide6
```

**Other distributions:** install ffmpeg, the PipeWire tools (`pw-dump`, `pw-link`) and `pactl` (often in `pulseaudio-utils` or `libpulse`) with your package manager, then:

```sh
pip install --user PySide6
```

Some distributions block `pip install --user` (Debian/Ubuntu: "externally-managed-environment"). There, use your distro's PySide6 package if it includes QtMultimedia, or a virtual environment: `python3 -m venv ~/.venvs/poundsad && ~/.venvs/poundsad/bin/pip install PySide6`. In that case run the app with that venv's `python3`, and install with `PYTHON=~/.venvs/poundsad/bin/python3 ./install.sh` so the menu entry uses it (by default it calls `python3` from the system PATH).

> Note: the pip wheel of PySide6 bundles its own FFmpeg libraries for QtMultimedia. The command-line `ffmpeg`/`ffprobe` are still needed for edits, video files, waveforms and export.

#### 2. Get PoundSad

```sh
git clone https://github.com/LeoOme/PoundSad.git
cd PoundSad
./install.sh        # optional: menu entry + soundpad:// and wavelink:// link handler
python3 -m soundboard
```

The Python package is called `soundboard`. Run it from the cloned folder.

`install.sh` needs no root. It:

- adds the app to your application menu (`~/.local/share/applications/soundboard.desktop`, icon in `~/.local/share/icons`);
- registers PoundSad as the handler for `soundpad://` and `wavelink://` links (`xdg-mime`);
- if start at login is already enabled, rewrites that entry so it points at the current folder.

Set `PYTHON=/path/to/python` to use a specific interpreter (venv, pyenv) for the menu entry. `install.sh` warns if the interpreter cannot import PySide6. Start at login uses the interpreter the app is running with.

If you move the folder, run `./install.sh` again. To uninstall, delete those two files and the `x-scheme-handler/soundpad` and `x-scheme-handler/wavelink` lines in `~/.config/mimeapps.list`. Your sounds and settings live in `~/.config/soundboard/`.

There is no pip package yet: `pyproject.toml` only holds metadata.

[↑ Back to top](#top)

<a id="en-usage"></a>

### Usage

#### Adding and playing sounds

- **Add sounds:** drag audio or video files from your file manager into the window, or use **Add sounds** (Ctrl+O).
- **Click** a sound to select it. The detail panel on the right shows its name, icon, volume, play mode, loop, shortcuts and **Edit audio…**.
- **Double-click** a sound (or press Enter) to play it. In list view, each row also has a play button.
- **Stop all:** the button in the toolbar, or Esc.
- **Pause/Resume:** the button in the toolbar (or the tray menu) pauses the sounds that are playing where they are, and resumes them from there. A sound started while others are paused plays normally, and paused sounds show a pause mark. When nothing is playing, the same button (and its shortcut) plays the last sound again.
- **Timeline:** the bar above the sounds shows where the selected sound is. Click or drag it to move back and forth (also in what the others hear); the jump happens when you release the mouse. If several sounds are playing, only the selected one moves.
- **Icon:** click the icon in the detail panel, or drop an image onto a sound. Without an image, a letter tile is drawn.
- **Reorder:** drag sounds within the board. **Search** (Ctrl+F) filters as you type.
- Right-click a sound for more actions (edit, change icon, delete, …).

#### Microphone setup

1. Turn on **Play into microphone** (bottom bar or Settings → Microphone).
2. Under **Recording source** (Settings → Microphone, or the source picker in the bottom bar), choose **the same source your voice app records from**. If you use Easy Effects, pick *Easy Effects Source* and set Discord/OBS to it too (or leave them on *Default* if that is your default source).
3. The status shows which apps are receiving the sounds, e.g. *Active in: Discord*. Apps that start recording later are picked up automatically.

**Hear myself** plays the sounds on your own output device. Choose the device in Settings. You and the microphone have separate volumes.

#### Global shortcuts (KDE Plasma)

In the detail panel, click the shortcut field (or the shortcut line under a tile), then press a key combination, e.g. `Alt+F12`. Each sound can have a *play* and a *stop* key, and Settings has a *Stop all* key and a *Pause/Resume* key (the same key pauses and resumes). Keys already used by KDE or another app are refused, with the name of the owner. Enter, Tab and Space without Ctrl, Alt or Meta are refused too, because every app uses them for keyboard navigation. The shortcuts also appear in System Settings → Shortcuts, and changes made there are taken back into PoundSad. A toolbar button turns all shortcuts on or off.

Shortcuts work only while PoundSad is running. Use the tray and start at login to keep them available. If PoundSad crashes or is killed, its keys are released automatically, so they don't stay blocked system-wide.

#### Audio editor

Choose **Edit audio…** in the detail panel or the right-click menu.

- Drag the handles to trim, and the knobs to set fade in and fade out. Gain is ±20 dB, and normalize sets the peak to −1 dBFS.
- The **Effects** tab changes pitch (in semitones, the speed stays), speed (the pitch stays) and direction (**Reverse**), and adds one effect: echo, telephone, bass boost, robot or distortion, with its intensity. A dot on the tab means that effects are set. When the speed or the echo changes the length, the header shows the result's length next to the original.
- **Preview** plays the edited result only on your monitor output, never into the microphone. Click the waveform to listen from that point, also with speed or reverse set.
- **Save** stores the edits with the sound. The file on disk is untouched. Edited sounds show an *Edited* badge, and **Restore original** removes all edits.
- **Export…** writes a new file (mp3, ogg, opus, wav, flac or m4a), which you can then add to the board as a separate sound.

#### Importing from the web

Run `./install.sh` once. On a site like [uwupad.me](https://uwupad.me), click the button that adds a sound (it opens a `soundpad://` link). On [myinstants.com](https://www.myinstants.com), open a sound's page and click *Add to Wave Link* (it opens a `wavelink://` link): the sound gets the name shown on the page. Your browser asks whether to open the link with PoundSad. The sound is downloaded, added and selected. You can also drag a link to an audio file, or the *Add to Wave Link* button, from the browser into the window.

Downloads go to `~/Music/soundboard` by default (your XDG music folder). You can change this in Settings → Downloads. Only http/https URLs are downloaded, up to 100 MB and 10 minutes per download, without overwriting existing files.

<a id="en-import-api"></a>

#### Receiving files from other apps

While PoundSad is running, other programs of your user can hand it files that are already on disk. They do it through a local socket in `$XDG_RUNTIME_DIR/poundsad/`. The [Nagare](https://github.com/ilkebabbaro/nagare) browser extension, which downloads audio and video from YouTube and Instagram, uses it from version 1.1.0: turn on "Invia a PoundSad" in its popup, or use the button next to a finished download, and the file goes straight into your sound board. By default the file is copied into your sound folder. The sound is then added and selected, and a notice says where it came from.

To try it from a terminal, run this in the project folder:

```sh
python3 -m soundboard.import_client ~/Downloads/clip.mp3
```

The protocol, for developers of other apps, is in [docs/IMPORT_PROTOCOL.md](docs/IMPORT_PROTOCOL.md).

#### Tray and start at login

Closing the window keeps PoundSad running in the tray (configurable), so shortcuts keep working. To quit, use **Quit** in the tray menu or press Ctrl+Q. Logging out, closing the terminal it was started from, or Ctrl+C there also quit cleanly (the internal sink, its links and the shortcuts are always removed). Launching PoundSad again while it is still starting brings up the same instance instead of a second one. In Settings → Startup you can enable **Start at login**, which writes an XDG autostart entry, and choose to start minimized to the tray.

[↑ Back to top](#top)

<a id="en-how"></a>

### How mic injection works

PoundSad injects sounds into the microphone stream using the PipeWire graph:

1. At startup it creates an internal null sink, `soundboard_inject` (`pactl load-module module-null-sink`). Every sound is played twice: once to your monitor device, and once into this sink.
2. It watches the graph with a long-running `pw-dump -m`.
3. For the source you selected (e.g. `easyeffects_source`), it finds every recording stream (`Stream/Input/Audio`) linked from that source, such as Discord or OBS. It then adds links from the internal sink's monitor ports to those streams' input ports (`pw-link`).
4. Links are reconciled on every graph change, so apps that start or stop recording are followed automatically. On exit, the links and the sink are removed.
5. The internal sink must never become your default output, or your desktop audio (games, browser) would be sent into the call. If the system picks it (for example when your only headset turns off), PoundSad switches back to your previous output. While no other output exists, it sends no sounds into the microphone and tells you once.

Your voice still flows through your filters untouched, and the sounds are added after them. There is no extra virtual device for you to select, so the default source is unchanged. Qt audio uses the PulseAudio backend through pipewire-pulse (`QT_AUDIO_BACKEND=pulseaudio`), because Easy Effects' "process all outputs" would otherwise capture the injection stream.

More details for contributors: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

[↑ Back to top](#top)

<a id="en-troubleshooting"></a>

### Troubleshooting

**Others don't hear the sounds**
- The microphone source in PoundSad must be the one your app records from. Check the input device in Discord, OBS, etc. The status line should say *Active in: &lt;app&gt;*. If it says *No app is recording*, the app is using another source or isn't recording right now.
- Discord's **Krisp noise suppression** can filter out sounds as "noise". Turn it off in Voice & Video → Noise suppression.
- Check the microphone volume slider in PoundSad, and that *Play into microphone* is on.
- If PoundSad says *No audio output is available*, connect or turn on an output device (headphones, speakers). Injection resumes by itself.

**A shortcut does nothing**
- Global shortcuts need **KDE Plasma** (KGlobalAccel). On other desktops the shortcut controls say *Not available on this system*.
- The key may be taken by KDE or another app. PoundSad refuses it and shows the owner. Pick another combination, or free it in System Settings → Shortcuts.
- Check that shortcuts are turned on (toolbar button), and that PoundSad is running (tray icon).

**No tray icon**
- On GNOME, install an AppIndicator/StatusNotifier extension. Without a tray, closing the window quits the app (Settings → Startup says so).
- With start at login, PoundSad waits a few seconds for the panel's tray to appear before giving up and showing the window.

**Sounds go to the wrong device**
- PoundSad sets `QT_AUDIO_BACKEND=pulseaudio` unless you have already set that variable yourself. Make sure your environment doesn't force another Qt audio backend.

[↑ Back to top](#top)

<a id="en-limitations"></a>

### Limitations

- On Linux, global shortcuts are KDE-only. There is no fallback for GNOME or the XDG GlobalShortcuts portal yet.
- Windows and macOS: playing into the microphone needs a virtual audio cable (see [Windows and macOS](#en-windows-macos)). These builds are new and have had little testing.
- Tested only on KDE Plasma 6 / Wayland / Bazzite. X11 and other desktops are untested.
- Requires pipewire-pulse (`pactl`). A pure PulseAudio system is not supported.
- `install.sh` and the autostart entry run `python3 -m soundboard` from the cloned folder, with the system `python3` unless `PYTHON=` (install) or a venv (autostart) says otherwise. There is no package yet.

[↑ Back to top](#top)

<a id="en-tests"></a>

### Running the tests

```sh
tests/run_all.sh
```

Each test is a plain script (no pytest). UI tests run offscreen with fake audio, router and hotkey backends. Run a single test with e.g. `python3 tests/test_ui_clicks.py`.

Some tests use the real audio stack: engine, router, video and the hotkeys end-to-end test. They **create temporary PipeWire null sinks** and a fake microphone, and register shortcuts under a separate test component. They refuse to run (SKIP) while PoundSad is open, so close the app to run everything. They never touch your real sounds, settings or shortcuts.

To regenerate the README screenshots (offscreen, with a demo library, safe while the app runs):

```sh
python3 tools/make_screenshots.py
```

[↑ Back to top](#top)

<a id="en-structure"></a>

### Project structure

```
soundboard/            the application package (python3 -m soundboard)
  app.py               entry point, wiring, single instance, CLI
  config.py            library + settings (~/.config/soundboard/config.json)
  audio_engine.py      decoding, PCM cache, voices, preview, export
  pipewire_router.py   internal sink + links into recording apps
  hotkeys.py           KDE KGlobalAccel integration
  web_import.py        soundpad://, wavelink:// and http(s) downloads
  import_server.py     local socket that receives files from other apps
  import_client.py     client of that socket (standard library only)
  waveform.py          waveform peaks for the editor
  tray.py, autostart.py
  i18n.py, locales/    translations
  ui/                  main window, views, panels, editor, theme
tests/                 test scripts + fakes
packaging/             .deb / .rpm / Arch packages and the AppImage (podman builds and tests)
tools/                 make_screenshots.py
data/                  app icon
docs/                  architecture notes, screenshots
install.sh             menu entry + soundpad:// and wavelink:// handler
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how the pieces fit together.

[↑ Back to top](#top)

<a id="en-contributing"></a>

### Contributing

Issues and pull requests are welcome. Please keep the dependencies to the standard library + PySide6, and don't block the GUI thread (use `QProcess` or bounded calls).

**Translations:** source strings in the code are English and are wrapped in `tr()`. A translation is a set of flat JSON files in `soundboard/locales/<lang>/*.json`, mapping English source strings to translated text (`{"Stop all": "Ferma tutto"}`), one file per area. Placeholders like `{name}` must be kept as they are. To add a language, create `soundboard/locales/<code>/` and add the code to `LANGUAGES` in `soundboard/i18n.py`. Italian (`it`) is the reference translation.

[↑ Back to top](#top)

<a id="en-license"></a>

### License

[MIT](LICENSE).

[↑ Back to top](#top)

<a id="en-disclaimer"></a>

### Disclaimer

PoundSad is an independent project. It is not affiliated with or endorsed by any product or site mentioned here. `soundpad://` and `wavelink://` links are supported only for compatibility with sites that offer them.

[↑ Back to top](#top)

---

<a id="italiano"></a>

## 🇮🇹 Italiano

**Una soundboard a bassa latenza che riproduce i suoni nel microfono. Su Linux non serve un microfono virtuale; le versioni per Windows e macOS sono [sperimentali](#it-windows-macos).**

PoundSad è un'app desktop PySide6 per PipeWire. I tuoi amici su Discord sentono i suoni mescolati alla tua voce. Tieni i filtri del microfono (per esempio Easy Effects) e non devi cambiare nessuna impostazione nelle app vocali.

Le schermate sono [in cima alla pagina](#top) e nella [sezione inglese](#english).

> **Stato:** progetto giovane, sviluppato e provato su una sola configurazione: **KDE Plasma 6 su Wayland, Bazzite (Fedora Atomic), PipeWire + WirePlumber**. Altri desktop e distribuzioni dovrebbero funzionare, tranne le scorciatoie globali, che richiedono KDE (vedi [Limiti](#it-limiti)).

**Indice:** [Funzionalità](#it-funzionalita) · [Requisiti](#it-requisiti) · [Installazione](#it-installazione) · [Uso](#it-uso) · [Come funziona l'iniezione nel microfono](#it-come) · [Risoluzione dei problemi](#it-problemi) · [Limiti](#it-limiti) · [Test](#it-test) · [Struttura del progetto](#it-struttura) · [Contribuire](#it-contribuire) · [Licenza](#it-licenza) · [Avvertenze](#it-avvertenze)

<a id="it-funzionalita"></a>

### Funzionalità

- **Soundboard** con vista a griglia e a elenco, ricerca e riordino trascinando. Ogni suono ha un'icona personalizzata: un'immagine a scelta, oppure un riquadro con l'iniziale del nome.
- **Trascina e rilascia** i file audio dal file manager (mp3, wav, ogg, opus, flac, m4a, aac, webm, …).
- **Funzionano anche i video** (mp4, mkv, mov, …). Viene riprodotta solo la traccia audio.
- **Regole di riproduzione**, globali e modificabili per singolo suono:
  - lo stesso suono di nuovo: *sovrapponi*, *riavvia* oppure *avvia/ferma*;
  - gli altri suoni: continuano a suonare, oppure *ferma gli altri*;
  - *ripetizione* continua fino allo stop, senza pause.
- **Bassa latenza.** Ogni suono viene decodificato una sola volta in PCM e tenuto in memoria. Ogni voce in riproduzione è un flusso PipeWire separato, e il mixaggio lo fa PipeWire.
- **Iniezione nel microfono senza microfono virtuale.** Scegli la sorgente da cui registrano già le tue app vocali (es. *Easy Effects Source*). PoundSad collega il suo audio a ogni app che registra da lì. Vedi [Come funziona l'iniezione nel microfono](#it-come).
- **Ascoltami:** scegli il dispositivo di uscita, con volumi separati per te e per il microfono.
- **Scorciatoie globali** tramite KGlobalAccel di KDE: riproduci e ferma per ogni suono, più *Ferma tutto* e *Pausa/Riprendi*. Funzionano anche mentre un gioco o un'altra finestra è in primo piano. I tasti già usati da KDE o da altre app vengono rifiutati, mai rubati.
- **Editor audio non distruttivo:** forma d'onda con zoom, maniglie di taglio, dissolvenza in entrata e in uscita, amplificazione, normalizzazione, anteprima solo in cuffia (mai nel microfono) ed esportazione in mp3 / ogg / opus / wav / flac / m4a. Il file originale non viene mai modificato.
- **Effetti nell'editor:** tono (±12 semitoni, stessa velocità), velocità (da 0,5× a 2×, stesso tono), inversione e un effetto con la sua intensità: eco, telefono, bassi potenziati, robot o distorsione.
- **Importazione dal web:** i pulsanti per aggiungere i suoni di siti come [uwupad.me](https://uwupad.me) aprono link `soundpad://`, e il pulsante *Add to Wave Link* di [myinstants.com](https://www.myinstants.com) apre un link `wavelink://`. PoundSad li gestisce entrambi. Puoi anche trascinare nella finestra un link a un file audio dal browser. I download finiscono in una cartella a tua scelta.
- **Importazione da altre app:** programmi come l'estensione per browser [Nagare](https://github.com/ilkebabbaro/nagare) possono mandare i loro download direttamente a PoundSad tramite un socket locale. Vedi [Ricevere file da altre app](#it-import-api).
- **Icona nell'area di notifica**, chiusura nell'area di notifica e avvio all'accesso facoltativo (ridotto a icona).
- **Istanza singola:** aprendo un link o rilanciando l'app, la finestra già aperta torna in primo piano.
- **Interfaccia in italiano e in inglese.** Segue la lingua del desktop, oppure puoi sceglierla nelle Impostazioni.

[↑ Torna su](#top)

<a id="it-requisiti"></a>

### Requisiti

| | |
|---|---|
| Sistema | Linux con **PipeWire**, **pipewire-pulse** e **WirePlumber** |
| Python | **3.10 o successivo** (provato con 3.15) |
| Binding Qt | **PySide6 con QtMultimedia** (provato con 6.12) |
| Strumenti | `ffmpeg`, `ffprobe`, `pactl`, `pw-dump`, `pw-link` |
| Desktop | **KDE Plasma 6** per le scorciatoie globali. Tutto il resto non dipende dal desktop. |

Perché Python 3.10: il codice richiede almeno la 3.9 (usa `str.removeprefix`), i test richiedono la 3.10, e comunque le versioni attuali di PySide6 (dalla 6.10 in poi) richiedono Python 3.10 o successivo.

Provato solo su KDE Plasma 6.8, Wayland, Bazzite (base Fedora 45), PipeWire 1.6, PySide6 6.12, Python 3.15. X11, GNOME e altre distribuzioni non sono stati provati. Le segnalazioni sono benvenute.

[↑ Torna su](#top)

<a id="it-installazione"></a>

### Installazione

#### Da un pacchetto

Ci sono pacchetti per Ubuntu 24.04+, Debian 13+, Fedora 43+ e Arch Linux, e un'[AppImage](#it-appimage) per Fedora Atomic, Bazzite e altri sistemi immutabili. I pacchetti contengono già la versione di PySide6 provata, e il gestore pacchetti installa tutto il resto:

| Distribuzione | Comando |
|---|---|
| Ubuntu / Debian | `sudo apt install ./poundsad_*.deb` |
| Fedora | `sudo dnf install ./poundsad-*.rpm` |
| Fedora Atomic / Bazzite | l'[AppImage](#it-appimage), niente da installare |
| Arch Linux | `sudo pacman -U poundsad-*.pkg.tar.zst` |

Poi avvia PoundSad dal menu delle applicazioni, oppure con `poundsad`. Per costruire i pacchetti da solo, lancia `packaging/build.sh` (serve podman). I dettagli sono in [packaging/README.md](packaging/README.md) (in inglese).

<a id="it-appimage"></a>

#### AppImage (Fedora Atomic, Bazzite e altri sistemi immutabili)

Scarica `PoundSad-<versione>-x86_64.AppImage`, poi:

- aprila con [Gear Lever](https://flathub.org/apps/it.mijorus.gearlever), che la aggiunge al menu delle applicazioni, oppure
- rendila eseguibile e avviala: `chmod +x PoundSad-*.AppImage && ./PoundSad-*.AppImage`.

Contiene la versione di PySide6 provata e usa Python (3.11 o successivo), `ffmpeg`, `pactl` e gli strumenti PipeWire del sistema, che Fedora Kinoite e Bazzite includono già. I link `soundpad://` e `wavelink://` richiedono la voce di menu. Se l'avvio all'accesso è attivo e sposti o rinomini il file (può farlo anche Gear Lever), chiudi PoundSad e avvialo una volta dalla nuova posizione: l'avvio all'accesso si aggiorna (con la 0.5.0, invece, disattiva e riattiva l'opzione).

Evita di aggiungere il `.rpm` al sistema con `rpm-ostree`: la [documentazione di Bazzite](https://docs.bazzite.gg/Installing_and_Managing_Software/rpm-ostree/) lo indica come ultima risorsa, perché i pacchetti aggiunti così rallentano gli aggiornamenti di sistema e possono bloccarli.

<a id="it-windows-macos"></a>

#### Windows e macOS (sperimentale)

C'è un programma di installazione per Windows 10/11 (x64, `PoundSad-<versione>-windows-x64-setup.exe`) e un'immagine disco per macOS (`PoundSad-<versione>-macos-<arm64|x86_64>.dmg`). Contengono già Python, Qt e ffmpeg, e **non installano nessun driver**. Come costruirli è spiegato in [packaging/desktop/README.md](packaging/desktop/README.md) (in inglese).

Cosa cambia rispetto a Linux:

- **Microfono.** Windows e macOS non permettono a un'app di aggiungere audio al microfono di un'altra app, e solo un driver può creare un nuovo microfono. Per questo PoundSad riproduce la "copia per il microfono" dei suoni in un **cavo audio virtuale** che installi tu, gratis: [VB-CABLE](https://vb-audio.com/Cable/) su Windows, [BlackHole](https://existential.audio/blackhole/) su macOS (funzionano anche Voicemeeter e Loopback). PoundSad trova il cavo da solo. In Discord scegli come microfono il lato di registrazione del cavo (`CABLE Output`, `BlackHole 2ch`) e in PoundSad scegli il tuo microfono vero in **La tua voce**: viene mescolato nel cavo, così gli altri sentono te e i suoni insieme. Senza cavo tutto il resto funziona. Per OBS il cavo non serve: aggiungi PoundSad con *Cattura audio applicazione*.
- Le **scorciatoie globali** usano le funzioni del sistema (`RegisterHotKey` su Windows, gli hot key Carbon su macOS). KDE non serve. Se un tasto è già preso da un'altra app, lo stato della scorciatoia lo segnala.
- L'**avvio all'accesso** è una voce `Run` nel registro (Windows) o un LaunchAgent (macOS). I link `soundpad://` funzionano dopo l'installazione (su Windows li registra l'installer). I link `wavelink://` lì non vengono registrati, perché appartengono all'app Wave Link di Elgato: trascina invece nella finestra il pulsante *Add to Wave Link*.
- **Editor.** Tono e velocità usano `asetrate`+`atempo` di ffmpeg invece di rubberband (le build di ffmpeg incluse non lo hanno): funzionano, con una qualità un po' più bassa.
- Gli installer non sono ancora firmati. Windows SmartScreen chiede conferma (*Ulteriori informazioni → Esegui comunque*). Su macOS, la prima volta: da macOS 15 in poi, apri l'app, poi vai in *Impostazioni di Sistema → Privacy e sicurezza* e fai clic su *Apri comunque*; su macOS 14, fai clic destro sull'app e scegli *Apri*.

Il resto di questa sezione installa dai sorgenti.

#### 1. Dipendenze

**Fedora Workstation / spin KDE:**

```sh
sudo dnf install python3-pyside6 ffmpeg-free pipewire-utils pulseaudio-utils
```

Il pacchetto `ffmpeg-free` di Fedora basta per i formati più comuni. Per AAC/m4a e alcuni codec video installa invece l'`ffmpeg` completo di RPM Fusion.

**Bazzite / Fedora Atomic (Kinoite, Aurora, …):** `ffmpeg`, `pactl` e gli strumenti PipeWire di solito ci sono già. Per avere PySide6 senza aggiungere pacchetti al sistema:

```sh
pip install --user PySide6
```

**Altre distribuzioni:** installa ffmpeg, gli strumenti PipeWire (`pw-dump`, `pw-link`) e `pactl` (spesso in `pulseaudio-utils` o `libpulse`) con il gestore pacchetti, poi:

```sh
pip install --user PySide6
```

Alcune distribuzioni bloccano `pip install --user` (Debian/Ubuntu: "externally-managed-environment"). Lì usa il pacchetto PySide6 della distribuzione, se include QtMultimedia, oppure un ambiente virtuale: `python3 -m venv ~/.venvs/poundsad && ~/.venvs/poundsad/bin/pip install PySide6`. In quel caso avvia l'app con il `python3` del venv e installa con `PYTHON=~/.venvs/poundsad/bin/python3 ./install.sh`, così la voce di menu lo usa (di default chiama il `python3` del PATH di sistema).

> Nota: il pacchetto pip di PySide6 include le proprie librerie FFmpeg per QtMultimedia. I comandi `ffmpeg`/`ffprobe` servono comunque per le modifiche audio, i video, la forma d'onda e l'esportazione.

#### 2. Scarica PoundSad

```sh
git clone https://github.com/LeoOme/PoundSad.git
cd PoundSad
./install.sh        # facoltativo: voce di menu + gestore dei link soundpad:// e wavelink://
python3 -m soundboard
```

Il pacchetto Python si chiama `soundboard`. Avvialo dalla cartella clonata.

`install.sh` non richiede i permessi di root. Lo script:

- aggiunge l'app al menu delle applicazioni (`~/.local/share/applications/soundboard.desktop`, icona in `~/.local/share/icons`);
- registra PoundSad come gestore dei link `soundpad://` e `wavelink://` (`xdg-mime`);
- se l'avvio all'accesso è già attivo, riscrive quella voce perché punti alla cartella attuale.

Imposta `PYTHON=/percorso/di/python` per usare un interprete specifico (venv, pyenv) nella voce di menu. `install.sh` avvisa se l'interprete non riesce a importare PySide6. L'avvio all'accesso usa l'interprete con cui gira l'app.

Se sposti la cartella, rilancia `./install.sh`. Per disinstallare, elimina quei due file e le righe `x-scheme-handler/soundpad` e `x-scheme-handler/wavelink` in `~/.config/mimeapps.list`. I suoni e le impostazioni sono in `~/.config/soundboard/`.

Non c'è ancora un pacchetto pip: `pyproject.toml` contiene solo i metadati.

[↑ Torna su](#top)

<a id="it-uso"></a>

### Uso

#### Aggiungere e riprodurre i suoni

- **Aggiungere suoni:** trascina file audio o video dal file manager nella finestra, oppure usa **Aggiungi suoni** (Ctrl+O).
- **Clic** su un suono per selezionarlo. Il pannello dei dettagli a destra mostra nome, icona, volume, modalità di riproduzione, ripetizione, scorciatoie e **Modifica audio…**.
- **Doppio clic** su un suono (o Invio) per riprodurlo. Nella vista a elenco ogni riga ha anche un pulsante di riproduzione.
- **Ferma tutto:** il pulsante nella barra in alto, oppure Esc.
- **Pausa/Riprendi:** il pulsante nella barra in alto (o il menu del tray) mette in pausa i suoni in riproduzione nel punto in cui sono, e li riprende da lì. Un suono avviato mentre gli altri sono in pausa suona normalmente, e i suoni in pausa mostrano il simbolo di pausa. Quando non suona niente, lo stesso pulsante (e la sua scorciatoia) fa ripartire l'ultimo suono.
- **Timeline:** la barra sopra i suoni mostra a che punto è il suono selezionato. Cliccala o trascinala per andare avanti e indietro (anche in quello che sentono gli altri); il salto avviene quando rilasci il mouse. Se suonano più suoni insieme, si sposta solo quello selezionato.
- **Icona:** clicca l'icona nel pannello dei dettagli, oppure trascina un'immagine su un suono. Senza immagine viene disegnato un riquadro con l'iniziale.
- **Riordinare:** trascina i suoni nella griglia. La **ricerca** (Ctrl+F) filtra mentre scrivi.
- Clic destro su un suono per altre azioni (modifica, cambia icona, elimina, …).

#### Configurare il microfono

1. Attiva **Suona nel microfono** (barra in basso o Impostazioni → Microfono).
2. In **Sorgente microfono** scegli **la stessa sorgente da cui registra la tua app vocale**. Se usi Easy Effects, scegli *Easy Effects Source* e imposta la stessa sorgente in Discord/OBS (oppure lasciali su *Predefinito*, se è la tua sorgente predefinita).
3. Lo stato mostra quali app ricevono i suoni, per esempio *Attivo su: Discord*. Le app che iniziano a registrare dopo vengono collegate automaticamente.

**Ascoltami** riproduce i suoni sul tuo dispositivo di uscita. Scegli il dispositivo nelle Impostazioni. Tu e il microfono avete volumi separati.

#### Scorciatoie globali (KDE Plasma)

Nel pannello dei dettagli clicca il campo della scorciatoia (o la riga della scorciatoia sotto un riquadro), poi premi una combinazione di tasti, per esempio `Alt+F12`. Ogni suono può avere un tasto per *riprodurre* e uno per *fermare*, e nelle Impostazioni ci sono un tasto per *Ferma tutto* e uno per *Pausa/Riprendi* (lo stesso tasto mette in pausa e riprende). I tasti già usati da KDE o da un'altra app vengono rifiutati, indicando chi li usa. Vengono rifiutati anche Invio, Tab e Spazio senza Ctrl, Alt o Meta, perché tutte le app li usano per muoversi con la tastiera. Le scorciatoie compaiono anche in Impostazioni di sistema → Scorciatoie, e le modifiche fatte lì vengono riprese da PoundSad. Un pulsante nella barra in alto attiva o disattiva tutte le scorciatoie.

Le scorciatoie funzionano solo mentre PoundSad è in esecuzione. Usa l'area di notifica e l'avvio all'accesso per averle sempre disponibili. Se PoundSad va in crash o viene terminato, i suoi tasti vengono liberati automaticamente, così non restano bloccati in tutto il sistema.

#### Editor audio

Scegli **Modifica audio…** nel pannello dei dettagli o nel menu del clic destro.

- Trascina le maniglie per tagliare, e i cursori per la dissolvenza in entrata e in uscita. L'amplificazione va da −20 a +20 dB, e la normalizzazione porta il picco a −1 dBFS.
- La scheda **Effetti** cambia il tono (in semitoni, la velocità resta), la velocità (il tono resta) e il verso (**Inverti**), e aggiunge un effetto: eco, telefono, bassi potenziati, robot o distorsione, con la sua intensità. Un pallino sulla scheda indica che ci sono effetti attivi. Quando la velocità o l'eco cambiano la durata, l'intestazione mostra la durata del risultato accanto a quella originale.
- **Anteprima** riproduce il risultato solo sulla tua uscita di ascolto, mai nel microfono. Clicca sulla forma d'onda per ascoltare da quel punto, anche con velocità o inversione.
- **Salva** memorizza le modifiche insieme al suono. Il file su disco non viene toccato. I suoni modificati mostrano l'etichetta *Modificato*, e **Ripristina originale** rimuove tutte le modifiche.
- **Esporta…** scrive un nuovo file (mp3, ogg, opus, wav, flac o m4a), che puoi poi aggiungere alla soundboard come suono separato.

#### Importare dal web

Lancia `./install.sh` una volta. Su un sito come [uwupad.me](https://uwupad.me) clicca il pulsante che aggiunge un suono (apre un link `soundpad://`). Su [myinstants.com](https://www.myinstants.com) apri la pagina di un suono e clicca *Add to Wave Link* (apre un link `wavelink://`): il suono prende il nome mostrato nella pagina. Il browser chiede se aprire il link con PoundSad. Il suono viene scaricato, aggiunto e selezionato. Puoi anche trascinare nella finestra dal browser un link a un file audio, o il pulsante *Add to Wave Link*.

I download finiscono in `~/Musica/soundboard` (la cartella Musica XDG). Puoi cambiarla in Impostazioni → Download. Vengono scaricati solo URL http/https, fino a 100 MB e 10 minuti per download, senza sovrascrivere i file esistenti.

<a id="it-import-api"></a>

#### Ricevere file da altre app

Mentre PoundSad è aperto, altri programmi del tuo utente possono passargli file che sono già sul disco. Lo fanno tramite un socket locale in `$XDG_RUNTIME_DIR/poundsad/`. L'estensione per browser [Nagare](https://github.com/ilkebabbaro/nagare), che scarica audio e video da YouTube e Instagram, lo usa dalla versione 1.1.0: attiva «Invia a PoundSad» nel suo popup, oppure usa il pulsante accanto a un download finito, e il file arriva direttamente nella tua soundboard. Di norma il file viene copiato nella tua cartella dei suoni. Il suono viene poi aggiunto e selezionato, e un avviso dice da dove arriva.

Per provarlo dal terminale, lancia questo nella cartella del progetto:

```sh
python3 -m soundboard.import_client ~/Scaricati/clip.mp3
```

Il protocollo, per chi sviluppa altre app, è in [docs/IMPORT_PROTOCOL.md](docs/IMPORT_PROTOCOL.md) (in inglese).

#### Area di notifica e avvio all'accesso

Chiudendo la finestra PoundSad resta attivo nell'area di notifica (configurabile), così le scorciatoie continuano a funzionare. Per uscire usa **Esci** nel menu dell'icona oppure Ctrl+Q. Anche il logout, la chiusura del terminale da cui è stato avviato o Ctrl+C lì chiudono l'app in modo pulito (il sink interno, i suoi collegamenti e le scorciatoie vengono sempre rimossi). Rilanciando PoundSad mentre si sta ancora avviando torna in primo piano la stessa istanza, invece di aprirne una seconda. In Impostazioni → Avvio puoi attivare **Avvia all'accesso**, che crea una voce di avvio automatico XDG, e scegliere di partire ridotto nell'area di notifica.

[↑ Torna su](#top)

<a id="it-come"></a>

### Come funziona l'iniezione nel microfono

PoundSad inserisce i suoni nel flusso del microfono usando il grafo di PipeWire:

1. All'avvio crea un sink nullo interno, `soundboard_inject` (`pactl load-module module-null-sink`). Ogni suono viene riprodotto due volte: una sul tuo dispositivo di ascolto e una in questo sink.
2. Osserva il grafo con un `pw-dump -m` sempre attivo.
3. Per la sorgente scelta (es. `easyeffects_source`) trova ogni flusso di registrazione (`Stream/Input/Audio`) collegato a quella sorgente, come Discord o OBS. Poi aggiunge collegamenti dalle porte monitor del sink interno alle porte di ingresso di quei flussi (`pw-link`).
4. I collegamenti vengono aggiornati a ogni cambiamento del grafo, quindi le app che iniziano o smettono di registrare vengono seguite automaticamente. All'uscita, i collegamenti e il sink vengono rimossi.
5. Il sink interno non deve mai diventare la tua uscita predefinita, altrimenti l'audio del desktop (giochi, browser) finirebbe nella chiamata. Se il sistema lo sceglie (per esempio quando si spegne la tua unica cuffia), PoundSad torna all'uscita precedente. Finché non c'è nessun'altra uscita non invia suoni nel microfono e te lo segnala una volta.

La tua voce passa dai filtri come sempre, e i suoni vengono aggiunti dopo. Non c'è un dispositivo virtuale in più da selezionare, quindi la sorgente predefinita non cambia. L'audio di Qt usa il backend PulseAudio tramite pipewire-pulse (`QT_AUDIO_BACKEND=pulseaudio`), perché altrimenti l'opzione "elabora tutte le uscite" di Easy Effects catturerebbe il flusso destinato al microfono.

Altri dettagli per chi contribuisce: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (in inglese).

[↑ Torna su](#top)

<a id="it-problemi"></a>

### Risoluzione dei problemi

**Gli altri non sentono i suoni**
- La sorgente microfono in PoundSad deve essere quella da cui registra la tua app. Controlla il dispositivo di ingresso in Discord, OBS, ecc. La riga di stato dovrebbe dire *Attivo su: &lt;app&gt;*. Se dice *Nessuna app sta registrando*, l'app usa un'altra sorgente o non sta registrando in quel momento.
- La **soppressione del rumore Krisp** di Discord può eliminare i suoni come se fossero "rumore". Disattivala in Voce e video → Soppressione del rumore.
- Controlla il volume del microfono in PoundSad e che *Suona nel microfono* sia attivo.
- Se PoundSad dice *Nessuna uscita audio disponibile*, collega o accendi un dispositivo di uscita (cuffie, casse). L'invio dei suoni riprende da solo.

**Una scorciatoia non fa niente**
- Le scorciatoie globali richiedono **KDE Plasma** (KGlobalAccel). Sugli altri desktop i controlli delle scorciatoie indicano che non sono disponibili su questo sistema.
- Il tasto potrebbe essere già usato da KDE o da un'altra app. PoundSad lo rifiuta e mostra chi lo usa. Scegli un'altra combinazione, oppure liberala in Impostazioni di sistema → Scorciatoie.
- Controlla che le scorciatoie siano attive (pulsante nella barra in alto) e che PoundSad sia in esecuzione (icona nell'area di notifica).

**Nessuna icona nell'area di notifica**
- Su GNOME installa un'estensione AppIndicator/StatusNotifier. Senza area di notifica, chiudendo la finestra l'app si chiude (Impostazioni → Avvio lo segnala).
- Con l'avvio all'accesso, PoundSad aspetta qualche secondo che compaia l'area di notifica del pannello, poi rinuncia e mostra la finestra.

**I suoni escono dal dispositivo sbagliato**
- PoundSad imposta `QT_AUDIO_BACKEND=pulseaudio`, a meno che tu non abbia già impostato quella variabile. Controlla che il tuo ambiente non imponga un altro backend audio di Qt.

[↑ Torna su](#top)

<a id="it-limiti"></a>

### Limiti

- Su Linux le scorciatoie globali funzionano solo con KDE. Non c'è ancora un'alternativa per GNOME o per il portale XDG GlobalShortcuts.
- Windows e macOS: per riprodurre nel microfono serve un cavo audio virtuale (vedi [Windows e macOS](#it-windows-macos)). Queste versioni sono nuove e poco provate.
- Provato solo su KDE Plasma 6 / Wayland / Bazzite. X11 e gli altri desktop non sono stati provati.
- Serve pipewire-pulse (`pactl`). Un sistema con solo PulseAudio non è supportato.
- `install.sh` e la voce di avvio automatico eseguono `python3 -m soundboard` dalla cartella clonata, con il `python3` di sistema salvo `PYTHON=` (installazione) o un venv (avvio automatico). Non c'è ancora un pacchetto.

[↑ Torna su](#top)

<a id="it-test"></a>

### Eseguire i test

```sh
tests/run_all.sh
```

Ogni test è uno script normale (niente pytest). I test dell'interfaccia girano fuori schermo, con motore audio, router e scorciatoie finti. Per un singolo test: per esempio `python3 tests/test_ui_clicks.py`.

Alcuni test usano il vero sistema audio: motore, router, video e il test completo delle scorciatoie. **Creano sink nulli PipeWire temporanei** e un microfono finto, e registrano le scorciatoie sotto un componente di test separato. Non partono (SKIP) mentre PoundSad è aperto, quindi chiudi l'app per eseguirli tutti. Non toccano mai i tuoi suoni, le tue impostazioni o le tue scorciatoie.

Per rigenerare le schermate del README (fuori schermo, con una libreria dimostrativa, anche mentre l'app è aperta):

```sh
python3 tools/make_screenshots.py
```

[↑ Torna su](#top)

<a id="it-struttura"></a>

### Struttura del progetto

```
soundboard/            il pacchetto dell'app (python3 -m soundboard)
  app.py               punto d'ingresso, collegamenti, istanza singola, riga di comando
  config.py            libreria + impostazioni (~/.config/soundboard/config.json)
  audio_engine.py      decodifica, cache PCM, voci, anteprima, esportazione
  pipewire_router.py   sink interno + collegamenti alle app che registrano
  hotkeys.py           integrazione con KGlobalAccel di KDE
  web_import.py        download soundpad://, wavelink:// e http(s)
  import_server.py     socket locale che riceve file da altre app
  import_client.py     client di quel socket (solo libreria standard)
  waveform.py          picchi della forma d'onda per l'editor
  tray.py, autostart.py
  i18n.py, locales/    traduzioni
  ui/                  finestra principale, viste, pannelli, editor, tema
tests/                 script di test + oggetti finti
packaging/             pacchetti .deb / .rpm / Arch e AppImage (build e test con podman)
tools/                 make_screenshots.py
data/                  icona dell'app
docs/                  note sull'architettura, schermate
install.sh             voce di menu + gestore soundpad:// e wavelink://
```

Vedi [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (in inglese) per capire come si collegano i pezzi.

[↑ Torna su](#top)

<a id="it-contribuire"></a>

### Contribuire

Segnalazioni e pull request sono benvenute. Per favore limita le dipendenze alla libreria standard + PySide6 e non bloccare il thread dell'interfaccia (usa `QProcess` o chiamate con un limite di tempo).

**Traduzioni:** i testi nel codice sono in inglese e passano da `tr()`. Una traduzione è un insieme di file JSON piatti in `soundboard/locales/<lingua>/*.json`, che associano il testo inglese alla traduzione (`{"Stop all": "Ferma tutto"}`), un file per area. I segnaposto come `{name}` vanno lasciati invariati. Per aggiungere una lingua crea `soundboard/locales/<codice>/` e aggiungi il codice a `LANGUAGES` in `soundboard/i18n.py`. L'italiano (`it`) è la traduzione di riferimento.

[↑ Torna su](#top)

<a id="it-licenza"></a>

### Licenza

[MIT](LICENSE).

[↑ Torna su](#top)

<a id="it-avvertenze"></a>

### Avvertenze

PoundSad è un progetto indipendente. Non è affiliato né approvato da alcun prodotto o sito citato qui. I link `soundpad://` e `wavelink://` sono supportati solo per compatibilità con i siti che li offrono.

[↑ Torna su](#top)
