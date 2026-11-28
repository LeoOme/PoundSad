# Soundboard — module contract (step 1)

Linux soundboard for Bazzite (Fedora Atomic, KDE Plasma, PipeWire + pipewire-pulse + WirePlumber).
Stack: **Python 3 + system PySide6 6.12 (QtMultimedia, FFmpeg backend)**. No numpy, no pip installs:
only the standard library and PySide6. CLI tools available: `pactl`, `pw-dump`, `pw-link`, `pw-cli`, `ffmpeg`.

UI language: **Italian**. Code, comments, identifiers: English.

## Layout

```
soundboard/
  __init__.py
  __main__.py            # python -m soundboard  (integrator)
  app.py                 # main(): QApplication + wiring (integrator)
  config.py              # Agent B
  audio_engine.py        # Agent B
  pipewire_router.py     # Agent A
  ui/
    __init__.py
    theme.py             # Agent C  (QSS + palette)
    icons.py             # Agent C  (sound icon rendering: image or first letter)
    sound_views.py       # Agent C  (grid view + list view)
    dialogs.py           # Agent C  (add/edit sound dialog)
    main_window.py       # Agent C
```

Each agent owns only its files. Do not edit another agent's files; if you need a contract change, say so
in your final report.

## config.py (Agent B)

Storage: `$XDG_CONFIG_HOME/soundboard/config.json` (default `~/.config/soundboard/`), atomic writes
(write tmp + os.replace). Icons imported by the user are copied (scaled to max 256 px, PNG) into
`~/.config/soundboard/icons/<sound_id>.png` so they survive the original file moving.

```python
@dataclass
class Sound:
    id: str                    # uuid4 hex
    name: str
    path: str                  # absolute path of the audio file
    icon: str | None = None    # absolute path of stored PNG icon; None -> letter tile
    volume: float = 1.0        # per-sound gain 0.0..1.0
    # Per-sound overrides (shown in the right-hand detail panel). None = follow the global Settings.
    play_mode: str | None = None     # None | "overlap" | "restart" | "stop"   (overrides same_sound_policy)
    stop_others: bool | None = None  # None | True (stop other sounds) | False (overlap)  (overrides other_sounds_policy)
    loop: bool = False               # repeat seamlessly until stopped (Ferma tutto / stop() / "stop" toggle click)

@dataclass
class Settings:
    view_mode: str = "grid"              # "grid" | "list"
    other_sounds_policy: str = "overlap" # "overlap" | "stop"   (playing X while other sounds play)
    same_sound_policy: str = "restart"   # "overlap" | "restart" | "stop"  (triggering a sound already playing;
                                         #  "stop" = toggle: a second click stops it)
    monitor_enabled: bool = True         # hear sounds yourself
    monitor_device: str | None = None    # QAudioDevice.id() decoded to str; None = system default output
    monitor_volume: float = 0.8
    mic_enabled: bool = False            # inject sounds into the chosen microphone
    mic_source: str | None = None        # PipeWire node.name of a source, e.g. "easyeffects_source"
    mic_volume: float = 0.8
    window_geometry: str | None = None   # base64 of QMainWindow.saveGeometry()
    download_dir: str | None = None      # web downloads; None = <XDG music dir>/soundboard (~/Musica/soundboard)

# effective_download_dir(settings) -> Path   (created by the caller when needed)

class Library(QObject):
    sounds_changed = Signal()            # add/remove/update/reorder
    settings_changed = Signal()
    def __init__(self, path: Path | None = None, parent=None)
    @property sounds -> list[Sound]      # ordered copy
    settings: Settings                   # read freely; mutate ONLY through update_settings
    def get(self, sound_id: str) -> Sound | None
    def add_sound(self, path: str, name: str | None = None) -> Sound   # name defaults to file stem
    def update_sound(self, sound_id: str, **fields) -> None            # name, path, volume, play_mode, stop_others, loop
    def effective_play_mode(self, sound_id: str) -> str                # override or settings.same_sound_policy
    def effective_stop_others(self, sound_id: str) -> bool             # override or settings.other_sounds_policy == "stop"
    def set_icon(self, sound_id: str, image_path: str | None) -> None   # None removes the icon
    def remove_sound(self, sound_id: str) -> None                      # also deletes stored icon
    def move_sound(self, sound_id: str, new_index: int) -> None
    def update_settings(self, **fields) -> None                        # validates enum values
```
Unknown/missing JSON keys must not crash loading (forward/backward compatible).
`SUPPORTED_AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".oga", ".opus", ".flac", ".m4a", ".aac", ".webm"}`
and `SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}` live in config.py.

