"""Persistent sound library and settings.

Storage: ``<config root>/soundboard/config.json``: ``$XDG_CONFIG_HOME`` or ``~/.config`` on Linux,
``%APPDATA%`` on Windows, ``~/Library/Application Support`` on macOS (platform_support.config_root).
Writes are atomic (temporary file + ``os.replace``) and debounced, so dragging a volume
slider does not hammer the disk; pending changes are flushed on
``QCoreApplication.aboutToQuit`` (or call :meth:`Library.flush`).
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QImageReader, QKeySequence

from .i18n import tr

SUPPORTED_AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".oga", ".opus", ".flac", ".m4a", ".aac", ".webm", ".weba",
                        ".wma", ".aiff", ".aif", ".mka", ".ac3"}
# Videos are accepted too: only their audio track is decoded and played.
SUPPORTED_VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".m4v", ".flv", ".wmv", ".3gp", ".ts",
                        ".mts", ".m2ts", ".mpg", ".mpeg", ".ogv", ".webm"}
SUPPORTED_MEDIA_EXTS = SUPPORTED_AUDIO_EXTS | SUPPORTED_VIDEO_EXTS
SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}

ICON_MAX_SIZE = 256
CONFIG_VERSION = 1
SAVE_DELAY_MS = 300

VIEW_MODES = ("grid", "list")
OTHER_SOUNDS_POLICIES = ("overlap", "stop")
SAME_SOUND_POLICIES = ("overlap", "restart", "stop")

_ENUM_FIELDS = {
    "view_mode": VIEW_MODES,
    "other_sounds_policy": OTHER_SOUNDS_POLICIES,
    "same_sound_policy": SAME_SOUND_POLICIES,
    "language": ("auto", "it", "en"),
}
_BOOL_FIELDS = ("monitor_enabled", "mic_enabled", "hotkeys_enabled", "start_minimized", "close_to_tray",
                "tray_notice_shown")
_VOLUME_FIELDS = ("monitor_volume", "mic_volume")
_SETTINGS_HOTKEYS = ("hotkey_stop_all", "hotkey_pause")   # app-wide global hotkeys


def _settings_hotkey_label(field: str) -> str:
    return tr("Stop all") if field == "hotkey_stop_all" else tr("Pause/Resume")
_OPT_STR_FIELDS = ("monitor_device", "mic_source", "mic_passthrough", "window_geometry", "download_dir")
DOWNLOAD_SUBDIR = "soundboard"


@dataclass
class Sound:
    id: str                    # uuid4 hex
    name: str
    path: str                  # absolute path of the audio file
    icon: str | None = None    # absolute path of stored PNG icon; None -> letter tile
    volume: float = 1.0        # per-sound gain 0.0..1.0
    # Per-sound overrides. None = follow the global Settings.
    play_mode: str | None = None     # None | "overlap" | "restart" | "stop" (overrides same_sound_policy)
    stop_others: bool | None = None  # None | True | False (overrides other_sounds_policy)
    loop: bool = False               # repeat seamlessly until stopped
    # Global hotkeys (work while other windows are focused). Portable QKeySequence text of a
    # single key combination, e.g. "Alt+F12"; None = not assigned. See normalize_hotkey().
    hotkey_play: str | None = None
    hotkey_stop: str | None = None
    # Non-destructive audio edits (the file on disk is never modified), applied at decode time.
    trim_start_ms: int = 0              # start of the kept part, in the original file
    trim_end_ms: int | None = None      # end of the kept part; None = until the end of the file
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    gain_db: float = 0.0                # extra amplification, EDIT_GAIN_RANGE
    normalize: bool = False             # peak-normalize to NORMALIZE_PEAK_DB (before gain_db)
    pitch_semitones: float = 0.0        # PITCH_RANGE, steps of 0.5; the length is kept
    speed: float = 1.0                  # SPEED_RANGE; the pitch is kept
    reverse: bool = False               # play the kept part backwards
    effect: str = ""                    # "" or one of EFFECTS
    effect_amount: int = 0              # 0..100 %; 0 = no effect

    def has_edits(self) -> bool:
        return any(v != EDIT_DEFAULTS[k] for k, v in effective_edits(
            {k: getattr(self, k) for k in EDIT_FIELDS}).items())


@dataclass
class Settings:
    view_mode: str = "grid"              # "grid" | "list"
    other_sounds_policy: str = "overlap" # "overlap" | "stop"
    same_sound_policy: str = "restart"   # "overlap" | "restart" | "stop" (toggle)
    monitor_enabled: bool = True
    monitor_device: str | None = None    # QAudioDevice.id() decoded; None = system default
    monitor_volume: float = 0.8
    mic_enabled: bool = False
    # Linux: PipeWire node.name of the source the recording apps use (sounds are injected there).
    # Windows/macOS: QAudioDevice id of the virtual cable OUTPUT the sounds are played into
    # (None = pick a known virtual cable automatically, see device_router.py).
    mic_source: str | None = None
    # Windows/macOS only: QAudioDevice id of the real microphone mixed into the virtual cable
    # (so the apps recording from the cable hear the voice too); None = not mixed.
    mic_passthrough: str | None = None
    mic_volume: float = 0.8
    window_geometry: str | None = None   # base64 of QMainWindow.saveGeometry()
    download_dir: str | None = None      # web downloads; None = <Music folder>/soundboard
    hotkeys_enabled: bool = True         # master switch for all global hotkeys
    hotkey_stop_all: str | None = None   # global hotkey for "Stop all"
    hotkey_pause: str | None = None      # global hotkey for "Pause/Resume" (toggle)
    start_minimized: bool = True         # when started at login: only the tray icon, no window
    close_to_tray: bool = True           # closing the window keeps the app (and hotkeys) running
    language: str = "auto"               # "auto" (desktop locale) | "it" | "en"; applied at restart
    tray_notice_shown: bool = False      # the one-time "still running in the tray" notification was shown


def config_dir() -> Path:
    from .platform_support import config_root
    return config_root() / "soundboard"


def default_download_dir() -> Path:
    """``<XDG music dir>/soundboard`` (e.g. ``~/Musica/soundboard``). Not created here."""
    from PySide6.QtCore import QStandardPaths
    music = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MusicLocation)
    base = Path(music) if music and os.path.isabs(music) else Path.home() / "Music"
    return base / DOWNLOAD_SUBDIR


def effective_download_dir(settings) -> Path:
    """Folder where sounds downloaded from the web are saved (created by the caller when needed)."""
    d = getattr(settings, "download_dir", None)
    if isinstance(d, str) and d.strip():
        p = Path(os.path.expanduser(d.strip()))
        if p.is_absolute():
            return p
    return default_download_dir()


def _clamp_volume(value, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(v):  # NaN, +-Infinity
        return default
    return min(1.0, max(0.0, v))


def _is_finite(value) -> bool:
    """False for NaN, +-Infinity and ints too large for a float (e.g. 400 digits)."""
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


EDIT_DEFAULTS = {"trim_start_ms": 0, "trim_end_ms": None, "fade_in_ms": 0, "fade_out_ms": 0,
                 "gain_db": 0.0, "normalize": False, "pitch_semitones": 0.0, "speed": 1.0,
                 "reverse": False, "effect": "", "effect_amount": 0}   # = no edit
EDIT_FIELDS = tuple(EDIT_DEFAULTS)
FX_FIELDS = ("pitch_semitones", "speed", "reverse", "effect", "effect_amount")   # "Effects" tab


def effective_edits(edits: dict) -> dict:
    """``edits`` with an inactive effect cleared: an effect needs both a name and an amount > 0
    (the editor keeps the chosen effect at 0 %). Equal results <=> equal audio."""
    if not edits.get("effect") or not edits.get("effect_amount"):
        edits = {**edits, "effect": "", "effect_amount": 0}
    return edits
EDIT_GAIN_RANGE = (-20.0, 20.0)      # dB
PITCH_RANGE = (-12.0, 12.0)          # semitones
SPEED_RANGE = (0.5, 2.0)             # playback speed factor
EFFECTS = ("echo", "telephone", "bass", "robot", "distortion")
ECHO_DELAYS_MS = (110, 250, 420)     # the echo rings out for the longest one after the end


def effect_label(name: str) -> str:
    """Translated name of an effect ("" -> "None")."""
    return {"": tr("None"), "echo": tr("Echo"), "telephone": tr("Telephone"), "bass": tr("Bass boost"),
            "robot": tr("Robot"), "distortion": tr("Distortion")}.get(name, name)


def result_length_ms(edits: dict, kept_ms: int) -> int:
    """Length of the edited result for a kept part of ``kept_ms`` (speed, echo tail)."""
    e = effective_edits(edits)
    tail = max(ECHO_DELAYS_MS) if e["effect"] == "echo" else 0
    return int(round(kept_ms / float(e["speed"]))) + tail
NORMALIZE_PEAK_DB = -1.0             # dBFS target of "normalize"
MAX_FADE_MS = 30_000


def _edit_value(key: str, value, current):
    """Validate one edit field; raises ValueError (translated message). Numbers out of range
    are clamped (like the sliders); wrong types, NaN and infinities are refused."""
    if key in ("normalize", "reverse"):
        if not isinstance(value, bool):
            raise ValueError(tr("Invalid value for {field}: {value} (expected a boolean)",
                                 field=key, value=repr(value)))
        return value
    if key == "effect":
        if value is None or value == "":
            return ""
        if not isinstance(value, str) or value not in EFFECTS:
            raise ValueError(tr("Invalid value for {field}: {value}", field=key, value=repr(value)))
        return value
    if key in ("pitch_semitones", "speed", "effect_amount"):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not _is_finite(value):
            raise ValueError(tr("Invalid value for {field}: {value}", field=key, value=repr(value)))
        v = float(value)
        if key == "pitch_semitones":
            lo, hi = PITCH_RANGE
            return round(min(hi, max(lo, v)) * 2) / 2 + 0.0      # half-semitone steps, no -0.0
        if key == "speed":
            lo, hi = SPEED_RANGE
            return round(min(hi, max(lo, v)), 2)
        return int(round(min(100.0, max(0.0, v))))
    if key == "gain_db":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not _is_finite(value):
            raise ValueError(tr("Invalid gain: {value}", value=repr(value)))
        lo, hi = EDIT_GAIN_RANGE
        return round(min(hi, max(lo, float(value))), 2)
    if key == "trim_end_ms" and value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not _is_finite(value):
        raise ValueError(tr("Invalid value for {field}: {value}", field=key, value=repr(value)))
    v = int(round(value))
    if v < 0:
        raise ValueError(tr("Invalid value for {field}: it can't be negative", field=key))
    if key in ("fade_in_ms", "fade_out_ms"):
        v = min(v, MAX_FADE_MS)
    return v


def _edits_from_json(entry: dict) -> dict:
    """Tolerant load of the edit fields: bad values fall back to 'no edit'."""
    out = {}
    for key, default in EDIT_DEFAULTS.items():
        try:
            out[key] = _edit_value(key, entry.get(key, default), default)
        except (ValueError, OverflowError):
            out[key] = default
    if out["trim_end_ms"] is not None and out["trim_end_ms"] - out["trim_start_ms"] < 50:
        out["trim_start_ms"], out["trim_end_ms"] = 0, None
    return out


def normalize_hotkey(value) -> str | None:
    """Canonical portable text of ONE key combination ("alt+f12" -> "Alt+F12").

    None/"" -> None. Raises ValueError for unparsable text, multi-chord sequences
    ("Ctrl+K, Ctrl+C") and bare modifiers.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(tr("Invalid shortcut: {value}", value=repr(value)))
    text = value.strip()
    if not text:
        return None
    seq = QKeySequence.fromString(text, QKeySequence.SequenceFormat.PortableText)
    if seq.isEmpty():
        raise ValueError(tr("Invalid shortcut: {value}", value=repr(value)))
    if seq.count() != 1:
        raise ValueError(tr("Use a single key combination (e.g. Alt+F12), not a sequence"))
    key = seq[0].key()
    if key in (Qt.Key.Key_unknown, Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt,
               Qt.Key.Key_Meta, Qt.Key.Key_AltGr):
        raise ValueError(tr("The shortcut must include a key besides the modifiers"))
    return seq.toString(QKeySequence.SequenceFormat.PortableText)


