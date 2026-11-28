"""Tiny translation layer.

Source strings in the code are English. Translations live in JSON catalogs:
``soundboard/locales/<lang>/*.json``, each a flat ``{"English source": "Translation"}`` object;
all files of a language are merged (one file per area avoids merge conflicts).

Usage::

    from .i18n import tr
    label.setText(tr("Add sounds"))
    msg = tr("Shortcut {key} is already used by: {owner}", key=hk, owner=who)

Placeholders use ``str.format`` names and must appear identically in the translation.
Rules: never call ``tr()`` at import time (module-level constants): the language is chosen
after startup. Changing the language needs a restart of the app.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

LANGUAGES = {"it": "Italiano", "en": "English"}   # code -> name shown in its own language
LANGUAGE_SETTINGS = ("auto", "it", "en")
_LOCALES_DIR = Path(__file__).resolve().parent / "locales"

_lang: str | None = None
_catalog: dict[str, str] = {}


def system_language() -> str:
    """'it' when the desktop locale is Italian, else 'en' (the fallback for every other locale)."""
    try:
        from PySide6.QtCore import QLocale
        name = QLocale.system().name()
    except Exception:
        name = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    code = name.split("_")[0].split(".")[0].lower()
    return code if code in LANGUAGES else "en"


def resolve(setting: str | None) -> str:
    """Language code for a Settings.language value. Env SOUNDBOARD_LANG overrides (tests)."""
    env = os.environ.get("SOUNDBOARD_LANG", "").strip().lower()
    if env in LANGUAGES:
        return env
    if setting in LANGUAGES:
        return setting
    return system_language()


def load_catalog(lang: str) -> dict[str, str]:
    catalog: dict[str, str] = {}
    folder = _LOCALES_DIR / lang
    if lang == "en" or not folder.is_dir():
        return catalog
    for f in sorted(folder.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"soundboard: translation file ignored ({f.name}): {exc}")
            continue
        if isinstance(data, dict):
            catalog.update({str(k): str(v) for k, v in data.items() if isinstance(v, str)})
    return catalog


def init(setting: str | None = None) -> str:
    """Select the language (from Settings.language) and load its catalog. Returns the code."""
    global _lang, _catalog
    _lang = resolve(setting)
    _catalog = load_catalog(_lang)
    return _lang


def current() -> str:
    if _lang is None:
        init(None)
    return _lang  # type: ignore[return-value]


def tr(text: str, /, **kwargs) -> str:
    """Translate an English source string; format ``{name}`` placeholders with kwargs."""
    if _lang is None:
        init(None)
    out = _catalog.get(text, text)
    if kwargs:
        try:
            return out.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return text.format(**kwargs)
    return out
