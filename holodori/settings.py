"""Shared interface language and physical shortcuts for Holodori-Auto.

Shared preferences have their own directory. High & Low preferences seed
the first launch when available.
"""
from __future__ import annotations

from holodori.storage import write_json

import json
import os
from pathlib import Path

from .physical_keys import NAMED_KEYS, canonical_hotkey, captured_hotkey, hotkeys_conflict, parse_stop_hotkey


LANGUAGES = ('繁體中文', 'English', '日本語', '한국어', 'Indonesian', '简体中文')
DEFAULT_SETTINGS = {'language': '繁體中文', 'start_key': 'F8', 'stop_key': 'Insert'}


def _data_root() -> Path:
    return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')


def settings_path() -> Path:
    return _data_root() / 'HolodoriAuto' / 'settings.json'


def normalize_settings(settings: dict) -> dict:
    if not isinstance(settings, dict):
        raise ValueError('Settings must be an object')
    language = settings.get('language')
    if not isinstance(language, str) or language not in LANGUAGES:
        raise ValueError('Unsupported interface language')
    try:
        start = canonical_hotkey(settings['start_key'])
        stop = canonical_hotkey(settings['stop_key'])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError('Invalid start or stop shortcut') from error
    if hotkeys_conflict(start, stop):
        raise ValueError('Start and stop shortcuts must not overlap')
    return {'language': language, 'start_key': start, 'stop_key': stop}


def _read_settings(path: Path) -> dict:
    return normalize_settings(json.loads(path.read_text(encoding='utf-8-sig')))


def load_settings() -> dict:
    """Read shared preferences, optionally seed from valid legacy preferences.

    Loading never writes files. A damaged existing shared file falls back to
    defaults; only an absent shared file permits first-launch legacy seeding.
    """
    try:
        return _read_settings(settings_path())
    except FileNotFoundError:
        legacy = _data_root() / 'HololiveDreamsHighLowAuto' / 'settings.json'
        try:
            return _read_settings(legacy)
        except (OSError, UnicodeError, ValueError, TypeError):
            return DEFAULT_SETTINGS.copy()
    except (OSError, UnicodeError, ValueError, TypeError):
        return DEFAULT_SETTINGS.copy()


def save_settings(settings: dict) -> None:
    """Validate first, then atomically replace only the shared settings file."""
    normalized = normalize_settings(settings)
    write_json(settings_path(), normalized, indent=2, newline=True)