def _coerce_setting(name: str, value, *, strict: bool):
    """Validate/coerce one settings value. strict=True raises ValueError, else returns default."""
    default = getattr(Settings(), name)
    if name in _ENUM_FIELDS:
        if value in _ENUM_FIELDS[name]:
            return value
        if strict:
            raise ValueError(tr("Invalid value for {field}: {value} (allowed: {allowed})",
                             field=name, value=repr(value),
                             allowed=", ".join(_ENUM_FIELDS[name])))
        return default
    if name in _BOOL_FIELDS:
        if isinstance(value, bool):
            return value
        if strict:
            raise ValueError(tr("Invalid value for {field}: {value} (expected a boolean)",
                             field=name, value=repr(value)))
        return default
    if name in _VOLUME_FIELDS:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            if strict:
                raise ValueError(tr("Invalid value for {field}: {value} (expected a number 0..1)",
                                 field=name, value=repr(value)))
            return default
        return _clamp_volume(value, default)
    if name in _SETTINGS_HOTKEYS:
        try:
            return normalize_hotkey(value)
        except ValueError:
            if strict:
                raise
            return default
    if name == "download_dir" and isinstance(value, str) and value.strip():
        expanded = os.path.expanduser(value.strip())
        if os.path.isabs(expanded):
            return os.path.normpath(expanded)
        if strict:
            raise ValueError(tr("The download folder must be an absolute path: {value}",
                             value=repr(value)))
        return default
    if name in _OPT_STR_FIELDS:
        if value is None or isinstance(value, str):
            return value if value != "" else None
        if strict:
            raise ValueError(tr("Invalid value for {field}: {value} (expected a string or None)",
                             field=name, value=repr(value)))
        return default
    raise ValueError(tr("Unknown setting: {name}", name=name))


