from __future__ import annotations

from holodori.storage import write_json

import json
import os
from pathlib import Path
import re

from .physical_keys import NAMED_KEYS, canonical_hotkey, captured_hotkey, hotkeys_conflict, parse_stop_hotkey


LANGUAGES = ('繁體中文', 'English', '日本語', '한국어', 'Indonesian', '简体中文')
DEFAULT_SETTINGS = {'language': '繁體中文', 'start_key': 'F8', 'stop_key': 'Insert'}
_CAPTURE_ERROR_EN = (
    ('無法確認遊戲視窗是否在前景', 'Cannot confirm whether the game window is in the foreground'),
    ('遊戲視窗已失去焦點、隱藏或關閉', 'Game window lost focus, is hidden, or closed'),
    ('無法讀取遊戲客戶區', 'Cannot read game client area'),
    ('遊戲視窗沒有可擷取的客戶區', 'Game window has no capturable client area'),
    ('遊戲客戶區不在顯示器內', 'Game client area is outside any display'),
    ('遊戲客戶區須完整位於同一台顯示器', 'Game client area must stay completely on one display'),
    ('此模式需要遊戲完整位於主螢幕', 'This mode requires the game to be completely on the primary display'),
    ('找不到遊戲所在螢幕的 DXGI 輸出', 'Could not find the DXGI output for the game display'),
    ('無法釋放 DXGI 擷取', 'Cannot release DXGI capture'),
    ('DXGI 擷取已關閉', 'DXGI capture is closed'),
    ('已停止擷取', 'Capture stopped'),
    ('無法啟動 DXGI 擷取：', 'Cannot start DXGI capture: '),
    ('擷取期間遊戲視窗移動或縮放', 'Game window moved or resized during capture'),
    ('DXGI 擷取已中斷', 'DXGI capture interrupted'),
    ('DXGI 畫面尺寸或格式不吻合', 'DXGI frame size or format mismatch'),
    ('無法還原遊戲視窗，請手動切回遊戲後重新開始。', 'Cannot restore the game window. Switch back to the game and restart.'),
    ('遊戲視窗未完成還原，請手動切回遊戲後重新開始。', 'Game window did not finish restoring. Switch back to the game and restart.'),
    ('無法切換到遊戲，請手動切回遊戲後按開始快捷鍵。', 'Cannot switch to the game. Focus it manually and press the start shortcut.'),
)
_SHARED_ERROR_TW = (
    ('Diagnostic ZIP verification failed', '診斷包驗證失敗'),
    ('Diagnostic ZIP contains duplicate entries', '診斷包包含重複項目'),
    ('Cannot read monitor work area', '無法讀取螢幕工作區'),
    ('Cannot read native frame size', '無法讀取視窗邊框尺寸'),
)
_ZIP_SIZE_LIMIT_RE = re.compile(r'Diagnostic ZIP size (\d+) exceeds limit (\d+)')


def log_language(language: str | None) -> str:
    return 'zh-TW' if language in ('繁體中文', '简体中文', 'zh-TW', 'zh-CN', 'tw', 'zh') else 'en'


def localize_capture_error(message: str, language: str | None) -> str:
    text = str(message)
    if log_language(language) == 'zh-TW':
        text = _ZIP_SIZE_LIMIT_RE.sub(r'診斷包大小（\1 位元組）超出上限（\2 位元組）', text)
        for src, dst in _SHARED_ERROR_TW:
            if src in text:
                text = text.replace(src, dst)
        return text
    for src, dst in _CAPTURE_ERROR_EN:
        if src in text:
            text = text.replace(src, dst)
    return text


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
    normalized = normalize_settings(settings)
    write_json(settings_path(), normalized, indent=2, newline=True)
