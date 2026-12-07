"""Small integration contract; game algorithms live in the original projects."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys

ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1]))


@dataclass(frozen=True)
class Module:
    id: str
    entry: str
    app_class: str
    accent: str
    status_color: str
    icon: str
    fields: tuple[str, ...]

    @property
    def path(self):
        return ROOT / 'components' / self.id


MODULES = (
    Module('high_low', 'main_ui', 'HololiveBotUI', '#6D43AA', '#6D43AA', 'icon_transparent.png',
           ('language', 'strategy', 'start_display', 'stop_display')),
    Module('fishing', 'gui', 'FishingApp', '#72B6E8', '#1B6798', 'assets/fishing-hook.png',
           ('game_language', 'target_mode', 'target_amount', 'target', 'start_key',
            'start_shortcut_display', 'stop_key', 'shortcut_display', 'diagnostics')),
    Module('jump_rope', 'main_ui', 'JumpRopeApp', '#FFE36A', '#8A6800', 'assets/jump-rope.png',
           ('language', 'target', 'start_key', 'start_shortcut_display', 'stop_key',
            'shortcut_display', 'diagnostics', 'timing', 'score_mode', 'score_amount')),
    Module('cooking', 'gui', 'CookingApp', '#F15B60', '#F15B60', 'assets/cooking-icon.png',
           ('language', 'games', 'developer_mode', 'start_key', 'stop_key',
            'start_display', 'stop_display')),
    Module('puka_puka', 'puka_ui', 'PukaPukaApp', '#117D85', '#117D85', 'tiles.png', ('rounds', 'auto_refill', 'diagnostics')),
)
BY_ID = {module.id: module for module in MODULES}
