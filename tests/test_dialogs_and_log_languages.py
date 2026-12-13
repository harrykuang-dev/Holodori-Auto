from contextlib import contextmanager
import importlib.util
from pathlib import Path
import sys
import tkinter as tk
from tkinter import font as tkfont
import unittest
from unittest.mock import patch

from holodori.modules import ROOT
from holodori.settings import LANGUAGES, localize_capture_error, log_language
from holodori.tk_theme import _wrap_link_text, configure_ui_fonts, wrap_dialog_text


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def _isolated_component(component_dir):
    saved_modules = dict(sys.modules)
    saved_path = list(sys.path)
    sys.path.insert(0, str(component_dir))
    for conflict in (
        'app_locale', 'app_settings', 'auto_bot', 'auto_fishing', 'batch_session',
        'board_model', 'bot_control', 'bot_vision', 'daily_accounting', 'diagnostic_store',
        'diagnostics', 'fluent_theme', 'game_window', 'global_hotkey', 'gui',
        'hotkey_settings', 'main_ui', 'model_selection', 'pilot', 'puka_ui',
        'session_diagnostics', 'shared_gate', 'solver', 'startup_trace',
        'timing_control', 'ui_text', 'user_storage', 'vision', 'win_window',
    ):
        sys.modules.pop(conflict, None)
    components_root = str((ROOT / 'components').resolve()).lower()
    try:
        yield
    finally:
        sys.path[:] = saved_path
        for name, mod in list(sys.modules.items()):
            if name not in saved_modules:
                mod_file = getattr(mod, '__file__', None) or ''
                if mod_file and str(Path(mod_file).resolve()).lower().startswith(components_root):
                    sys.modules.pop(name, None)
        for name, mod in saved_modules.items():
            if sys.modules.get(name) is not mod:
                sys.modules[name] = mod


