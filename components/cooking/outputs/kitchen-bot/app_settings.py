"""Validated global shortcuts for Collect Cooking."""
from holodori.physical_keys import (
    NAMED_KEYS,
    StartHotkey,
    canonical_hotkey,
    captured_hotkey,
    hotkeys_conflict,
    parse_stop_hotkey,
    stop_hotkey_pressed,
)

__all__ = [
    'NAMED_KEYS', 'StartHotkey', 'canonical_hotkey', 'captured_hotkey',
    'hotkeys_conflict', 'parse_stop_hotkey', 'stop_hotkey_pressed',
]
