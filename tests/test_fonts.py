"""Static cleanliness and runtime font invariants across host and all five features."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tkinter as tk
from tkinter import font as tkfont
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from holodori.modules import MODULES, ROOT
from holodori.tk_theme import UI_FONT, configure_ui_fonts, resolve_ui_font, ui_font_name


_RUNTIME_INSPECTOR = r"""
import importlib, json, os, sys, time, tkinter as tk
from tkinter import font as tkfont, ttk
from pathlib import Path

repo = Path(sys.argv[1])
target = sys.argv[2]
sys.path.insert(0, str(repo))
from holodori.modules import BY_ID
from holodori.windows import enable_dpi_awareness
enable_dpi_awareness()


def inspect_font(root, spec):
    spec = spec or 'TkDefaultFont'
    f = (tkfont.nametofont(spec, root=root)
         if isinstance(spec, str) and spec in tkfont.names(root)
         else tkfont.Font(root=root, font=spec))
    act = f.actual()
    return {
        'declared': str(spec),
        'family': act['family'],
        'size': act['size'],
        'weight': act['weight'],
        'underline': act['underline'],
        'linespace': f.metrics('linespace'),
    }


def widget_spec(widget, style):
    if isinstance(widget, (tk.Label, tk.Button, tk.Entry, tk.Text, tk.Listbox, tk.Checkbutton, tk.Radiobutton)):
        return widget.cget('font')
    if isinstance(widget, ttk.Widget):
        try:
            direct = widget.cget('font')
            if direct:
                return direct
        except tk.TclError:
            pass
        st = str(widget.cget('style') or '') or widget.winfo_class()
        return style.lookup(st, 'font') or style.lookup('.', 'font') or 'TkDefaultFont'
    return None


def walk_fonts(root, container, style, path=''):
    items = []
    for child in container.winfo_children():
        cls = child.winfo_class()
        label = f'{path}/{cls}'
        spec = widget_spec(child, style)
        if spec is not None:
            info = inspect_font(root, spec)
            info['widget'] = label
            info['class'] = cls
            items.append(info)
        if isinstance(child, tk.Canvas):
            for cid in child.find_all():
                if child.type(cid) == 'text':
                    info = inspect_font(root, child.itemcget(cid, 'font'))
                    info['widget'] = f'{label}#canvas_text'
                    info['class'] = 'CanvasText'
                    items.append(info)
        if isinstance(child, ttk.Combobox):
            pop = child.tk.call('ttk::combobox::PopdownWindow', str(child))
            lb_font = child.tk.call(f'{pop}.f.l', 'cget', '-font')
            info = inspect_font(root, lb_font)
            info['widget'] = f'{label}#popdown'
            info['class'] = 'ComboboxPopdownListbox'
            items.append(info)
        items.extend(walk_fonts(root, child, style, label))
    return items


if target == 'host':
    from holodori.app import HolodoriApp
    root = tk.Tk()
    app = HolodoriApp(root, initial='high_low', smoke=True)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        root.update()
        if app.ready:
            break
        time.sleep(0.02)
    root.update_idletasks()
    body_ls = tkfont.nametofont('TkDefaultFont', root=root).metrics('linespace')
    named = {n: inspect_font(root, n) for n in ('TkDefaultFont', 'TkTextFont', 'TkFixedFont', 'TkMenuFont', 'TkHeadingFont')}
    items = walk_fonts(root, root, app.theme.style, 'host')
    result = {'target': 'host', 'dpi': round(app.scale * 96), 'body_linespace': body_ls, 'named': named, 'items': items}
    app.close()
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        try:
            root.update()
        except tk.TclError:
            break
        if app.process is None and app.job is None:
            break
        time.sleep(0.02)
    if app.job is not None:
        try: app.job.Close()
        except Exception: pass
    app._close_stream()
    try: root.destroy()
    except tk.TclError: pass
    print(json.dumps(result, ensure_ascii=False))
