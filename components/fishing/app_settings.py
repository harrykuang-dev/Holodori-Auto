"""In-memory counters and validated, persistent shortcut preferences."""

from holodori.storage import write_json
import json
import os
from pathlib import Path

from holodori.physical_keys import (
    NAMED_KEYS,
    StartHotkey,
    canonical_hotkey,
    captured_hotkey,
    hotkeys_conflict,
    parse_stop_hotkey,
    stop_hotkey_pressed,
)

DEFAULT_SHORTCUTS = {'start_key': 'F8', 'stop_key': 'F9'}


def shortcuts_path():
    return Path(os.environ.get('LOCALAPPDATA', Path.home()/'AppData'/'Local'))/'HololiveFishingAuto'/'shortcuts.json'


def validated_shortcuts(values):
    if not isinstance(values, dict):
        raise ValueError('Shortcut preferences must be an object')
    result = {key: values.get(key) for key in DEFAULT_SHORTCUTS}
    if not all(isinstance(value, str) for value in result.values()):
        raise ValueError('Start and stop shortcuts must be strings')
    result = {key: canonical_hotkey(value.strip()) for key, value in result.items()}
    if hotkeys_conflict(result['start_key'], result['stop_key']):
        raise ValueError('Start and stop shortcuts must not overlap')
    return result


def load_shortcuts():
    try:
        return validated_shortcuts(json.loads(shortcuts_path().read_text(encoding='utf-8-sig')))
    except (OSError, UnicodeError, ValueError, TypeError):
        return DEFAULT_SHORTCUTS.copy()


def save_shortcuts(values):
    normalized = validated_shortcuts(values)
    write_json(shortcuts_path(), normalized, indent=2, newline=True)


class FishingCounter:
    """In-memory count for one start; never reads/writes files."""
    def __init__(self):
        self.total = 0
        self.run_catches = 0

    def begin_run(self):
        self.total = 0
        self.run_catches = 0

    def update(self, catches):
        if catches < self.run_catches:
            raise ValueError('Catch count moved backwards within a run')
        self.total += catches-self.run_catches
        self.run_catches = catches
        return self.total

    def remaining(self, target):
        return max(0,target-self.total) if target else 0
