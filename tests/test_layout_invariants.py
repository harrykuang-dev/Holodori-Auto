import ast
import io
import os
from pathlib import Path
import tempfile
import time
import tkinter as tk
from tkinter import font as tkfont, ttk
import tokenize
import unittest
from unittest.mock import patch

from holodori.app import HolodoriApp, configure_tab_styles, tab_label, wrap_tab_text
from holodori.modules import MODULES, ROOT
from holodori.settings import LANGUAGES
from holodori.tk_theme import FluentTheme, PAGE_MARGIN, configure_ui_fonts
from holodori.windows import enable_dpi_awareness

MIT_FILE = 'holodori/physical_keys.py'
MIT_COMMENT = '# Notice: components/high_low/licenses/jump-rope-MIT.txt'


def _source_py_files():
    files = [ROOT / 'main.py']
    for folder in ('holodori', 'components', 'tools', 'tests'):
        files.extend(sorted((ROOT / folder).rglob('*.py')))
        files.extend(sorted((ROOT / folder).rglob('*.pyw')))
    return [path for path in files if path.is_file() and '__pycache__' not in path.parts]


def _uses_runtime_doc(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == '__doc__':
            return True
        if isinstance(node, ast.Attribute) and node.attr == '__doc__':
            return True
    return False


class LayoutAndCleanlinessInvariantTests(unittest.TestCase):
    def test_rounded_tab_styles(self):
        root = tk.Tk()
        root.withdraw()
        try:
            theme = FluentTheme(root, lambda value: max(1, round(value * 1.25)))
            captured = {}
            orig_create = theme.style.element_create
            def spy_create(name, etype, *args, **kwargs):
                if etype == 'image' and name.endswith('.tab'):
                    captured[name] = args
                return orig_create(name, etype, *args, **kwargs)
            theme.style.element_create = spy_create
            configure_tab_styles(theme)
            for name in ('Tab.TButton', *(f'{module.id}.Tab.TButton' for module in MODULES)):
                self.assertEqual(str(theme.style.lookup(name, 'width')), '0', name)
                self.assertEqual(str(theme.style.lookup(name, 'anchor')), 'n', name)
                layout = theme.style.layout(name)
                self.assertTrue(layout and layout[0][0].endswith('.tab'), (name, layout))
            def resolve_state_image(args, active_states):
                default_img, *specs = args
                for spec in specs:
                    *states, img = spec
                    if all(st in active_states for st in states):
                        return img
                return default_img
            def pixel_rgb(photo, x, y):
                raw = root.tk.call(str(photo), 'get', x, y)
                return tuple(int(v) for v in (raw if isinstance(raw, (tuple, list)) else str(raw).split()))
            def border_rgb(photo):
                return pixel_rgb(photo, photo.width() // 2, 1)
            def fill_rgb(photo):
                return pixel_rgb(photo, photo.width() // 2, photo.height() // 2)
            for module in MODULES:
                args = captured[f'Fluent.{module.id}.Tab.tab']
                normal_img = resolve_state_image(args, set())
                normal_border = border_rgb(normal_img)
                self.assertNotEqual(normal_border, fill_rgb(normal_img), module.id)
                for st in ({'active'}, {'pressed'}, {'focus'}, {'focus', 'active'}, {'focus', 'pressed'}):
                    img = resolve_state_image(args, st)
                    self.assertEqual(border_rgb(img), normal_border, (module.id, st))
            tab_args = captured['Fluent.Tab.tab']
            normal_tab = resolve_state_image(tab_args, set())
            self.assertEqual(border_rgb(normal_tab), fill_rgb(normal_tab))
            focus_border = border_rgb(resolve_state_image(tab_args, {'focus'}))
            self.assertNotEqual(focus_border, fill_rgb(normal_tab))
            for st in ({'focus', 'active'}, {'focus', 'pressed'}):
                img = resolve_state_image(tab_args, st)
                self.assertNotEqual(border_rgb(img), fill_rgb(img), st)
                self.assertLess(abs(border_rgb(img)[0] - focus_border[0]), 15, st)
        finally:
            root.destroy()

    def test_wrap_tab_text_all_languages_and_dpis(self):
        root = tk.Tk()
        root.withdraw()
        try:
            for dpi in (96, 120, 144):
                configure_ui_fonts(root, dpi=dpi)
                scale = dpi / 96
                px = lambda value: round(value * scale)
                measure = tkfont.nametofont('TkDefaultFont', root=root).measure
                width = round(450 * dpi / 120)
                nav_width = width - 2 * px(PAGE_MARGIN)
                cell_width = max(1, (nav_width - px(3) * (len(MODULES) - 1)) // len(MODULES) - px(4))
                for language in LANGUAGES:
                    for index, module in enumerate(MODULES):
                        raw = tab_label(language, module, index)
                        wrapped = wrap_tab_text(raw, measure, cell_width)
                        self.assertNotIn('-', wrapped, (dpi, language, module.id, wrapped))
                        self.assertEqual(wrapped.replace('\n', ' ' if ' ' in raw else ''), raw)
                        for line in wrapped.split('\n'):
                            if len(line) > 1:
                                self.assertLessEqual(measure(line), cell_width + 2, (dpi, language, raw, wrapped))
                if dpi == 120:
                    self.assertEqual(wrap_tab_text('いかだ将棋', measure, cell_width), 'いかだ\n将棋')
                    self.assertEqual(wrap_tab_text('ハイ＆ロー', measure, cell_width), 'ハイ＆\nロー')
        finally:
            root.destroy()

    def test_live_switch_zero_vertical_jitter_and_flush_edges(self):
        enable_dpi_awareness()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LOCALAPPDATA': tmp}):
            root = tk.Tk()
            app = HolodoriApp(root, smoke=True)
            positions = {}
            try:
                for index, module in enumerate(MODULES):
                    if index > 0:
                        app.select(module.id)
                    deadline = time.monotonic() + 20.0
                    while time.monotonic() < deadline:
                        root.update()
                        status = app.last_status or {}
                        layout = status.get('layout', {})
                        if (
                            app.active == module.id
                            and app.ready
                            and status.get('module') == module.id
                            and layout.get('first_card')
                            and layout.get('status_card', {}).get('visible')
                        ):
                            time.sleep(0.2)
                            root.update()
                            break
                        time.sleep(0.03)
                    else:
                        self.fail(f'Timed out switching to {module.id}')

                    for candidate in MODULES:
                        button = app.buttons[candidate.id]
                        self.assertIsInstance(button, ttk.Button)
                        expected_style = f'{candidate.id}.Tab.TButton' if candidate.id == module.id else 'Tab.TButton'
                        self.assertEqual(str(button.cget('style')), expected_style)

                    rx, ry = root.winfo_rootx(), root.winfo_rooty()
                    layout = app.last_status['layout']
                    fc = layout['first_card']
                    sc = layout['status_card']
                    body_x = app.body.winfo_rootx() - rx
                    body_y = app.body.winfo_rooty() - ry
                    shared_left = app.shared_card.winfo_rootx() - rx
                    shared_right = shared_left + app.shared_card.winfo_width()
                    tab0 = app.buttons[MODULES[0].id]
                    tab4 = app.buttons[MODULES[-1].id]
                    tab_left = tab0.winfo_rootx() - rx
                    tab_right = tab4.winfo_rootx() - rx + tab4.winfo_width()
                    card_left = body_x + fc['left']
                    card_right = body_x + fc['right']
                    footer_left = app.footer.winfo_rootx() - rx
                    footer_right = footer_left + app.footer.winfo_width()

                    for edge in (tab_left, card_left, footer_left):
                        self.assertLessEqual(abs(edge - shared_left), 1, (module.id, edge, shared_left))
                    for edge in (tab_right, card_right, footer_right):
                        self.assertLessEqual(abs(edge - shared_right), 1, (module.id, edge, shared_right))

                    log_card = layout.get('log_card', {})
                    self.assertTrue(log_card, module.id)
                    self.assertLessEqual(abs(log_card['bottom_gap']), 1, (module.id, log_card))

                    positions[module.id] = (
                        body_y,
                        body_y + fc['top'],
                        body_y + sc['status_top'],
                        body_y + sc['count_top'],
                        layout['card_gap'],
                    )
                self.assertEqual(len(set(positions.values())), 1, positions)
            finally:
                app.close()
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    try:
                        if not root.winfo_exists():
                            break
                        root.update()
                    except tk.TclError:
                        break
                    time.sleep(0.03)

    def test_no_stray_comments_or_non_runtime_docstrings(self):
        stray_comments = []
        stray_docstrings = []
        mit_found = False
        for path in _source_py_files():
            rel = path.relative_to(ROOT).as_posix()
            src = path.read_text(encoding='utf8')
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                if tok.type == tokenize.COMMENT:
                    if rel == MIT_FILE and tok.string.strip() == MIT_COMMENT:
                        mit_found = True
                    else:
                        stray_comments.append(f'{rel}:{tok.start[0]}: {tok.string}')
            tree = ast.parse(src)
            keep_module_doc = _uses_runtime_doc(tree)
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    if (
                        node.body
                        and isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Constant)
                        and isinstance(node.body[0].value.value, str)
                    ):
                        if isinstance(node, ast.Module) and keep_module_doc:
                            continue
                        stray_docstrings.append(f'{rel}:{node.body[0].lineno}')
        self.assertTrue(mit_found, f'Required MIT notice missing in {MIT_FILE}')
        self.assertEqual(stray_comments, [], stray_comments[:10])
        self.assertEqual(stray_docstrings, [], stray_docstrings[:10])


if __name__ == '__main__':
    unittest.main()