else:
    spec = BY_ID[target]
    os.chdir(spec.path)
    sys.path.insert(0, str(spec.path))
    upstream = importlib.import_module(spec.entry)
    class NoHotkey:
        def __init__(self, *a, **k): pass
        def start(self): pass
        def configure(self, *a, **k): pass
        def close(self): pass
    upstream.GlobalHotkey = NoHotkey
    if target == 'high_low':
        orig = upstream.HololiveBotUI.__init__
        upstream.HololiveBotUI.__init__ = lambda self, r: orig(self, r, hotkey_factory=NoHotkey)
        upstream.prepare_user_data(upstream.auto_bot.APP_DIR)
    root = tk.Tk()
    if target == 'fishing':
        app = getattr(upstream, spec.app_class)(root, shortcuts=dict(start_key='PageUp', stop_key='PageDown'), persist_shortcuts=False)
    elif target == 'puka_puka':
        app = getattr(upstream, spec.app_class)(root, smoke=True)
    else:
        app = getattr(upstream, spec.app_class)(root)
    root.update()
    app.open_help()
    root.update()
    body_ls = tkfont.nametofont('TkDefaultFont', root=root).metrics('linespace')
    named = {n: inspect_font(root, n) for n in ('TkDefaultFont', 'TkTextFont', 'TkFixedFont', 'TkMenuFont', 'TkHeadingFont')}
    log_font = inspect_font(root, app.log.cget('font'))
    log_spacing = {
        'padx': int(app.log.cget('padx')),
        'pady': int(app.log.cget('pady')),
        'spacing3': int(app.log.cget('spacing3')),
    }
    items = walk_fonts(root, root, app.theme.style, target)
    dpi_check = None
    if target == 'fishing':
        from unittest.mock import patch
        from types import SimpleNamespace
        for child in list(root.winfo_children()):
            if isinstance(child, tk.Toplevel):
                child.destroy()
        with patch.object(upstream, 'window_work_area', return_value=(3840, 2160)):
            with patch.object(upstream, 'window_dpi', return_value=96):
                app._dpi_changed(SimpleNamespace(widget=root))
                root.update_idletasks()
                ls96_body = tkfont.nametofont('TkDefaultFont', root=root).metrics('linespace')
                ls96_log = inspect_font(root, app.log.cget('font'))['linespace']
                ls96_title = tkfont.nametofont(app.theme.font('title'), root=root).metrics('linespace')
            with patch.object(upstream, 'window_dpi', return_value=144):
                app._dpi_changed(SimpleNamespace(widget=root))
                root.update_idletasks()
                ls144_body = tkfont.nametofont('TkDefaultFont', root=root).metrics('linespace')
                ls144_log = inspect_font(root, app.log.cget('font'))['linespace']
                ls144_title = tkfont.nametofont(app.theme.font('title'), root=root).metrics('linespace')
                log_pad_144 = [int(app.log.cget('padx')), int(app.log.cget('pady')), int(app.log.cget('spacing3'))]
            with patch.object(upstream, 'window_dpi', return_value=96):
                app._dpi_changed(SimpleNamespace(widget=root))
                root.update_idletasks()
                ls_back_body = tkfont.nametofont('TkDefaultFont', root=root).metrics('linespace')
                ls_back_log = inspect_font(root, app.log.cget('font'))['linespace']
        dpi_check = {
            '96': [ls96_body, ls96_log, ls96_title],
            '144': [ls144_body, ls144_log, ls144_title],
            'back_96': [ls_back_body, ls_back_log],
            'log_pad_144': log_pad_144,
        }
    for child in list(root.winfo_children()):
        if isinstance(child, tk.Toplevel):
            child.destroy()
    dpi_val = getattr(app, 'dpi', round(app.scale * 96))
    root.destroy()
    print(json.dumps({
        'target': target,
        'dpi': dpi_val,
        'body_linespace': body_ls,
        'named': named,
        'log_font': log_font,
        'log_spacing': log_spacing,
        'items': items,
        'dpi_check': dpi_check,
    }, ensure_ascii=False))
