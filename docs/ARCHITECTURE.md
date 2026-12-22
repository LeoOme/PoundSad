# PoundSad architecture

This document is for contributors. It explains how the modules fit together, how audio flows
through PipeWire, which thread does what, and the conventions that keep the app responsive.
For installation and usage see the [README](../README.md).

## Principles

- **Stack:** Python ≥ 3.10, PySide6 (QtWidgets, QtMultimedia, QtNetwork, QtDBus on Linux) and the standard
  library. No numpy and no other pip dependencies. External tools: `ffmpeg`/`ffprobe`, `pactl`,
  `pw-dump`, `pw-link`.
- **Never block the GUI thread.** External commands run in `QProcess` (asynchronous), or as short
  `subprocess` calls with a strict deadline. Graph changes are debounced.
- **Internal identifiers stay `soundboard`.** The user-visible name is `APP_NAME = "PoundSad"`
  (`soundboard/__init__.py`). The package name, the config dir `~/.config/soundboard`, the desktop
  file id, the KGlobalAccel component and the PipeWire sink name all stay `soundboard`, so
  existing sounds, settings and shortcuts keep working.
- **Language:** code, comments and identifiers are English. UI strings are English source
  strings wrapped in `tr()` (see [i18n](#i18n)).

## Modules

```
soundboard/
  __init__.py          APP_NAME, __version__
  __main__.py          python3 -m soundboard -> app.main()
  app.py               QApplication, wiring of all components, single instance, CLI, signals
  config.py            Sound / Settings dataclasses, Library (persistent JSON), validation
  audio_engine.py      decoding, PCM cache, voices (QAudioSink), policies, preview, export
  platform_support.py  which OS, per-OS paths (config, runtime dir), bundled ffmpeg, app command
  pipewire_router.py   internal null sink, graph monitoring, links into recording apps (Linux)
  device_router.py     virtual-cable output + microphone passthrough (Windows, macOS)
  hotkeys.py           KDE KGlobalAccel over D-Bus, kept in sync with the Library (Linux)
  hotkeys_native.py    RegisterHotKey (Windows) / Carbon hot keys (macOS), same API
  web_import.py        soundpad://, wavelink:// and http(s) downloads into the library
  import_server.py     local import socket: other apps (Nagare...) hand over files on disk
  import_client.py     stdlib-only client of that socket (+ small CLI), copyable by other apps
  waveform.py          asynchronous waveform peaks for the editor (ffmpeg)
  tray.py              system tray icon, close to tray, --minimized start
  autostart.py         start at login: XDG entry / Run key / LaunchAgent (no Qt; small CLI)
  i18n.py              tr(), language selection, JSON catalogs
  locales/<lang>/      translations, one flat JSON file per area
  ui/
    theme.py           dark palette and application style sheet
    icons.py           sound icons (image or letter tile) and QPainter-drawn UI symbols
    widgets.py         toggle switch, segmented control, status label, icon buttons, ...
    sound_views.py     SoundModel, filter proxy, grid/list delegates and views
    panels.py          OutputController, detail panel, Settings page
    timeline.py        playback position of the selected sound, click/drag to seek
    hotkey_edit.py     key-combination capture widget, keycaps, HotkeyBridge
    dialogs.py         file pickers, confirmations, "Edit sound" dialog
    editor.py          AudioEditorDialog (waveform, trim, fades, gain, normalize)
    main_window.py     MainWindow: sidebar, views, detail panel, settings, bottom bar, toasts
```

## Wiring and data flow

`app.build()` creates the components in this order and connects them:

```
Library ──settings_changed──► sync_router_target ──► PipeWireRouter.set_target_source()
   │                                                        │
   │                                   sink_ready_changed ──┴──► AudioEngine.set_inject_sink_ready()
   ▼
AudioEngine(library) ◄── trigger/stop ── MainWindow / HotkeyController / TrayController
   │ playing_changed, error
   ▼
MainWindow(library, engine, router, hotkeys)  ◄── WebImporter (started/finished/failed → toasts)
```

- **`Library`** is the single source of truth for sounds and settings. UI code reads
  `library.settings` freely but changes it only through `update_settings(**fields)` and
  `update_sound(id, **fields)`. These validate the values and emit `settings_changed` /
  `sounds_changed`, which the engine, router, hotkeys and views react to.
- **`AudioEngine`** reacts to `settings_changed` (volumes apply live to running voices, outputs
  are enabled or disabled) and to `sounds_changed` (cached PCM is invalidated when a path or an
  edit changes).
- **`OutputController`** (`ui/panels.py`) is the single place that turns output-related UI actions
  (monitor, mic, devices, policies, download folder) into library settings and router calls. It
  also computes the mic-injection status text.
- **`HotkeyController`** watches the library and keeps KDE's bindings in sync. Key presses call
  `engine.trigger(id)` (so the play policies apply), `engine.stop(id)`, `engine.stop_all()` or
  `engine.toggle_pause()`.

### Startup and shutdown

`app.main()` → `launch()`:

1. Language: `i18n.init(library.settings.language)` runs before any UI text is created.
2. The router starts (unless `SOUNDBOARD_NO_ROUTER=1`), then the hotkeys, the main window and the
   web importer are created.
3. A `QLocalServer` listens for other instances, and the tray controller starts. With
   `--minimized`, the *start minimized* setting and an available tray, only the tray icon is shown.
4. `SIGINT`/`SIGTERM` request a normal quit. A 250 ms timer lets Python run signal handlers.

`Components.shutdown()` is idempotent and runs on `aboutToQuit`. It removes the tray icon, aborts
downloads (deleting `.part` files), deactivates the global shortcuts, stops the engine, removes
the router's links and sink, and flushes the config.

### Single instance and command line

```
python3 -m soundboard [--minimized] [soundpad://sound/url/<url> | wavelink://sound/load?url=<url> | <http(s) url>]
```

If an instance is already running, the new process connects to the local socket
`$XDG_RUNTIME_DIR/soundboard-single-instance` (per user, mode 0700; only without a usable
`XDG_RUNTIME_DIR` the bare name, which Qt puts in the shared temp dir) and sends one
newline-terminated message: `show`, `open <uri>`, `ping` or `quit`. Then it exits.
`python3 -m soundboard --quit` sends `quit` (the running instance quits normally, as from the
tray) and exits at once without a GUI, also when nothing runs; the Windows installer and
uninstaller use it before replacing files. The running instance shows its window and imports the link.
If no instance answers, the process takes an exclusive `flock` on
`$XDG_RUNTIME_DIR/soundboard-single-instance.lock`. A launch that finds the lock taken (an
instance is still starting) keeps retrying the socket for up to 15 s instead of starting a
second instance. SIGINT, SIGTERM, SIGHUP and SIGQUIT quit without asking any window, so the
cleanup always runs.

Environment variables for tests:

| Variable | Effect |
|---|---|
| `SOUNDBOARD_INSTANCE_ID=<id>` | uses the socket `soundboard-single-instance-<id>` |
| `SOUNDBOARD_NO_ROUTER=1` | does not start the PipeWire router (no sink, no links) |
| `SOUNDBOARD_HOTKEY_COMPONENT=<name>` | registers shortcuts under another KGlobalAccel component |
| `SOUNDBOARD_LANG=it\|en` | forces the UI language |

## Configuration (`config.py`)

- Stored in `$XDG_CONFIG_HOME/soundboard/config.json` (default `~/.config/soundboard/`). Writes are
  atomic (temporary file + `os.replace`) and debounced. Pending changes are flushed on
  `aboutToQuit` or by `Library.flush()`.
- Unknown or missing JSON keys never break loading, so the format is forward and backward
  compatible. Unknown keys written by a newer version are preserved on save: top-level ones,
  those inside `settings` and those of each sound entry (dropped with the sound when it is
  removed; known keys always win). A `version` newer than `CONFIG_VERSION` is kept as is, with
  one warning on stderr.
- Icons chosen by the user are copied, scaled to at most 256 px, as PNG to
  `~/.config/soundboard/icons/<sound_id>.png`, so they survive the original image moving.
- `Sound` fields: `id`, `name`, `path`, `icon`, `volume`, the per-sound policy overrides
  `play_mode` and `stop_others` (`None` = follow the global setting), `loop`, `hotkey_play`,
  `hotkey_stop`, and the edit fields (see [Edit pipeline](#edit-pipeline)).
- `Settings` hold the view mode, the global policies (`other_sounds_policy`: overlap/stop;
  `same_sound_policy`: overlap/restart/stop), the monitor and mic outputs (enabled, device or
  source, volume), the shortcuts (`hotkeys_enabled`, `hotkey_stop_all`, `hotkey_pause`), the download folder, the
  tray and startup options, and `language`.
- `effective_play_mode(id)` / `effective_stop_others(id)` resolve per-sound overrides against
  the global settings. The engine uses them on every trigger.
- Supported extensions: `SUPPORTED_AUDIO_EXTS`, `SUPPORTED_VIDEO_EXTS` (only the audio track is
  used) and `SUPPORTED_IMAGE_EXTS`.

## Audio engine (`audio_engine.py`)

### Decoding and cache

- Each sound is decoded once to raw PCM, 48 kHz stereo s16le. Unedited sounds use `QAudioDecoder`
  (FFmpeg backend), with an `ffmpeg` subprocess as fallback. Video files and edited sounds always
  go through ffmpeg.
- PCM is kept in an LRU cache (`QByteArray`, about 300 MB). Every library sound is pre-decoded in
  the background, at most two at a time. A sound is limited to 15 minutes.

### Voices

- A *voice* is one `QAudioSink` per enabled output (monitor and/or mic) in pull mode. Each reads
  its own `QBuffer` over the shared cached bytes (implicitly shared, not copied). PipeWire mixes
  the streams, so there is no mixing in Python. There are at most 32 voices.
- Looping voices read from a tiny `QIODevice` that wraps its read position, so a loop never
  re-creates the sink and has no gap.
- A voice ends when its sink goes idle *and* its device is at the end. An idle state with data
  left is an underrun and is ignored. The sink is deleted a little later (`DRAIN_MS`), so the
  last milliseconds queued in the server are not cut. A watchdog cleans up stuck voices.
- Pause: `pause_all()` suspends the sinks of the voices playing at that moment (`QAudioSink.suspend`:
  the stream is corked, its position and queued data are kept) and `resume_all()` resumes them;
  `toggle_pause()` is what the button, the tray and the shortcut call, `paused_changed` tells the
  UI. A paused sink has no watchdog deadline; it gets a new one from the data left at resume.
  Voices started while paused play normally; a sound still decoding when pausing starts at
  resume. The editor preview is not paused. With nothing playing or paused, `toggle_pause()`
  replays the last sound triggered in this session. `paused_ids()` (sounds whose every voice is
  paused) and `pause_state_changed` let the board draw a pause mark on paused tiles.
- Timeline: `playback_position(id)` gives (position, length) of the sound's newest voice, from a
  clock kept in the GUI thread (`_VoiceClock`; the sinks live in other threads). `seek(id, ms)`
  replaces that voice with a new one starting at the offset, so monitor and mic jump together and
  no old queued audio is heard; there is no `playing_changed`. A paused voice stays paused: its
  new sinks are started by `resume_all()`. `ui/timeline.py` polls the position every 50 ms, only
  while the selected sound plays and the window is visible, and seeks when the mouse is released.
- Volume: `sound.volume × output volume`, mapped through Qt's cubic volume curve, the same
  perceptual curve PipeWire and the Plasma volume applet use.
- The *mic copy* of a voice is played only into the internal sink (`soundboard_inject`), and only
  while the router reports it ready (`set_inject_sink_ready`). Otherwise Qt would silently fall
  back to the default output, the user's headphones.

### Audio backend

`app.py` and `audio_engine.py` set `QT_AUDIO_BACKEND=pulseaudio` (unless the user already set
it) before QtMultimedia is first used. Qt's native PipeWire backend only sets the deprecated
`node.target`, and Easy Effects with "process all outputs" then moves every stream into its own
sink, so the mic copy would never reach `soundboard_inject`. Through pipewire-pulse, Qt sets
`target.object`, which is respected. The FFmpeg hardware-decoder probe is disabled too
(`QT_FFMPEG_*_HW_DEVICE_TYPES`), because it costs about half a second on first use.

### Threading

- The `AudioEngine` object (API, bookkeeping, decoding jobs) lives in the GUI thread.
  `is_playing()` and `playing_ids()` are answered synchronously from that bookkeeping.
- The sinks live in a few dedicated worker `QThread`s (`PLAYBACK_THREADS`, round robin). The
  backend feeds pull-mode sinks from a timer in the sink's thread. With sinks on the GUI thread,
  any GUI stall longer than the sink buffer caused audible gaps. In a worker the feeding is pure
  C++ and doesn't need the GIL. `QAudioSink.start()` is synchronous (a server round trip of
  about 12–30 ms), so several workers let the monitor and mic sinks of a voice, and rapid clicks,
  start in parallel.
- Decoding, waveform extraction, export and every PipeWire/KDE command run in `QProcess`. The
  waveform reducer processes at most a bounded slice per event-loop turn.
- Measured latency from trigger to sound is about 20–30 ms. The sink buffer is 150 ms: smaller
  buffers underrun while other streams are being created.

### Policies

On `trigger(id)`, the engine resolves the effective play mode for the sound:

- `overlap`: a new voice starts next to the running ones;
- `restart`: running voices of that sound stop, and a new one starts;
- `stop`: toggle, so if the sound is playing it stops, otherwise it starts.

If `stop_others` applies, all other sounds stop first. `stop_all()` stops everything, including
the editor preview. Paused sounds count as playing for these policies: `restart` replaces a
paused voice with a new one, `stop` stops it, and `stop_all()` also ends the pause.

## PipeWire routing (`pipewire_router.py`)

The goal is to inject sounds into the real microphone stream, without a virtual microphone for
the user to select.

1. **Internal sink.** `pactl load-module module-null-sink sink_name=soundboard_inject` (stereo,
   48 kHz, float32), marked with the property `soundboard.inject=<pid>`. A marked sink whose
   creator is dead is a crash leftover: it is adopted and later unloaded. A sink whose creator is
   alive belongs to another running instance and is left alone. "Alive" means `/proc/<pid>`
   exists *and* its `cmdline` contains `soundboard`, so a PID reused by an unrelated process does
   not keep a leftover alive. While a loaded module's node has not appeared in the graph, no
   second sink is loaded; if it does not appear within 10 s (e.g. `pactl` and `pw-dump` talk to
   different servers) the module is unloaded and counted as a failure.
2. **Graph model.** A long-running `pw-dump -m` (`QProcess`) prints a full snapshot and then
   incremental updates (removed objects come as `{"id": N, "info": null}`). The router keeps a
   small model of nodes, ports and links, plus `default.audio.sink` from the `default` Metadata
   object (updates carry only the changed keys). If the monitor dies, it restarts.
3. **Default output guard.** Our sink must never be the default output: WirePlumber would move
   the desktop's streams (games, browser) into it, and its monitor is linked into the recording
   apps. Whenever `default.audio.sink` is `soundboard_inject` (right after creation, or later,
   e.g. when a Bluetooth headset turns off), the router:
   - restores the previous default, or else the `Audio/Sink` with the highest
     `priority.session`, with `pactl set-default-sink`; at most 3 attempts per 60 s, at least 2 s
     apart, so it never fights WirePlumber in a loop;
   - meanwhile creates no injection links and removes the ones it owns;
   - if no other output exists (or the attempts are used up) and a target microphone is set,
     reports it once per episode through `error`.

   Normal injection resumes on the next reconcile once the default is another sink.
4. **Sources.** `list_sources()` returns real and virtual `Audio/Source` nodes, excluding monitors
   and our own sink.
5. **Reconcile** (debounced, about 120 ms after any change). For the target source, every
   `Stream/Input/Audio` node linked from that source's output ports is a recording app (Discord,
   OBS, …). Our own process, monitor streams and peak meters are skipped. For each one, the
   router links the internal sink's monitor ports to the stream's input ports with
   `pw-link <out-port-id> <in-port-id>` (numeric ids, never names). Channels are matched FL→FL and
   FR→FR, both to a mono input, or by order for unpositioned AUX ports. Links that are no longer
   wanted are removed with `pw-link -d`.
6. `injected_clients()` returns the human names of the linked apps (`application.name`, …). The
   UI shows them as *Active in: Discord*.
7. `shutdown()` removes our links and unloads the sink, including one whose `load-module` is still
   in flight. App exit and `SIGINT`/`SIGTERM`/`SIGHUP`/`SIGQUIT` all get there.

Failures are bounded: sink creation and link creation have retry limits, and errors are reported
once through the `error` signal. The helper processes (`pactl`, `pw-link`, `pw-dump`) run with
`LC_ALL=C`, because some of their messages are parsed (e.g. `pw-link`'s "File exists" for a link
that is already there) and would otherwise be translated.

## Windows and macOS

The same code runs on the three systems; `platform_support.py` is the only module that knows
which one it is (`IS_LINUX`, `IS_WINDOWS`, `IS_MACOS`) and where things live. `app.build()`
picks the components:

| | Linux | Windows | macOS |
|---|---|---|---|
| Mic output (`_make_router`) | `PipeWireRouter` | `DeviceRouter` | `DeviceRouter` |
| Hotkeys (`_make_hotkeys`) | `HotkeyController` (KDE) | `NativeHotkeyController` (`RegisterHotKey`) | `NativeHotkeyController` (Carbon) |
| Qt audio backend | `pulseaudio` (forced) | WASAPI (Qt default) | CoreAudio (Qt default) |
| Config folder | `$XDG_CONFIG_HOME` or `~/.config` | `%APPDATA%` | `~/Library/Application Support` |
| Single-instance / import socket | `$XDG_RUNTIME_DIR` | per-user named pipes | `$TMPDIR` (per user, 0700) |
| Instance lock | `flock` | `msvcrt.locking` | `flock` |
| Start at login | `~/.config/autostart/soundboard.desktop` | `HKCU\…\Run\PoundSad` | `~/Library/LaunchAgents/io.github.leoome.poundsad.plist` |
| ffmpeg | from the system | bundled (`<bundle>/ffmpeg/`) | bundled |
| Restart | `os.execv` (same PID) | new process, then quit | `os.execv` (from source) / new process (app) |

`XDG_CONFIG_HOME` (and `XDG_RUNTIME_DIR` on macOS) still override the paths everywhere, so the
tests can isolate them.

### Virtual cable (`device_router.py`)

Windows and macOS have no equivalent of PipeWire's links: an app cannot add audio to another
app's microphone stream, and a new input device needs a driver (kernel driver on Windows, HAL
plug-in on macOS). PoundSad installs none. Instead:

- The *mic copy* of a voice goes to an **output device**, normally the playback side of a virtual
  cable the user installed (VB-CABLE `CABLE Input`, Voicemeeter, BlackHole, Loopback). The
  recording apps use the cable's recording side as their microphone.
- `Settings.mic_source` holds that output's `QAudioDevice` id there. `None` means automatic: the
  first device whose description matches `KNOWN_CABLES` (most specific first).
- The router publishes the resolved id with `device_changed`, and `app.build()` connects it to
  `AudioEngine.set_mic_device()`. A chosen device that disappears resolves to `None`, so the mic
  copy stops; it never falls back to another output (that would be the user's speakers).
- **Passthrough** (`Settings.mic_passthrough`): the real microphone is copied into the same cable
  by `_Passthrough`, a `QAudioSource` → `QAudioSink` pump in its own `QThread` (20 ms capture
  buffer, 80 ms playback buffer; when the cable doesn't drain, new audio is dropped rather than
  queued, so the delay never grows), so apps that record from the cable hear the voice and the
  sounds together. A stream that dies without the device list changing (stream error, or no
  audio from the microphone for 3 s: driver reset, sleep/resume, exclusive mode) is restarted,
  as is a failed start: after 2 s, doubling up to 60 s while it keeps failing (a run of 30 s
  resets the delay; settings changes don't skip it, a new microphone or cable choice does). The
  error is shown once per episode. Every start has a generation number, so the reports of a
  replaced run are ignored. Mono and stereo are converted with `array`
  slicing. The cables' recording sides are never offered as the microphone (feedback). On
  macOS the microphone permission is requested once (`QMicrophonePermission`; the bundle
  declares `NSMicrophoneUsageDescription`), and a refusal is reported instead of recording
  silence.
- The router keeps the `PipeWireRouter` API that the UI uses, with `kind = "device"`.
  `OutputController.is_cable_mode()` switches the texts (Settings: *Virtual cable* and *Your
  voice* instead of *Recording source*; statuses such as *No virtual cable*).

### Native global shortcuts (`hotkeys_native.py`)

`NativeHotkeyController` has the public API of the KDE `HotkeyController` (same signals,
action ids and engine calls) and syncs the Library through a `_Backend`:

- **Windows:** `RegisterHotKey` (with `MOD_NOREPEAT`) on a dedicated thread with its own message
  loop, because a hotkey belongs to the thread that registered it. The GUI thread sends commands
  and waits at most 1 s for each; a registration that completes after the timeout is undone.
  A timeout is not a verdict on the key: the key is shown as failed and retried by a timer (2 s,
  doubling up to 60 s). To keep the GUI from blocking again, the rest of that sync doesn't call
  the thread, and Library changes don't re-send those keys while the retry is pending.
  Error 1409 means the key is taken by another app. Characters go through `VkKeyScanW` (layout
  aware).
- **macOS:** Carbon `RegisterEventHotKey` and an application event handler, delivered by Qt's
  Cocoa loop on the main thread; no Accessibility permission is needed. Carbon lets several apps
  share a key, so a temporary exclusive registration is tried first and a taken key is never
  shadowed (the same rule as on KDE). Qt swaps the modifiers on macOS: `Ctrl` is Command (⌘),
  `Meta` is Control (⌃). Characters go through the current keyboard layout (`UCKeyTranslate`),
  with the US table as fallback. Shortcuts with only Option/Shift are refused on macOS 15.0–15.1
  with an explicit message.
- While a key is being captured, every key is released so it reaches the capture widget, and
  taken back afterwards (15 s safety timeout, as on KDE). `binding_problem(hotkey)` explains why a
  key can't be used (taken, no such key, refused by macOS); `HotkeyBridge.check()` shows it.

### Other differences

- **macOS file-open events.** `soundpad://` links (`CFBundleURLTypes`) and files dropped on the
  Dock icon arrive as `QFileOpenEvent`, also before the window exists. `_FileOpenFilter` queues
  them until `launch()` is done; a link that started the app is handled like a command-line link.
  Clicking the Dock icon while the window is hidden shows it again.
- **Helper programs.** ffmpeg is always `platform_support.ffmpeg_exe()` (the bundled copy in the
  installers). `subprocess` calls of it pass `no_window_kwargs()`, so a windowed Windows app
  does not flash a console (QProcess needs nothing).
- **Windows.** The single-instance and import servers use `QLocalServer.UserAccessOption`
  (the pipe's ACL admits only this user); named pipes are machine wide, so their names carry the
  user name. `commitDataRequest` flushes the config at logout. The app sets its own
  AppUserModelID (taskbar grouping, notifications).
- **Smoke test.** `SOUNDBOARD_SMOKE_TEST=1` builds everything with a temporary config, runs
  `ffmpeg -version`, checks that ffmpeg has every filter of the editor's chain
  (`SMOKE_FILTERS`; rubberband is reported, not required), and prints `SMOKE OK …` (also into `$SOUNDBOARD_SMOKE_TEST_OUT`, since a
  windowed Windows exe has no stdout) or `SMOKE FAIL …`. The installers' CI runs it on the
  frozen app.
- **Packaging.** PyInstaller bundles, the Inno Setup script and the DMG script are in
  `packaging/desktop/` (see its README).

## Global shortcuts (`hotkeys.py`)

- Backend: KDE's **KGlobalAccel** over D-Bus (`org.kde.kglobalaccel`). Action ids are
  `play/<sound_id>`, `stop/<sound_id>`, `stop_all` and `pause` (a toggle), in the component `soundboard`. There are
  no default keys: the user assigns them.
- **Key format:** the portable `QKeySequence` text of *one* combination, canonicalized by
  `config.normalize_hotkey()` (`alt+f12` → `Alt+F12`). Multi-key sequences and bare modifiers are
  rejected. Inside the app, `Library` refuses a key already used by another sound or by *Stop
  all* (`hotkey_owner()`).
- **Never steal keys.** kglobalacceld's `setShortcut` does not refuse a key that another component
  owns: both actions would share it. So every key is first checked with
  `isGlobalShortcutAvailable` (after releasing our own previous key for that action), and a taken
  key is never sent to KDE. `system_conflict(key)` describes the owner for the UI.
- Registration uses the flags `SetPresent | NoAutoloading`: the library is the source of truth.
  Changes made in System Settings are adopted back through `yourShortcutsChanged`.
- `hotkeys_enabled = False` and app shutdown call `setInactive`. The keys stay reserved and listed
  in System Settings, but KDE stops grabbing them.
- While the UI captures a key (`HotkeyEdit`), `set_capturing(True)` calls `blockGlobalShortcuts`,
  so existing global shortcuts reach the capture widget. A 15 s safety timeout always unblocks;
  when it fires, the controller emits `capture_timed_out` and `HotkeyBridge` cancels the capture
  as if Esc was pressed, so the widget never waits for keys that KDE has taken back.
- Capture refuses (not only warns about) Enter, Tab, Backtab, Space, and Shift+Esc/Backspace
  without Ctrl/Alt/Meta: they drive keyboard navigation in every app. Other lone keys (letters)
  are still accepted with a warning; keys already stored in the config load as before.
- **Crash cleanup.** kglobalacceld keeps grabbing keys registered with `SetPresent` after their
  client dies. While shortcuts are active, one detached `/bin/sh` per process waits on our PID
  (`tail --pid`) and then calls `setInactive` for each active action through `gdbus` (5 s
  `timeout` each). It is re-spawned only when the set of active actions changes, and killed by
  `shutdown()` (clean exit, and before the `os.execv` restart, which keeps the same PID).
- **Hung kglobalaccel.** Before building the `QDBusInterface` (whose introspection waits 25 s),
  a 1.5 s `Introspect` probe checks that the service answers. Inside a sync, the first call that
  times out stops the remaining blocking calls; the sync is retried with a 2–60 s backoff, and
  skipped actions are not recorded as failures.
- PySide6 D-Bus limits: plain `QDBusMessage` calls work for basic types, but PySide6 can't read
  complex replies (`ai`, `aas`) or build a `u`. So `setShortcut`/`shortcut` go through
  `QMetaObject.invokeMethod` on a dynamic `QDBusInterface`, where QtDBus does the marshalling.
- Without KGlobalAccel (other desktops), `is_available()` is false. The UI shows a "not available"
  state but still stores keys, which are activated when the service appears
  (`QDBusServiceWatcher`).
- The UI talks to the controller through `HotkeyBridge` (`ui/hotkey_edit.py`). The bridge also
  works with `hotkeys=None`.

## Edit pipeline

Edits are **non-destructive**: they are fields of `Sound`, and the file on disk is never modified.

| Field | Meaning |
|---|---|
| `trim_start_ms`, `trim_end_ms` | kept part, in the original file's timeline (`None` end = file end) |
| `fade_in_ms`, `fade_out_ms` | linear fades, each clamped to half the trimmed length |
| `gain_db` | extra gain, clamped to ±20 dB |
| `normalize` | peak of the result to −1 dBFS, applied before `gain_db` |
| `pitch_semitones` | −12…+12 in half semitones; the length stays |
| `speed` | 0.5…2.0; the pitch stays; the result lasts trimmed / speed |
| `reverse` | the kept part plays backwards |
| `effect`, `effect_amount` | one of `EFFECTS` (echo, telephone, bass, robot, distortion) and 0…100 % |

`config.EDIT_DEFAULTS` holds the neutral values. An effect counts only with both a name and an
amount > 0 (`effective_edits`); the editor may keep the chosen effect at 0 %. `Sound.has_edits()`
tells whether any effective field differs from the defaults. Values out of range are clamped,
wrong types refused (`_edit_value`).

Processing order: **trim → reverse → pitch/speed → effect → normalize → gain → fades**.

- **Decoding** (`_EditedDecodeJob`) uses ffmpeg with the chain
  `[-ss coarse] atrim,asetpts → [areverse] → [aresample=48000 → pitch/speed] → aresample=48000 → [aformat=flt → effect → alimiter] → aformat=s16:stereo → volume → [alimiter] → afade in → afade out`.
  `atrim` is sample-exact (a plain input `-ss` was off by about 5 ms on AAC). A coarse input seek
  lands a little earlier for late trim starts.
- **Pitch and speed** use ffmpeg's `rubberband` filter (in the ffmpeg of Ubuntu, Debian, Fedora
  and Arch); without it `asetrate`+`aresample`+`atempo` (lower quality, the length may be up to
  ~70 ms short). The filter list is read once per process, in a background thread started by the
  engine.
- **Effects** scale with their amount: echo its decays, bass boost its gain, distortion through
  `acrusher`'s own mix; telephone and robot are mixed wet/dry inside the same `-af` graph
  (`asplit … amix`). The result is limited at −0.5 dBFS. The echo rings out for 0.42 s after the end
  (`ECHO_DELAYS_MS`): the result is that much longer.
- **One pass when possible.** ffmpeg needs about 150 ms just to start. Without normalize, and with
  a length known in advance (rubberband almost always gives exactly round(trimmed / speed), plus
  an echo tail; when it does not, e.g. +12 semitones at 0.5×, a few ms short, the job notices and
  redoes it in two passes), one process does everything. Otherwise a first pass computes the exact peak (`astats`) and
  length, and a second pass applies volume and fades. With speed, pitch or an echo, decoding does
  not learn the file's length from the output.
- **Clipping.** Boosts get an `alimiter` with its ceiling at −0.5 dBFS. It is bit-transparent below
  the ceiling, so it only touches peaks that would clip.
- The cached PCM, `duration_ms()` (the edited length), the monitor and the mic all reflect the
  edits. Changing any edit field invalidates the cache and re-decodes the sound.
- **Waveform** (`waveform.py`): `WaveformLoader.load(path)` decodes the *original* file with ffmpeg
  to mono 8 kHz and reduces it to 2000 (min, max) buckets while ffmpeg runs, in bounded slices per
  event-loop turn. It emits `ready(peaks, duration_ms)` or `failed(message)`.
- **Preview:** `engine.preview(path, edits, start_ms)` decodes with unsaved edits and plays on the
  *monitor device only*, never the mic, even when monitoring is disabled. `start_ms` is an offset
  into the edited result, and `preview_position(ms)` reports trim start + offset into the result
  being played (about 30 Hz). Rapid
  calls are throttled (the latest call wins), and decoded PCM is reused when only the start
  position changes.
- **Export:** `engine.export_edited(path, edits, dest)` encodes the same edited PCM with ffmpeg.
  The format follows the extension (`.mp3 .ogg .opus .wav .flac .m4a`). The file is written to
  `<dest>.part` and renamed when complete. The result is reported by `export_finished(dest, error)`.
- **UI:** `AudioEditorDialog(library, engine, sound_id)` (`ui/editor.py`). Nothing is written to
  the library until *Save*. Its entry points are the detail panel and the sound's context menu.
  Two tabs: *Base* (trim, fades, volume) and *Effects* (pitch, reverse, speed, effect). The
  waveform, handles and playhead stay on the original file's timeline. `_result_offset()` and
  `_orig_ms()` convert to and from the result (speed scales, reverse mirrors). A playing preview
  keeps the mapping it started with (`_pv_map`) until its debounced restart.

## Web import (`web_import.py`)

- `parse_soundpad_uri()` accepts `soundpad://sound/url/<http(s) url>`. The inner URL can be raw or
  fully percent-encoded, and is decoded once. Plain http(s) links (dragged from a browser) are
  accepted too.
- `parse_web_link()` adds the "Add to Wave Link" links of myinstants.com,
  `wavelink://sound/load?name=<title>&url=<percent-encoded http(s) url>` (exactly one `url`,
  percent-decoded once so `+` stays; `name` form-decoded), and returns `(url, title or None)`.
  The title names the file (`filename_for_title`: the media extension of the chosen file name is
  kept; `/\:*?"<>|` become `-`; Windows device names such as `CON` get a `_`) and the sound. The window's drag-and-drop passes the links on as given, so the
  title is not lost.
- `WebImporter.import_url()` downloads with `QNetworkAccessManager` into
  `effective_download_dir(settings)` (default `<XDG music dir>/soundboard`). Limits: 100 MB, a
  60 s inactivity timeout, a 10 min overall limit per download (`TOTAL_TIMEOUT_MS`, so a server
  trickling bytes can't hold one of the slots forever), 3 concurrent downloads and 10 redirects.
- Redirects are followed manually: only http/https, and a redirect to `soundpad://…` is
  unwrapped. Content type and extension are checked before the file is accepted.
- Downloads are written to `<name>.part` and renamed without overwriting (`name (2).ext`, …). Then
  `library.add_sound(path, name=<title or stem>)` is called, and the window selects the new sound.
- `install.sh` and the Linux packages' `.desktop` entry register the app as the
  `x-scheme-handler/soundpad` and `x-scheme-handler/wavelink` handler. On Windows/macOS only
  `soundpad://` is registered: `wavelink://` belongs to Elgato's Wave Link there. The browser starts
  `python3 -m soundboard <uri>`, which forwards it to the running instance.

## Import socket (`import_server.py`)

Other programs of the same user hand PoundSad a file that is already on disk. The protocol is
specified in [IMPORT_PROTOCOL.md](IMPORT_PROTOCOL.md); this section covers the implementation.

- **Socket:** `ImportServer` listens on `$XDG_RUNTIME_DIR/poundsad/import.sock` (path from
  `import_client.socket_path()`). It is started by `app.launch()` after the single-instance socket
  and stopped in `Components.shutdown()`. `SOUNDBOARD_NO_IMPORT_SERVER=1` turns it off.
- **Access:** the folder is `0700` and the socket `0600`. Peers are checked with `SO_PEERCRED`. A
  socket left by a crash is replaced; a live one is never taken over.
- **Requests:** JSON lines are parsed and validated in the GUI thread. The file work (stat checks,
  copy through `.part`, hard link for `move` on the same filesystem) runs in a single
  `ThreadPoolExecutor` worker. Results come back through a queued signal, and
  `library.add_sound()` runs only in the GUI thread. With `move`, the source is deleted only after
  the sound has been added. If adding fails, a copy is removed.
- **UI:** `imported(id, name, source, show)` shows the "Added from …" toast and selects the sound;
  `failed(message)` shows an error toast, except when the client already disconnected (it
  cancelled, so the failure is expected).
- **Shutdown:** a copy in progress is cancelled and its `.part` removed. Imports that already
  finished are still added, so no copied file is left out of the library.

## Tray and autostart

- `tray.TrayController` owns the `QSystemTrayIcon` and its menu: show/hide, *Pause*/*Resume*, *Stop all*, hear
  myself, play into microphone, shortcuts on/off, quit. It also handles close-to-tray (through the
  window's `close_hook`) and the `--minimized` start, which waits up to 15 s for the panel's tray
  to appear at login. Tray availability can be injected, so the logic is testable offscreen.
- `autostart.py` manages `$XDG_CONFIG_HOME/autostart/soundboard.desktop`. The file existing means
  start at login is enabled. Its `Exec` is `python3 -m soundboard --minimized` with `Path=` set to
  the project folder. `python3` is replaced by `sys.executable` (quoted per the Desktop Entry
  spec) when the app does not run under the `python3` found in PATH, or runs in a venv: the login
  session resolves `python3` from the system PATH, which may lack PySide6. It has no Qt
  dependency, so `install.sh` can run `python3 -m soundboard.autostart --refresh` to re-point an
  existing entry after the folder moves; the refresh keeps an absolute interpreter already in the
  entry. `install.sh` uses `${PYTHON:-python3}`, warns if it cannot import PySide6, and writes its
  absolute path in the menu entry's `Exec` only when `PYTHON` is set.

## i18n

- `i18n.tr(english_text, **placeholders)` translates an English source string and formats
  `{name}` placeholders with `str.format`. If a translation is missing or broken, the English
  text is used.
- Catalogs: `soundboard/locales/<lang>/*.json`, each a flat `{"English": "Translation"}` object.
  All files of a language are merged, one per area (fewer merge conflicts). English needs no
  catalog.
- `Settings.language` is `"auto"`, `"it"` or `"en"`. `"auto"` follows the desktop locale, with
  English as the fallback. The environment variable `SOUNDBOARD_LANG` overrides it (tests pin
  Italian). The language is chosen once in `build()`, and changing it needs a restart.
- **Rule:** never call `tr()` at import time (in module-level constants), because the language
  is chosen after startup.
- Adding a language: create `soundboard/locales/<code>/`, translate the strings, and add the code
  to `LANGUAGES` in `i18n.py`.

## Tests

`tests/run_all.sh` runs every script in `tests/`. On GitHub, `.github/workflows/tests.yml` runs
the tests that need no PipeWire or KDE on Ubuntu (offscreen, under `dbus-run-session`), and on
Windows and macOS the portable tests plus `test_native_backends.py`, which exercises the real
system backends there (it skips on Linux). Windows x64 and macOS x86_64 run on every push;
macOS arm64 runs weekly and on demand in `macos-arm64.yml`, because GitHub often has no arm64
runner free and cancels the job, failing the run. `nagare.yml` runs the Nagare integration test and
`desktop.yml` builds and tests the installers. Each script prints `PASS`/`FAIL` lines and an
`N/M passed` summary.

- UI tests (`test_ui_clicks`, `test_editor_ui`, `test_tray_autostart`, …) run with
  `QT_QPA_PLATFORM=offscreen`, a temporary `XDG_CONFIG_HOME` and the fakes in `tests/fakes.py`
  (`FakeEngine`, `FakeEditEngine`, `FakeRouter`, `FakeHotkeys`, `FakeWaveformLoader`).
- Integration tests (`test_audio_integration`, `test_engine_edits`, `test_router_instances`,
  `test_video`, `test_hotkeys_e2e`) use the real PipeWire and KDE. They create temporary null
  sinks and a fake microphone (`sbtest_mic`), so test tones can never reach real apps, and they
  register shortcuts under a separate KGlobalAccel component. They exit with `SKIP` (code 2)
  while the user's own instance is running.
- `test_router_logic` drives the router's parser and reconcile with synthetic `pw-dump` batches
  and recorded commands: it never touches the real graph. `test_hotkeys_watchdog` re-runs itself
  under `dbus-run-session` (a private bus with a fake kglobalaccel) and stubs `gdbus`.
- `tools/make_screenshots.py` builds a demo library with the same fakes and saves the README
  screenshots offscreen.