## pipewire_router.py (Agent A)

Goal (Soundpad-like, **no virtual microphone for the user to select**): the user picks an existing
microphone source (e.g. `easyeffects_source`, which carries their Easy Effects filters). Every application
currently recording from that source (Discord, OBS, …: nodes with `media.class == "Stream/Input/Audio"`
linked from the source's output ports) additionally receives the soundboard audio, by linking our internal
sink's monitor ports to those streams' input ports. Links must be kept up to date as recording apps come and go.

The engine plays the "mic copy" of each sound into an internal null sink named `INJECT_SINK_NAME`.

```python
INJECT_SINK_NAME = "soundboard_inject"

@dataclass
class MicSource:
    name: str          # node.name
    description: str   # node.description / node.nick, human readable
    is_virtual: bool

class PipeWireRouter(QObject):
    sources_changed = Signal()         # available microphones changed
    clients_changed = Signal()         # set of injected recording apps changed
    sink_ready_changed = Signal(bool)  # internal sink exists and is usable
    error = Signal(str)                # human readable, Italian
    def __init__(self, parent=None)
    def start(self) -> None            # create/reuse internal sink, start monitoring the graph
    def shutdown(self) -> None         # remove our links, destroy internal sink (call on app exit)
    def is_sink_ready(self) -> bool
    def list_sources(self) -> list[MicSource]   # real + virtual sources; excludes monitors and our sink
    def set_target_source(self, name: str | None) -> None   # None disables injection
    def target_source(self) -> str | None
    def injected_clients(self) -> list[str]     # human names of apps currently receiving injection
```
Must never block the GUI thread for long (use QProcess or short, bounded subprocess calls; debounce).

## audio_engine.py (Agent B)

Low-latency playback **without numpy and without QMediaPlayer per click**:
- Decode each sound once to PCM (preferably `QAudioDecoder`, fallback `ffmpeg` subprocess) into a fixed
  format (48 kHz, stereo, Int16 or Float), cache bytes in memory (LRU cap ~300 MB), pre-decode in background.
- Each playing instance ("voice") is a `QAudioSink` per enabled output reading from an in-memory buffer.
  PipeWire mixes the streams, so overlapping is free. Per-voice volume = sound.volume * output volume.
- Outputs: **monitor** (settings.monitor_device or default output, if monitor_enabled) and **mic**
  (the QAudioDevice of the sink named `INJECT_SINK_NAME`, if mic_enabled and the device exists; find it
  via `QMediaDevices.audioOutputs()` matching id or description; refresh on `audioOutputsChanged`).
- Policies from `library.settings` (other_sounds_policy, same_sound_policy). Cap ~32 simultaneous voices.

```python
class AudioEngine(QObject):
    playing_changed = Signal(str, bool)   # sound_id, any voice of it playing
    error = Signal(str, str)              # sound_id, Italian message (e.g. file missing/undecodable)
    def __init__(self, library: Library, parent=None)
    def trigger(self, sound_id: str) -> None      # apply policies and play
    def stop(self, sound_id: str) -> None
    def stop_all(self) -> None
    def is_playing(self, sound_id: str) -> bool
    def playing_ids(self) -> set[str]
    def duration_ms(self, sound_id: str) -> int | None   # known once decoded
    def shutdown(self) -> None
```
The engine reacts to `library.settings_changed` (volumes apply live to running voices) and
`library.sounds_changed` (invalidate cache for changed paths).

Policies are per trigger: use `library.effective_play_mode(id)` / `library.effective_stop_others(id)`.
Looping voices wrap around seamlessly (no gap, no re-creating the sink each loop).

## ui/ (Agent C)

`MainWindow(library: Library, engine: AudioEngine, router: PipeWireRouter)`. Minimal dark UI in the spirit
of a modern soundboard app (do not copy any product's branding). Details in the agent brief.

## web_import.py

`soundpad://sound/url/<http(s) url>` links (e.g. "Aggiungi a Soundpad" on uwupad.me) and plain http(s) links.

```python
def parse_soundpad_uri(uri) -> str | None   # http(s) URL or None; inner URL raw or fully %-encoded (decoded once)
class WebImporter(QObject):
    started = Signal(str)          # display name
    finished = Signal(str, str)    # sound id, name
    failed = Signal(str)           # Italian message
    def __init__(self, library, parent=None, *, max_bytes=100 MB, timeout_ms=60_000, max_concurrent=3)
    def import_url(self, url: str) -> bool
    def abort_all(self) -> None    # app exit: cancels and removes .part files
```
Downloads go to `effective_download_dir(library.settings)` as `<name>.part`, renamed without overwriting
(`name (2).ext`, …), then `library.add_sound(path, name=<stem>)`. Redirects are followed manually (http/https
only; a redirect to `soundpad://…` is unwrapped).

`app.py`: `python3 -m soundboard [uri]` forwards `open <uri>` (or `show`) over the single-instance socket
(newline-delimited). `SOUNDBOARD_INSTANCE_ID=<id>` -> socket `soundboard-single-instance-<id>`;
`SOUNDBOARD_NO_ROUTER=1` skips `router.start()` (tests only). `MainWindow.set_web_importer(importer)` enables
dropping http(s) links; `MainWindow.select_sound(id)` selects and scrolls to a sound.

## Step 2 — global hotkeys

Global hotkeys work while other windows are focused (games, Discord). Backend: KDE's
KGlobalAccel over D-Bus (Plasma 6.8 here, Wayland). No default keys: the user assigns them.

### config.py (done, integrator)
- `Sound.hotkey_play: str | None`, `Sound.hotkey_stop: str | None`
- `Settings.hotkeys_enabled: bool = True`, `Settings.hotkey_stop_all: str | None`
- Format: portable `QKeySequence` text of ONE combination, canonical via
  `config.normalize_hotkey(text) -> str | None` ("alt+f12" -> "Alt+F12"; raises ValueError in Italian for
  multi-chord / bare modifiers / garbage).
- `Library.update_sound(id, hotkey_play=..., hotkey_stop=...)` and `update_settings(hotkey_stop_all=...)`
  normalize and reject a key already used elsewhere in the app (ValueError, Italian message).
- `Library.hotkey_owner(hotkey, exclude=None) -> str | None`: Italian description of the in-app owner
  ("«Nome» (riproduci)", "«Nome» (ferma)", "Ferma tutto"); `exclude=(sound_id, field)` or
  `("settings", "hotkey_stop_all")` skips the slot being edited.

### hotkeys.py (Agent H)
Action ids: `"play/<sound_id>"`, `"stop/<sound_id>"`, `"stop_all"`.

```python
COMPONENT = "soundboard"   # KGlobalAccel component (env SOUNDBOARD_HOTKEY_COMPONENT overrides, for tests)

class HotkeyController(QObject):
    """Keeps KGlobalAccel in sync with the Library; dispatches presses to the engine."""
    status_changed = Signal()          # availability / failed bindings changed
    error = Signal(str)                # Italian
    def __init__(self, library, engine, parent=None)
    def is_available(self) -> bool     # KGlobalAccel reachable
    def system_conflict(self, hotkey: str) -> str | None
        # Italian description of ANOTHER app / KDE action already using it (our component ignored)
    def failed_bindings(self) -> dict[str, str]   # action_id -> Italian reason (e.g. KDE refused: taken)
    def set_capturing(self, on: bool) -> None      # block global shortcuts while the UI captures a key
    def shutdown(self) -> None
```
play → `engine.trigger(id)` (so per-sound/global play modes apply); stop → `engine.stop(id)`;
stop_all → `engine.stop_all()`. `hotkeys_enabled=False` deactivates all bindings (config kept).

### ui (Agent U)
`MainWindow(library, engine, router, hotkeys=None)`; `hotkeys` is the HotkeyController (may be None or
unavailable: then hotkey UI shows a clear "non disponibili" state).

## Step 3 — autostart/tray and audio editor

### config.py (done, integrator)
- `Sound` edit fields (non-destructive; the file on disk is NEVER modified):
  `trim_start_ms: int = 0`, `trim_end_ms: int | None = None` (None = file end), `fade_in_ms: int = 0`,
  `fade_out_ms: int = 0`, `gain_db: float = 0.0` (clamped to `EDIT_GAIN_RANGE` = ±20 dB),
  `normalize: bool = False` (peak to `NORMALIZE_PEAK_DB` = −1 dBFS, applied before `gain_db`).
  `Sound.has_edits()`. `EDIT_FIELDS` tuple. All set through `library.update_sound(id, **fields)`.
  Times are in the ORIGINAL file's timeline. Order of processing: trim → normalize → gain → fades.
- `Settings.start_minimized: bool = True` (autostart: tray only), `Settings.close_to_tray: bool = True`.

### Audio engine additions (Agent E1)
- Decoding applies the sound's edits, so the cached PCM, `duration_ms(id)` (= edited length), the
  monitor and the mic copy all reflect them. Changing any edit field invalidates and re-decodes.
- `soundboard/waveform.py`:
  `class WaveformLoader(QObject)`: `load(path)`, `cancel()`; signals `ready(object peaks, int duration_ms)`
  with `peaks` = list of (min, max) floats in −1..1, ~2000 buckets over the ORIGINAL file, and
  `failed(str)`. Async (QProcess/ffmpeg), never blocks the GUI.
- Preview of unsaved edits, monitor output only (never the mic):
  `engine.preview(path: str, edits: dict, start_ms: int = 0) -> None` (edits = the EDIT_FIELDS values;
  start_ms in the EDITED timeline), `engine.stop_preview()`, signals
  `preview_position(int ms_in_original_timeline)` (~30 Hz while playing) and `preview_stopped()`.
- Export: `engine.export_edited(path: str, edits: dict, dest_path: str) -> None` (async, ffmpeg; format
  from dest extension: .mp3/.ogg/.wav/.flac/.m4a/.opus), signal `export_finished(str dest_path, str error)`
  (error "" on success).

### UI (Agent E2): `soundboard/ui/editor.py`
`AudioEditorDialog(library, engine, sound_id, parent)`: waveform, trim handles, fades, gain, normalize,
preview, "Ripristina originale", "Esporta…", Salva/Annulla. Entry points: detail panel button
"Modifica audio…" and the context menu.

### Tray/autostart (Agent T): `soundboard/tray.py`, `soundboard/autostart.py`
XDG autostart file `~/.config/autostart/soundboard.desktop` (Exec with `--minimized`); tray icon with
menu; close-to-tray; Settings card "Avvio".

## Step 4 — English UI, app name "PoundSad"

- `soundboard/__init__.py`: `APP_NAME = "PoundSad"` (user-visible name). Internal ids unchanged.
- `soundboard/i18n.py`: `tr(english_text, **placeholders)`. Source strings are ENGLISH; Italian lives
  in `soundboard/locales/it/<area>.json` (flat `{"English": "Italiano"}`; one file per area).
  `Settings.language`: "auto" | "it" | "en", applied at startup by `i18n.init()` in `build()`;
  env `SOUNDBOARD_LANG` overrides (tests pin "it"). Never call `tr()` at import time.