class DialogTypographyAndLogLanguageTests(unittest.TestCase):
    def test_dialog_wrapping_eliminates_ragged_cjk_breaks_and_url_splits(self):
        hl = _load_module('_dlg_hl', ROOT / 'components' / 'high_low' / 'app_locale.py')
        fi = _load_module('_dlg_fi', ROOT / 'components' / 'fishing' / 'app_locale.py')
        jr = _load_module('_dlg_jr', ROOT / 'components' / 'jump_rope' / 'app_locale.py')
        ck = _load_module('_dlg_ck', ROOT / 'components' / 'cooking' / 'ui_text.py')
        pk = _load_module('_dlg_pk', ROOT / 'components' / 'puka_puka' / 'puka_ui.py')

        paragraphs = []
        for code in ('tw', 'zh', 'en', 'ja', 'ko', 'id'):
            paragraphs.append((f'hl:{code}:legacy', hl.TEXT[code]['legacy_help']))
            paragraphs.append((f'hl:{code}:phased', hl.TEXT[code]['phased_help']))
        for code in ('zh-TW', 'zh-CN', 'en', 'ja', 'ko', 'id'):
            before, _, after = fi.text(code, 'developer_help', path='__P__').partition('__P__')
            paragraphs.append((f'fi:{code}:body', before.rstrip()))
            paragraphs.append((f'fi:{code}:detail', after.strip()))
            paragraphs.append((f'jr:{code}:help', jr.text(code, 'help') + '\n\n' + jr.text(code, 'help_location')))
            paragraphs.append((f'jr:{code}:usage', jr.text(code, 'help_usage')))
        for name in LANGUAGES:
            paragraphs.append((f'ck:{name}:body', ck.UI[name]['diagnostic_body']))
            paragraphs.append((f'ck:{name}:detail', ck.UI[name]['diagnostic_detail']))
            copy = dict(zip(pk.TEXT_FIELDS, pk.COPY[name]))
            paragraphs.append((f'pk:{name}:body', copy['diagnostic_body']))
            paragraphs.append((f'pk:{name}:detail', copy['diagnostic_detail']))

        urls = (
            'https://github.com/harrykuang-dev/Hololive-Dreams-Fishing-Auto',
            'https://github.com/harrykuang-dev/Hololive-Dreams-Jump-Rope-Auto',
            'https://github.com/harrykuang-dev/Hololive-Dreams-Collect-Cooking-Auto',
            'https://github.com/harrykuang-dev/Holodori-Auto',
        )
        protected_tokens = ('19,800', '10,000', '6,400', 'diagnostics.json', 'diagnostics.zip')
        no_start = set('，。；：、！？）」』】》〉…·％%)]}.,;:!?')

        root = tk.Tk()
        root.withdraw()
        try:
            for dpi in (96, 120, 144):
                configure_ui_fonts(root, dpi=dpi)
                body_font = tkfont.nametofont('TkDefaultFont', root=root)
                link_font = tkfont.nametofont('UiLinkFont', root=root)
                wrap = round(480 * dpi / 96)

                for url in urls:
                    wrapped_url = _wrap_link_text(url, link_font, wrap)
                    self.assertNotIn('\n', wrapped_url, f'dpi={dpi} url={url}')
                    self.assertLessEqual(link_font.measure(wrapped_url), wrap)

                long_path = r'C:\Users\very_long_username_example\AppData\Local\HololiveCollectCookingAuto\diagnostics\20261214-001910'
                wrapped_path = _wrap_link_text(long_path, link_font, wrap)
                self.assertIn('\n', wrapped_path)
                for line in wrapped_path.splitlines()[:-1]:
                    self.assertTrue(line.endswith('\\'), f'dpi={dpi} line={line!r}')
                    self.assertLessEqual(link_font.measure(line), wrap)

                for label, source in paragraphs:
                    wrapped = wrap_dialog_text(source, body_font, wrap)
                    self.assertEqual(''.join(wrapped.split()), ''.join(source.split()), f'dpi={dpi} {label}')
                    for token in protected_tokens:
                        if token in source:
                            self.assertIn(token, wrapped, f'dpi={dpi} {label} split {token}')
                    for block in wrapped.split('\n\n'):
                        lines = [ln for ln in block.splitlines() if ln]
                        for index, line in enumerate(lines):
                            width = body_font.measure(line)
                            self.assertLessEqual(width, wrap, f'dpi={dpi} {label} overflow {line!r}')
                            self.assertNotIn(line[0], no_start, f'dpi={dpi} {label} kinsoku {line!r}')
                            if index < len(lines) - 1:
                                self.assertGreaterEqual(width, wrap * 0.72, f'dpi={dpi} {label} ragged {line!r}')
        finally:
            root.destroy()

    def test_log_language_mapping_and_capture_error_localization(self):
        for lang in ('繁體中文', '简体中文', 'zh-TW', 'zh-CN', 'tw', 'zh'):
            self.assertEqual(log_language(lang), 'zh-TW')
        for lang in ('English', '日本語', '한국어', 'Indonesian', 'en', 'ja', 'ko', 'id'):
            self.assertEqual(log_language(lang), 'en')
        self.assertEqual(
            localize_capture_error('遊戲視窗已失去焦點、隱藏或關閉', '简体中文'),
            '遊戲視窗已失去焦點、隱藏或關閉',
        )
        self.assertEqual(
            localize_capture_error('遊戲視窗已失去焦點、隱藏或關閉', '日本語'),
            'Game window lost focus, is hidden, or closed',
        )

    def test_runtime_logs_use_only_traditional_chinese_and_english_across_all_five_modes(self):
        root = tk.Tk()
        root.withdraw()
        try:
            with _isolated_component(ROOT / 'components' / 'high_low'):
                import app_locale as hl_locale
                import main_ui as hl_ui
                app = object.__new__(hl_ui.HololiveBotUI)
                app.language = tk.StringVar(root, value='繁體中文')
                for name in LANGUAGES:
                    app.language.set(name)
                    expected = 'tw' if name in ('繁體中文', '简体中文') else 'en'
                    self.assertEqual(app.log_tr('credit', amount=1000), hl_locale.text(expected, 'credit', amount=1000))
                    self.assertEqual(app.log_tr('failed'), hl_locale.text(expected, 'failed'))
                    self.assertEqual(app.log_tr('hotkey_error', key='F8'), hl_locale.text(expected, 'hotkey_error', key='F8'))
                    err = app.log_tr('error_detail', detail='遊戲視窗已失去焦點、隱藏或關閉')
                    if expected == 'tw':
                        self.assertIn('遊戲視窗已失去焦點', err)
                    else:
                        self.assertIn('Game window lost focus', err)

            with _isolated_component(ROOT / 'components' / 'fishing'):
                import app_locale as fi_locale
                import gui as fi_gui
                for lang_code in fi_locale.GAME_LANGUAGES.values():
                    expected = 'zh-TW' if lang_code in ('zh-TW', 'zh-CN') else 'en'
                    err = fi_gui.FishingApp._localize_log_error('找不到視窗：hololive-Dreams', lang_code)
                    if expected == 'zh-TW':
                        self.assertIn('找不到視窗', err)
                    else:
                        self.assertIn('Game window not found', err)

            with _isolated_component(ROOT / 'components' / 'jump_rope'):
                import app_locale as jr_locale
                import main_ui as jr_ui
                app = object.__new__(jr_ui.JumpRopeApp)
                app.language = tk.StringVar(root, value='繁體中文')
                for name in LANGUAGES:
                    app.language.set(name)
                    expected = 'zh-TW' if name in ('繁體中文', '简体中文') else 'en'
                    self.assertEqual(app.log_tr('session_start', target=3), jr_locale.text(expected, 'session_start', target=3))
                    self.assertEqual(app.log_reason('focus_lost'), jr_locale.text(expected, 'reason_focus_lost'))
                    worker_line = app.localize_log('12:00:00  正在準備辨識模型')
                    if expected == 'zh-TW':
                        self.assertIn('正在準備辨識模型', worker_line)
                    else:
                        self.assertIn('Preparing recognition model', worker_line)

            with _isolated_component(ROOT / 'components' / 'cooking'):
                sys.path.insert(0, str(ROOT / 'components' / 'cooking' / 'outputs' / 'kitchen-bot'))
                import gui as ck_gui
                app = object.__new__(ck_gui.CookingApp)
                app.language = tk.StringVar(root, value='繁體中文')
                for name in LANGUAGES:
                    app.language.set(name)
                    sample = 'Loading Collect Cooking models… resnet101\nModel ready. Waiting for an explicit start request.\n{"completed": 2, "steps": 9}'
                    formatted = app.format_worker_log(sample)
                    if name in ('繁體中文', '简体中文'):
                        self.assertIn('正在載入料理模型… resnet101', formatted)
                        self.assertIn('模型已就緒', formatted)
                        self.assertIn('進度：已完成 2 道', formatted)
                        self.assertIn('診斷包已儲存', app.log_tr('diagnostic_saved'))
                    else:
                        self.assertIn('Loading Collect Cooking models… resnet101', formatted)
                        self.assertIn('Model ready.', formatted)
                        self.assertIn('Diagnostic ZIP saved', app.log_tr('diagnostic_saved'))

            with _isolated_component(ROOT / 'components' / 'puka_puka'):
                import diagnostics as pk_diag
                import puka_ui as pk_ui
                app = object.__new__(pk_ui.PukaPukaApp)
                app.language = tk.StringVar(root, value='繁體中文')
                app.log = tk.Text(root, state='disabled')
                for name in LANGUAGES:
                    app.language.set(name)
                    log_key = '繁體中文' if name in ('繁體中文', '简体中文') else 'English'
                    app.text = dict(zip(pk_ui.TEXT_FIELDS, pk_ui.COPY[name]))
                    app.log_text = dict(zip(pk_ui.TEXT_FIELDS, pk_ui.COPY[log_key]))
                    app.log.configure(state='normal')
                    app.log.delete('1.0', 'end')
                    app.log.configure(state='disabled')
                    app.log_event('starting')
                    app.log_event('move', '部署队长→B2', 1, 5)
                    app.log_event('reply', 'A1→B1', 'B2=绿龟，A1=空')
                    app.log_event('error', '游戏窗口已失去焦点')
                    output = app.log.get('1.0', 'end')
                    if name in ('繁體中文', '简体中文'):
                        self.assertIn('正在切換到遊戲', output)
                        self.assertIn('落子 部署隊長→B2（5 手）', output)
                        self.assertIn('已確認對手落子  B2=綠龜，A1=空', output)
                        self.assertIn('遊戲視窗已失去焦點', output)
                        self.assertNotIn('队长', output)
                    else:
                        self.assertIn('Switching to the game', output)
                        self.assertIn('Move Drop King -> B2 (5 plies)', output)
                        self.assertIn('Confirmed the opponent’s move  B2=Turtle, A1=Empty', output)
                        self.assertIn('Game window lost focus', output)
                grid_tw = pk_diag.format_board_grid([1, 0, -2, 0] + [0] * 8, 3, lang='zh-TW')
                grid_en = pk_diag.format_board_grid([1, 0, -2, 0] + [0] * 8, 3, lang='en')
                self.assertIn('A1:藍隊長', grid_tw)
                self.assertIn('C1:橘鯨魚', grid_tw)
                self.assertIn('A1:+King', grid_en)
                self.assertIn('C1:-Whal', grid_en)
        finally:
            root.destroy()


if __name__ == '__main__':
    unittest.main()