_SETTINGS_FIELDS = tuple(f.name for f in dataclasses.fields(Settings))
_SOUND_FIELDS = frozenset(f.name for f in dataclasses.fields(Sound))


def _with_extras(known: dict, extras: dict | None) -> dict:
    """``known`` plus the unknown keys a newer version wrote (known keys always win)."""
    if extras:
        for key, value in extras.items():
            known.setdefault(key, value)
    return known


class Library(QObject):
    """Ordered sound library + settings with JSON persistence."""

    sounds_changed = Signal()            # add/remove/update/reorder
    settings_changed = Signal()

    def __init__(self, path: Path | None = None, parent=None):
        """``path`` is the config directory (default: XDG config dir). A path ending in
        ``.json`` is accepted too and used as the config file itself."""
        super().__init__(parent)
        p = Path(path) if path is not None else config_dir()
        if p.suffix.lower() == ".json":
            self._file = p
            self._dir = p.parent
        else:
            self._dir = p
            self._file = p / "config.json"
        self._icons_dir = self._dir / "icons"
        self._sounds: list[Sound] = []
        self.settings = Settings()
        self._extra: dict = {}           # unknown top-level keys, preserved on save
        # Forward compatibility: keys written by a newer version, kept as they are and saved back.
        self._settings_extra: dict = {}  # unknown keys of "settings"
        self._sound_extra: dict[str, dict] = {}   # sound id -> unknown keys of that sound entry
        self._file_version = CONFIG_VERSION       # "version" of the file, if newer than ours
        self._dirty = False
        # True when an existing config.json could not be read (I/O error, not a parse error):
        # this session must never overwrite it with the (empty) library it got.
        self._read_only = False

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DELAY_MS)
        self._save_timer.timeout.connect(self.flush)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.flush)

        self._load()

    # ------------------------------------------------------------------ paths
    @property
    def config_file(self) -> Path:
        return self._file

    @property
    def icons_dir(self) -> Path:
        return self._icons_dir

    # ------------------------------------------------------------------ queries
    @property
    def sounds(self) -> list[Sound]:
        return [dataclasses.replace(s) for s in self._sounds]

    def get(self, sound_id: str) -> Sound | None:
        s = self._find(sound_id)
        return dataclasses.replace(s) if s is not None else None

    def _find(self, sound_id: str) -> Sound | None:
        for s in self._sounds:
            if s.id == sound_id:
                return s
        return None

    def _require(self, sound_id: str) -> Sound:
        s = self._find(sound_id)
        if s is None:
            raise KeyError(sound_id)
        return s

    # ------------------------------------------------------------------ mutations
    @staticmethod
    def _validate_audio_path(path: str) -> str:
        if not isinstance(path, str) or not path:
            raise ValueError(tr("Invalid audio file path"))
        p = os.path.abspath(os.path.expanduser(path))
        if not os.path.isfile(p):
            raise ValueError(tr("Audio file not found: {path}", path=p))
        ext = os.path.splitext(p)[1].lower()
        if ext not in SUPPORTED_MEDIA_EXTS:
            raise ValueError(tr("Unsupported format: {ext}", ext=ext or tr("(no extension)")))
        return p

    def add_sound(self, path: str, name: str | None = None) -> Sound:
        p = self._validate_audio_path(path)
        if name is None or not str(name).strip():
            name = Path(p).stem
        sound = Sound(id=uuid.uuid4().hex, name=str(name).strip(), path=p)
        self._sounds.append(sound)
        self._changed_sounds()
        return dataclasses.replace(sound)

    def update_sound(self, sound_id: str, **fields) -> None:
        s = self._require(sound_id)
        new = dataclasses.replace(s)
        for key, value in fields.items():
            if key == "name":
                value = str(value).strip()
                if not value:
                    raise ValueError(tr("The name can't be empty"))
                new.name = value
            elif key == "path":
                new.path = self._validate_audio_path(value)
            elif key == "volume":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(tr("Invalid volume: {value}", value=repr(value)))
                new.volume = _clamp_volume(value, s.volume)
            elif key == "play_mode":
                if value is not None and value not in SAME_SOUND_POLICIES:
                    raise ValueError(tr("Invalid play mode: {value} (allowed: None, {allowed})",
                                     value=repr(value), allowed=", ".join(SAME_SOUND_POLICIES)))
                new.play_mode = value
            elif key == "stop_others":
                if value is not None and not isinstance(value, bool):
                    raise ValueError(tr("Invalid value for {field}: {value} (expected None, True or False)",
                                     field="stop_others", value=repr(value)))
                new.stop_others = value
            elif key == "loop":
                if not isinstance(value, bool):
                    raise ValueError(tr("Invalid value for {field}: {value} (expected a boolean)",
                                     field="loop", value=repr(value)))
                new.loop = value
            elif key in ("hotkey_play", "hotkey_stop"):
                setattr(new, key, normalize_hotkey(value))
            elif key in EDIT_FIELDS:
                setattr(new, key, _edit_value(key, value, getattr(s, key)))
            else:
                raise ValueError(tr("Field can't be changed: {field}", field=key))
        for key in ("hotkey_play", "hotkey_stop"):
            hk = getattr(new, key)
            if hk is not None and hk != getattr(s, key):
                owner = self.hotkey_owner(hk, exclude=(sound_id, key))
                if owner is not None:
                    raise ValueError(tr("Shortcut {key} is already used by: {owner}", key=hk, owner=owner))
        if new.hotkey_play is not None and new.hotkey_play == new.hotkey_stop:
            raise ValueError(tr("Play and Stop can't have the same shortcut"))
        if new.trim_end_ms is not None and new.trim_end_ms - new.trim_start_ms < 50:
            raise ValueError(tr("The part to keep must be at least 50 ms long"))
        if new != s:
            for f in ("name", "path", "volume", "play_mode", "stop_others", "loop",
                      "hotkey_play", "hotkey_stop", *EDIT_FIELDS):
                setattr(s, f, getattr(new, f))
            self._changed_sounds()

    def hotkey_owner(self, hotkey: str | None, exclude=None, settings=None) -> str | None:
        """Description (translated) of what already uses `hotkey` in this app, or None.

        `exclude` is (sound_id, field) or ("settings", <field in _SETTINGS_HOTKEYS>) to skip
        the slot being edited; `settings` (default: the current ones) are the app-wide keys
        to check against."""
        try:
            hk = normalize_hotkey(hotkey)
        except ValueError:
            return None
        if hk is None:
            return None
        settings = settings or self.settings
        for field in _SETTINGS_HOTKEYS:
            if exclude != ("settings", field) and getattr(settings, field) == hk:
                return _settings_hotkey_label(field)
        for snd in self._sounds:
            for field in ("hotkey_play", "hotkey_stop"):
                if exclude == (snd.id, field):
                    continue
                if getattr(snd, field) == hk:
                    if field == "hotkey_play":
                        return tr("«{name}» (play)", name=snd.name)
                    return tr("«{name}» (stop)", name=snd.name)
        return None

    def effective_play_mode(self, sound_id: str) -> str:
        """Per-sound play_mode override, or settings.same_sound_policy."""
        s = self._find(sound_id)
        if s is not None and s.play_mode in SAME_SOUND_POLICIES:
            return s.play_mode
        return self.settings.same_sound_policy

    def effective_stop_others(self, sound_id: str) -> bool:
        """Per-sound stop_others override, or settings.other_sounds_policy == "stop"."""
        s = self._find(sound_id)
        if s is not None and isinstance(s.stop_others, bool):
            return s.stop_others
        return self.settings.other_sounds_policy == "stop"

    def set_icon(self, sound_id: str, image_path: str | None) -> None:
        s = self._require(sound_id)
        target = self._icons_dir / f"{s.id}.png"
        if image_path is None:
            if s.icon is None and not target.exists():
                return
            self._remove_icon_file(s)
            s.icon = None
            self._changed_sounds()
            return
        image = self._load_icon_image(str(image_path))
        self._icons_dir.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
        if not image.save(str(tmp), "PNG"):
            tmp.unlink(missing_ok=True)
            raise ValueError(tr("Couldn't save the icon"))
        os.replace(tmp, target)
        s.icon = str(target)
        self._changed_sounds()

    @staticmethod
    def _load_icon_image(image_path: str) -> QImage:
        if not os.path.isfile(image_path):
            raise ValueError(tr("Image not found: {path}", path=image_path))
        ext = os.path.splitext(image_path)[1].lower()
        if ext not in SUPPORTED_IMAGE_EXTS:
            raise ValueError(tr("Unsupported image format: {ext}", ext=ext or tr("(no extension)")))
        reader = QImageReader(image_path)
        reader.setAutoTransform(True)
        size = reader.size()
        is_vector = bytes(reader.format().data()).lower() in (b"svg", b"svgz")
        if size.isValid() and size.width() > 0 and size.height() > 0:
            # Vector images are rendered directly at the target size (up or down);
            # raster images are only ever scaled down.
            if is_vector or size.width() > ICON_MAX_SIZE or size.height() > ICON_MAX_SIZE:
                reader.setScaledSize(size.scaled(QSize(ICON_MAX_SIZE, ICON_MAX_SIZE),
                                                 _keep_aspect()))
        image = reader.read()
        if image.isNull():
            raise ValueError(tr("Couldn't load the image: {error}", error=reader.errorString()))
        if image.width() > ICON_MAX_SIZE or image.height() > ICON_MAX_SIZE:
            image = image.scaled(ICON_MAX_SIZE, ICON_MAX_SIZE, _keep_aspect(), _smooth())
        return image

    def _remove_icon_file(self, s: Sound) -> None:
        candidates = {self._icons_dir / f"{s.id}.png"}
        if s.icon:
            ip = Path(s.icon)
            if ip.parent == self._icons_dir:   # never delete files outside our icons dir
                candidates.add(ip)
        for c in candidates:
            try:
                c.unlink(missing_ok=True)
            except OSError:
                pass

    def remove_sound(self, sound_id: str) -> None:
        s = self._require(sound_id)
        self._remove_icon_file(s)
        self._sounds.remove(s)
        self._sound_extra.pop(s.id, None)
        self._changed_sounds()

    def move_sound(self, sound_id: str, new_index: int) -> None:
        s = self._require(sound_id)
        old = self._sounds.index(s)
        new_index = max(0, min(int(new_index), len(self._sounds) - 1))
        if new_index == old:
            return
        self._sounds.pop(old)
        self._sounds.insert(new_index, s)
        self._changed_sounds()

    def update_settings(self, **fields) -> None:
        values = {}
        for key, value in fields.items():
            if key not in _SETTINGS_FIELDS:
                raise ValueError(tr("Unknown setting: {name}", name=key))
            values[key] = _coerce_setting(key, value, strict=True)
        new = dataclasses.replace(self.settings, **values)
        # Only keys set by this call are checked, against the other app-wide keys as they will
        # be after it (so a key can move from one to the other in one call).
        for key in _SETTINGS_HOTKEYS:
            if key in values and values[key] is not None \
                    and values[key] != getattr(self.settings, key):
                owner = self.hotkey_owner(values[key], exclude=("settings", key), settings=new)
                if owner is not None:
                    raise ValueError(tr("Shortcut {key} is already used by: {owner}",
                                        key=values[key], owner=owner))
        if new != self.settings:
            self.settings = new
            self._schedule_save()
            self.settings_changed.emit()

    # ------------------------------------------------------------------ persistence
    def _changed_sounds(self) -> None:
        self._schedule_save()
        self.sounds_changed.emit()

    def _schedule_save(self) -> None:
        self._dirty = True
        if QCoreApplication.instance() is None:
            self.flush()
        else:
            self._save_timer.start()

    def flush(self) -> None:
        """Write pending changes to disk now (atomic)."""
        self._save_timer.stop()
        if not self._dirty:
            return
        if self._read_only:
            self._dirty = False
            return
        self._dirty = False
        try:
            self._write()
        except OSError as exc:
            self._dirty = True
            print(f"soundboard: could not save the configuration: {exc}")

    def _to_json(self) -> dict:
        data = dict(self._extra)
        data["version"] = max(CONFIG_VERSION, self._file_version)
        data["settings"] = _with_extras(dataclasses.asdict(self.settings), self._settings_extra)
        data["sounds"] = [_with_extras(dataclasses.asdict(s), self._sound_extra.get(s.id))
                          for s in self._sounds]
        return data

    def _write(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_name(f".{self._file.name}.tmp-{os.getpid()}")
        payload = json.dumps(self._to_json(), indent=2, ensure_ascii=False)
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self._file)

    def _load(self) -> None:
        if not self._file.exists():
            return
        try:
            with open(self._file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError("top-level JSON is not an object")
        except FileNotFoundError:
            return
        except OSError as exc:
            # Permission/I/O error: the file may be perfectly fine, so leave it alone and do
            # not let this session replace it with an empty library.
            self._read_only = True
            print(f"soundboard: could not read the configuration {self._file} ({exc}); "
                  "it was left untouched and changes made in this session will NOT be saved",
                  file=sys.stderr)
            return
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            self._backup_corrupt(exc)
            return

        settings = data.get("settings")
        if isinstance(settings, dict):
            values = {}
            for key in _SETTINGS_FIELDS:
                if key in settings:
                    values[key] = _coerce_setting(key, settings[key], strict=False)
            if values.get("hotkey_pause") and values.get("hotkey_pause") == values.get("hotkey_stop_all"):
                values["hotkey_pause"] = None   # hand-edited clash: Stop all keeps the key
            self.settings = Settings(**values)
            self._settings_extra = {k: v for k, v in settings.items() if k not in _SETTINGS_FIELDS}

        seen: set[str] = set()
        sounds = data.get("sounds")
        for entry in sounds if isinstance(sounds, list) else []:
            sound = self._sound_from_json(entry, seen)
            if sound is not None:
                stored_icon = entry.get("icon")
                if sound.icon is None and isinstance(stored_icon, str) and stored_icon:
                    # Stored absolute path gone (config copied to another home, XDG_CONFIG_HOME
                    # changed): use the icon set_icon() keeps in this config's icons dir.
                    local = self._icons_dir / f"{sound.id}.png"
                    if local.is_file():
                        sound.icon = str(local)
                seen.add(sound.id)
                self._sounds.append(sound)
                extra = {k: v for k, v in entry.items() if k not in _SOUND_FIELDS}
                if extra:
                    self._sound_extra[sound.id] = extra

        self._extra = {k: v for k, v in data.items() if k not in ("version", "settings", "sounds")}
        version = data.get("version")
        if isinstance(version, int) and not isinstance(version, bool) and version > CONFIG_VERSION:
            self._file_version = version
            print(f"soundboard: {self._file} was written by a newer version (format {version}, "
                  f"this one knows {CONFIG_VERSION}); settings it doesn't know are kept as they are",
                  file=sys.stderr)

    @staticmethod
    def _sound_from_json(entry, seen: set[str]) -> Sound | None:
        if not isinstance(entry, dict):
            return None
        path = entry.get("path")
        if not isinstance(path, str) or not path:
            return None
        sid = entry.get("id")
        if not isinstance(sid, str) or not sid or sid in seen:
            sid = uuid.uuid4().hex
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            name = Path(path).stem
        icon = entry.get("icon")
        if not isinstance(icon, str) or not icon or not os.path.isfile(icon):
            icon = None
        play_mode = entry.get("play_mode")
        if play_mode not in SAME_SOUND_POLICIES:
            play_mode = None
        stop_others = entry.get("stop_others")
        if not isinstance(stop_others, bool):
            stop_others = None
        loop = entry.get("loop")
        hotkeys = {}
        for field in ("hotkey_play", "hotkey_stop"):
            try:
                hotkeys[field] = normalize_hotkey(entry.get(field))
            except ValueError:
                hotkeys[field] = None
        return Sound(id=sid, name=name, path=path, icon=icon,
                     volume=_clamp_volume(entry.get("volume", 1.0), 1.0),
                     play_mode=play_mode, stop_others=stop_others,
                     loop=loop if isinstance(loop, bool) else False, **hotkeys,
                     **_edits_from_json(entry))

    def _backup_corrupt(self, exc: Exception) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = self._file.with_name(f"{self._file.name}.bak-{stamp}")
        n = 1
        while backup.exists():
            backup = self._file.with_name(f"{self._file.name}.bak-{stamp}-{n}")
            n += 1
        try:
            os.replace(self._file, backup)
            print(f"soundboard: unreadable configuration ({exc}); moved to {backup}")
        except OSError as err:
            # Never write an empty library over a file that could not be moved aside.
            self._read_only = True
            print(f"soundboard: unreadable configuration ({exc}); backup failed: {err}; "
                  "it was left untouched and changes made in this session will NOT be saved",
                  file=sys.stderr)
            return
        self._dirty = True
        self.flush()


def _keep_aspect():
    from PySide6.QtCore import Qt
    return Qt.AspectRatioMode.KeepAspectRatio


def _smooth():
    from PySide6.QtCore import Qt
    return Qt.TransformationMode.SmoothTransformation