"""


class FontUnificationTests(unittest.TestCase):
    def test_static_font_single_source_and_cleanliness(self):
        tk_theme_path = (ROOT / 'holodori' / 'tk_theme.py').resolve()
        python_files = [
            path.resolve()
            for folder in (ROOT / 'holodori', ROOT / 'components')
            for path in folder.rglob('*.py')
        ]
        self.assertGreater(len(python_files), 20)
        for path in python_files:
            content = path.read_text(encoding='utf-8', errors='replace')
            rel = path.relative_to(ROOT)
            self.assertNotRegex(content, r'\b(Consolas|Courier(?:\s+New)?)\b', f'Forbidden fixed font literal in {rel}')
            self.assertNotRegex(content, r'[A-Za-z]:[/\\]Windows[/\\]Fonts', f'Hardcoded Windows Fonts path in {rel}')
            self.assertNotRegex(content, r'-round\([^)]*dpi\s*/\s*72\)', f'Manual negative-pixel DPI formula in {rel}')
            if path != tk_theme_path:
                self.assertNotIn('Segoe UI', content, f'Scattered Segoe UI literal outside tk_theme.py in {rel}')

    def test_resolve_ui_font_falls_back_gracefully_when_segoe_missing(self):
        root = tk.Tk()
        root.withdraw()
        try:
            with patch('holodori.tk_theme.tkfont.families', return_value=('Arial', 'Times New Roman')):
                self.assertEqual(resolve_ui_font(root), 'Arial')
            del root._holodori_ui_font
            with patch('holodori.tk_theme.tkfont.families', return_value=(UI_FONT, 'Arial')):
                self.assertEqual(resolve_ui_font(root), UI_FONT)
        finally:
            root.destroy()

    def test_configure_ui_fonts_scales_consistently_across_dpis(self):
        root = tk.Tk()
        root.withdraw()
        try:
            metrics = {}
            for dpi in (96, 120, 144, 96):
                configure_ui_fonts(root, dpi=dpi)
                root.update_idletasks()
                body_ls = tkfont.nametofont(ui_font_name('body'), root=root).metrics('linespace')
                log_ls = tkfont.nametofont(ui_font_name('log'), root=root).metrics('linespace')
                fixed_ls = tkfont.nametofont('TkFixedFont', root=root).metrics('linespace')
                count_ls = tkfont.nametofont(ui_font_name('count'), root=root).metrics('linespace')
                self.assertEqual(body_ls, log_ls)
                self.assertEqual(body_ls, fixed_ls)
                metrics.setdefault(dpi, []).append((body_ls, count_ls))
            self.assertLess(metrics[96][0][0], metrics[120][0][0])
            self.assertLess(metrics[120][0][0], metrics[144][0][0])
            self.assertLess(metrics[96][0][1], metrics[120][0][1])
            self.assertLess(metrics[120][0][1], metrics[144][0][1])
            self.assertEqual(metrics[96][0], metrics[96][1])
        finally:
            root.destroy()

    def test_runtime_font_invariants_across_host_and_all_five_modes(self):
        reports = {}
        for target in ('host', *[module.id for module in MODULES]):
            with tempfile.TemporaryDirectory(prefix=f'font-test-{target}-', ignore_cleanup_errors=True) as tmp:
                env = {**os.environ, 'LOCALAPPDATA': str(Path(tmp) / 'data'), 'PYTHONUTF8': '1'}
                completed = subprocess.run(
                    [sys.executable, '-c', _RUNTIME_INSPECTOR, str(ROOT), target],
                    capture_output=True, text=True, env=env, timeout=30,
                )
                self.assertEqual(completed.returncode, 0, f'{target} failed:\n{completed.stderr}')
                reports[target] = json.loads(completed.stdout.strip().splitlines()[-1])

        host_ls = reports['host']['body_linespace']
        log_spacings = {}

        for target, data in reports.items():
            with self.subTest(target=target):
                # All 5 Tk standard named fonts unified to Segoe UI with zero linespace drift
                for name, info in data['named'].items():
                    self.assertEqual(info['family'], UI_FONT, f'{target}.{name}: {info}')
                    self.assertEqual(info['linespace'], host_ls, f'{target}.{name} linespace mismatch')

                # Every widget, Combobox popdown, dialog label/link, and Canvas text uses Segoe UI
                self.assertGreater(len(data['items']), 10)
                for item in data['items']:
                    self.assertEqual(item['family'], UI_FONT, f'{target} non-Segoe widget: {item}')

                if target == 'host':
                    popdowns = [item for item in data['items'] if item['class'] == 'ComboboxPopdownListbox']
                    self.assertEqual(len(popdowns), 1)
                    self.assertEqual(popdowns[0]['linespace'], host_ls)
                else:
                    # All 5 logs match body linespace with 0 px delta and identical padx/pady/spacing3
                    self.assertEqual(data['log_font']['family'], UI_FONT)
                    self.assertEqual(data['log_font']['linespace'], host_ls)
                    spacing = data['log_spacing']
                    self.assertEqual(spacing['padx'], spacing['pady'])
                    self.assertEqual(spacing['padx'], spacing['spacing3'])
                    self.assertGreater(spacing['padx'], 0)
                    log_spacings[target] = spacing

                if target == 'jump_rope':
                    canvas_items = [item for item in data['items'] if item['class'] == 'CanvasText']
                    self.assertEqual(len(canvas_items), 5)

                if target == 'fishing':
                    dc = data['dpi_check']
                    self.assertEqual(dc['96'][0], dc['96'][1])
                    self.assertEqual(dc['144'][0], dc['144'][1])
                    self.assertGreater(dc['144'][0], dc['96'][0])
                    self.assertGreater(dc['144'][2], dc['96'][2])
                    self.assertEqual(dc['back_96'], dc['96'][:2])
                    self.assertEqual(len(set(dc['log_pad_144'])), 1)

        # All 5 modes share identical log box spacing at the same DPI
        self.assertEqual(len({tuple(v.items()) for v in log_spacings.values()}), 1, log_spacings)


if __name__ == '__main__':
    unittest.main()
