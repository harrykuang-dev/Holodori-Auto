import argparse
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser
from PIL import Image, ImageTk

from holodori.diagnostic_io import STAGING_PREFIX, cleanup_staging_dir, diagnostics_dir, prune_old_archives
from holodori.settings import localize_capture_error, log_language
from holodori.storage import write_json
from holodori.tk_theme import CARD_GAP, CARD_PADDING, PAGE_MARGIN, build_developer_help_dialog
from holodori.windows import default_window_geometry, enable_dpi_awareness, window_dpi
from fluent_theme import BG, FluentTheme, SURFACE, TEXT as UI_TEXT

VERSION = '1.1.2'
ROOT = Path(__file__).resolve().parent
BOT = ROOT / 'outputs' / 'kitchen-bot'
sys.path.insert(0, str(BOT))
from app_settings import canonical_hotkey, captured_hotkey, hotkeys_conflict
from game_window import request_game_foreground
from global_hotkey import GlobalHotkey
from model_selection import DEFAULT_MODEL, point_model
from ui_text import UI

DATA = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'CollectCookingAuto'
TEXT = UI
PROJECT_URL = 'https://github.com/harrykuang-dev/Hololive-Dreams-Collect-Cooking-Auto'


def parse_games(value):
    if not value.isascii() or not value.isdecimal() or len(value) > 9 or int(value) < 1:
        raise ValueError('Enter a positive whole number (up to 9 digits).')
    return int(value)


def window_scale(root):
    return window_dpi(root) / 96


class CookingApp:
    def __init__(self, root):
        self.root = root
        self.child = None
        self.stream = None
        self.closing = False
        self.start_requested = False
        self.run_state = 'idle'
        self.state_revision = None
        self.help_dialog = None
        self.completed = 0
        self.log_position = 0
        self.messages = queue.Queue()
        self.capturing = None
        self.capture_entry = None
        self.session = None
        self.session_archive = None
        DATA.mkdir(parents=True, exist_ok=True)
        settings = {}
        try:
            settings = json.loads((DATA / 'settings.json').read_text(encoding='utf8'))
        except (OSError, ValueError):
            pass
        self.language = tk.StringVar(value=settings.get('language', '繁體中文'))
        if self.language.get() not in TEXT:
            self.language.set('繁體中文')
        self.games = tk.StringVar(value=str(settings.get('games', 5)))
        self.developer_mode = tk.BooleanVar(value=bool(settings.get('developer_mode', False)))
        self.burst_after_dish = tk.BooleanVar(value=settings.get('burst_after_dish', False) is True)
        self.start_key = tk.StringVar(value=settings.get('start_key', 'F8'))
        self.stop_key = tk.StringVar(value=settings.get('stop_key', 'Esc'))
        try:
            self.start_key.set(canonical_hotkey(self.start_key.get()))
            self.stop_key.set(canonical_hotkey(self.stop_key.get()))
            if hotkeys_conflict(self.start_key.get(), self.stop_key.get()):
                raise ValueError('Conflicting shortcuts')
        except ValueError:
            self.start_key.set('F8')
            self.stop_key.set('Esc')
        self.start_display = tk.StringVar(value=self.start_key.get())
        self.stop_display = tk.StringVar(value=self.stop_key.get())
        root.title('Hololive Dreams — ' + UI[self.language.get()]['title'])
        self.scale = window_scale(root)
        self.px = lambda n: max(1, round(n * self.scale))
        root.tk.call('tk', 'scaling', self.scale * 96 / 72)
        root.configure(bg=BG)
        (width, height), (min_w, min_h), _ = default_window_geometry(root, round(self.scale * 96))
        root.geometry(f'{width}x{height}')
        root.minsize(min_w, min_h)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.theme = FluentTheme(root, self.scale)
        self._app_icons = []
        icon = ROOT / 'assets/cooking-icon.png'
        if icon.exists():
            with Image.open(icon) as image:
                self._app_icons = [
                    ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS), master=root)
                    for size in (256, 48, 32, 16)
                ]
            root.iconphoto(True, *self._app_icons)
        shell = ttk.Frame(root)
        shell.pack(fill='both', expand=True)
        self.viewport = tk.Canvas(shell, bg=BG, highlightthickness=0, borderwidth=0)
        self.page_scrollbar = ttk.Scrollbar(shell, orient='vertical', command=self.viewport.yview)
        self.viewport.configure(yscrollcommand=self.page_scrollbar.set)
        self.viewport.pack(side='left', fill='both', expand=True)
        main = ttk.Frame(self.viewport, padding=self.px(PAGE_MARGIN))
        self.main = main
        self.page_window = self.viewport.create_window((0, 0), window=main, anchor='nw')
        main.columnconfigure(0, weight=1)
        main.rowconfigure(8, weight=1)
        heading = ttk.Frame(main)
        heading.grid(row=0, column=0, sticky='ew')
        heading.columnconfigure(1, weight=1)
        with Image.open(ROOT / 'assets/cooking-title.png') as image:
            logo = image.convert('RGBA')
            logo.thumbnail((self.px(84), self.px(50)), Image.Resampling.LANCZOS)
            self._game_logo = ImageTk.PhotoImage(logo, master=root)
        ttk.Label(heading, image=self._game_logo, style='Intro.TLabel').grid(row=0, column=0, padx=(0, self.px(12)))
        self.title = ttk.Label(heading, style='Title.TLabel', wraplength=self.px(280))
        self.title.grid(row=0, column=1, sticky='ew')
        self.instructions = ttk.Label(main, style='Intro.TLabel', wraplength=self.px(402))
        card_pad = (self.px(CARD_PADDING[0]), self.px(CARD_PADDING[1]))
        summary = ttk.Frame(main, style='Card.TFrame', padding=card_pad)
        summary.grid(row=3, column=0, sticky='ew', pady=(0, self.px(CARD_GAP)))
        summary.columnconfigure(0, weight=1)
        self.status = ttk.Label(summary, style='CardStatus.TLabel', foreground='#F15B60', justify='left')
        self.status.grid(row=0, column=0, sticky='ew', pady=(0, self.px(4)))
        self.count = ttk.Label(summary, style='Count.TLabel', justify='left')
        self.count.grid(row=1, column=0, sticky='ew')

        def _wrap_summary(event):
            wrap = max(self.px(160), event.width - self.px(CARD_PADDING[0] * 2))
            self.status.configure(wraplength=wrap)
            self.count.configure(wraplength=wrap)

        summary.bind('<Configure>', _wrap_summary)
        form = ttk.Frame(main, style='Card.TFrame', padding=card_pad)
        form.grid(row=4, column=0, sticky='ew', pady=(0, self.px(CARD_GAP)))
        form.columnconfigure(1, weight=1)
        self.language_label = ttk.Label(form)
        self.language_label.grid(row=0, column=0, sticky='w', padx=(0, self.px(16)), pady=self.px(6))
        self.language_choice = ttk.Combobox(form, textvariable=self.language, values=tuple(TEXT), state='readonly', width=12)
        self.language_choice.grid(row=0, column=1, sticky='ew', pady=self.px(6))
        self.language_choice.bind('<<ComboboxSelected>>', lambda e: self.translate())
        self.games_label = ttk.Label(form)
        self.games_label.grid(row=1, column=0, sticky='w', padx=(0, self.px(16)), pady=self.px(6))
        self.games_entry = ttk.Entry(form, textvariable=self.games, width=12)
        self.games_entry.grid(row=1, column=1, sticky='ew', pady=self.px(6))
        self.start_key_label = ttk.Label(form)
        self.start_key_label.grid(row=3, column=0, sticky='w', padx=(0, self.px(16)), pady=self.px(6))
        self.stop_key_label = ttk.Label(form)
        self.stop_key_label.grid(row=4, column=0, sticky='w', padx=(0, self.px(16)), pady=self.px(6))
        self.shortcut_entries = []
        for row, variable, display in ((3, self.start_key, self.start_display), (4, self.stop_key, self.stop_display)):
            entry = ttk.Entry(form, textvariable=display, state='readonly', width=12)
            entry.grid(row=row, column=1, sticky='ew', pady=self.px(6))
            entry.bind('<Button-1>', lambda event, v=variable: self.begin_capture(event, v))
            entry.bind('<KeyPress>', self.capture_key)
            entry.bind('<FocusOut>', self.end_capture)
            self.shortcut_entries.append(entry)
        root.bind('<Button-1>', self.cancel_capture, add='+')
        self.burst_option = ttk.Checkbutton(
            form, variable=self.burst_after_dish, style='Card.TCheckbutton', command=self.save_settings,
        )
        self.burst_option.grid(row=5, column=0, columnspan=2, sticky='w', pady=(self.px(8), 0))
        controls = ttk.Frame(main)
        controls.grid(row=5, column=0, sticky='ew', pady=(0, self.px(CARD_GAP)))
        controls.columnconfigure((0, 1), weight=1, uniform='buttons')
        self.start_button = ttk.Button(
            controls, command=self.start, style='Primary.TButton',
            image=(self.theme.operation_icons['play'], 'disabled', self.theme.disabled_play_icon), compound='left',
        )
        self.start_button.grid(row=0, column=0, sticky='ew', padx=(0, self.px(6)))
        self.stop_button = ttk.Button(
            controls, command=self.stop, style='Secondary.TButton', state='disabled',
            image=(self.theme.stop_icon, 'disabled', self.theme.disabled_stop_icon), compound='left',
        )
        self.stop_button.grid(row=0, column=1, sticky='ew', padx=(self.px(6), 0))
        options = ttk.Frame(main)
        options.grid(row=7, column=0, sticky='ew', pady=(0, self.px(CARD_GAP)))
        options.columnconfigure(0, weight=1)
        developer_row = ttk.Frame(options)
        developer_row.grid(row=0, column=0, sticky='w')
        self.record = ttk.Checkbutton(
            developer_row, variable=self.developer_mode, style='Page.TCheckbutton', command=self.save_settings,
        )
        self.record.pack(side='left')
        self.developer_help = ttk.Button(
            developer_row, image=self.theme.help_icon, style='PageInfo.TButton',
            command=self.show_developer_help, takefocus=True,
        )
        self.developer_help.pack(side='left', padx=(self.px(1), 0))
        log_card = ttk.Frame(main, style='Card.TFrame', padding=self.px(12))
        log_card.grid(row=8, column=0, sticky='nsew')
        self.log = tk.Text(
            log_card, height=1, width=1, wrap='word', bg=SURFACE, fg=UI_TEXT,
            relief='flat', borderwidth=0, highlightthickness=0, state='disabled', **self.theme.log_options(),
        )
        scrollbar = ttk.Scrollbar(log_card, command=self.log.yview)
        self.log.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y', padx=(self.px(8), 0))
        self.log.pack(fill='both', expand=True)
        footer = ttk.Frame(main)
        footer.grid(row=9, column=0, sticky='ew', pady=(self.px(8), 0))
        footer.columnconfigure(0, weight=1)
        self.version_label = ttk.Label(
            footer, text='v' + VERSION.split('-')[0], style='Intro.TLabel', cursor='hand2', takefocus=True,
        )
        self.version_label.grid(row=0, column=0, sticky='w')
        for event in ('<Button-1>', '<Return>', '<space>'):
            self.version_label.bind(event, lambda e: webbrowser.open(PROJECT_URL))

        def fit_page(event=None):
            width = self.viewport.winfo_width()
            height = self.viewport.winfo_height()
            requested = main.winfo_reqheight()
            self.viewport.itemconfigure(self.page_window, width=width, height=max(height, requested))
            self.viewport.configure(scrollregion=(0, 0, width, max(height, requested)))
            if requested > height + 2 and not self.page_scrollbar.winfo_manager():
                self.page_scrollbar.pack(side='right', fill='y')
            elif requested <= height + 2 and self.page_scrollbar.winfo_manager():
                self.page_scrollbar.pack_forget()
                self.viewport.yview_moveto(0)

        self.viewport.bind('<Configure>', fit_page)
        main.bind('<Configure>', fit_page)
        root.after(150, fit_page)

        def page_wheel(event):
            if event.widget is not self.log and main.winfo_reqheight() > self.viewport.winfo_height():
                self.viewport.yview_scroll(-int(event.delta / 120), 'units')
                return 'break'

        root.bind('<MouseWheel>', page_wheel, add='+')
        self.start_listener = GlobalHotkey(lambda: self.messages.put(('start', None)), self.report_hotkey)
        self.stop_listener = GlobalHotkey(lambda: self.messages.put(('stop', None)), self.report_hotkey)
        self.start_listener.configure(value=self.start_key.get(), enabled=False)
        self.stop_listener.configure(value=self.stop_key.get(), enabled=False)
        self.translate()
        self.set_controls()
        self.start_listener.start()
        self.stop_listener.start()
        root.after(100, self.poll)

    def report_hotkey(self, key, registered, error):
        if not registered:
            self.messages.put(('hotkey_error', (key, error)))

    def configure_hotkeys(self):
        available = not self.capturing and not self.closing and self.help_dialog is None
        self.start_listener.configure(
            value=self.start_key.get(),
            enabled=available and (
                (not self.child and self.run_state in ('idle', 'finished', 'error'))
                or (bool(self.child) and self.run_state in ('ready', 'running', 'paused'))
            ),
        )
        self.stop_listener.configure(value=self.stop_key.get(), enabled=available and bool(self.child))

    def begin_capture(self, event, variable):
        if self.child or self.closing or self.help_dialog is not None:
            return 'break'
        self.start_display.set(self.start_key.get())
        self.stop_display.set(self.stop_key.get())
        self.capturing = variable
        self.capture_entry = event.widget
        self.configure_hotkeys()
        event.widget.focus_set()
        display = self.start_display if variable is self.start_key else self.stop_display
        display.set(self.tr('capture'))
        return 'break'

    def end_capture(self, event=None):
        if event is not None and event.widget is not self.capture_entry:
            return
        self.capturing = None
        self.capture_entry = None
        self.start_display.set(self.start_key.get())
        self.stop_display.set(self.stop_key.get())
        self.configure_hotkeys()

    def cancel_capture(self, event):
        if self.capturing is not None and event.widget is not self.capture_entry:
            self.end_capture()

    def capture_key(self, event):
        if self.capturing is None:
            return 'break'
        value = captured_hotkey(event.keysym, event.state, event.keycode)
        if value:
            other = self.stop_key if self.capturing is self.start_key else self.start_key
            if hotkeys_conflict(value, other.get()):
                messagebox.showerror(self.tr('title'), self.tr('conflict'), parent=self.root)
            else:
                self.capturing.set(value)
                self.save_settings()
                self.translate()
            self.end_capture()
        return 'break'

    def save_settings(self):
        settings = {
            'language': self.language.get(),
            'games': self.games.get().strip(),
            'developer_mode': self.developer_mode.get(),
            'burst_after_dish': self.burst_after_dish.get(),
            'start_key': self.start_key.get(),
            'stop_key': self.stop_key.get(),
        }
        write_json(DATA / 'settings.json', settings)

    def with_keys(self, text):
        return (
            text.replace('F8', '{start-key}')
            .replace('Esc', '{stop-key}')
            .replace('{start-key}', self.start_key.get())
            .replace('{stop-key}', self.stop_key.get())
        )

    def translate(self):
        self.end_capture()
        self.root.title('Hololive Dreams — ' + self.tr('title'))
        for widget, key in (
            (self.title, 'title'),
            (self.instructions, 'instructions'),
            (self.language_label, 'language'),
            (self.games_label, 'games'),
            (self.record, 'developer'),
            (self.burst_option, 'burst_tray'),
            (self.start_button, 'start'),
            (self.stop_button, 'stop'),
            (self.start_key_label, 'start_key'),
            (self.stop_key_label, 'stop_key'),
        ):
            widget.configure(text=self.tr(key))
        self.render_status()
        self.count.configure(text=self.completion_text(self.completed))
        self.close_help()
        self.save_settings()

    def tr(self, key):
        return self.with_keys(UI[self.language.get()][key])

    def render_status(self):
        color = '#B42318' if self.run_state == 'error' else '#F15B60'
        self.status.configure(text=self.tr(self.run_state), foreground=color)

    def set_controls(self):
        available = not self.closing and self.help_dialog is None
        unlocked = not self.child and available
        can_start = (
            (unlocked and self.run_state in ('idle', 'finished', 'error'))
            or (available and bool(self.child) and self.run_state == 'ready')
        )
        self.start_button.configure(state='normal' if can_start else 'disabled')
        self.stop_button.configure(state='normal' if available and self.child and self.run_state != 'stopping' else 'disabled')
        for widget in (self.games_entry, self.record, self.burst_option):
            widget.configure(state='normal' if unlocked else 'disabled')
        self.developer_help.configure(state='normal' if not self.closing else 'disabled')
        self.configure_hotkeys()

    def set_state(self, state):
        if state not in UI[self.language.get()]:
            return
        if state in ('error', 'finished', 'stopping'):
            self.start_requested = False
        self.run_state = state
        self.render_status()
        self.set_controls()

    def close_help(self):
        if self.help_dialog is not None:
            if self.help_dialog.winfo_exists():
                self.help_dialog.destroy()
            self.help_dialog = None
        self.set_controls()

    def diagnostic_base(self):
        folder = diagnostics_dir('cooking')
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def show_developer_help(self):
        if self.closing:
            return
        if self.help_dialog is not None and self.help_dialog.winfo_exists():
            self.help_dialog.lift()
            return self.help_dialog
        self.end_capture()
        folder = self.diagnostic_base()
        self.help_dialog = build_developer_help_dialog(
            self.root,
            self.px,
            self.theme,
            title=self.tr('developer_help'),
            heading=self.tr('developer'),
            body=self.tr('diagnostic_body'),
            folder_intro=self.tr('diagnostic_folder'),
            folder_text=folder,
            on_open_folder=lambda folder=folder: os.startfile(str(folder)),
            detail=self.tr('diagnostic_detail'),
            project_heading=self.tr('project'),
            project_url=PROJECT_URL,
            on_open_project=lambda: webbrowser.open(PROJECT_URL),
            close_text=self.tr('close'),
            on_close=self.close_help,
        )
        self.set_controls()
        return self.help_dialog

    def completion_text(self, completed, target=None):
        target = self.games.get() if target is None else target
        return self.tr('completed').format(completed=completed, target=target)

    def load_models(self):
        if self.child or self.closing or self.help_dialog is not None:
            return
        try:
            games = parse_games(self.games.get().strip())
        except ValueError:
            messagebox.showerror(self.tr('title'), self.tr('invalid_games'), parent=self.root)
            return
        self.save_settings()
        self.session_developer = self.developer_mode.get()
        if self.session_developer:
            stamp = time.strftime('%Y%m%d-%H%M%S') + '-' + str(time.time_ns())[-6:]
            self.session = self.diagnostic_base() / f'{STAGING_PREFIX}{stamp}'
            self.session_archive = self.diagnostic_base() / f'cooking-{stamp}.zip'
            self.session.mkdir(parents=True)
        else:
            self.session = Path(tempfile.mkdtemp(prefix='cooking-run-'))
            self.session_archive = None
        self.log_path = self.session / 'launcher.log'
        self.stop_path = self.session / 'stop'
        self.start_path = self.session / 'start.json'
        self.state_path = self.session / 'state.json'
        self.state_revision = None
        self.completed = 0
        self.toggle_path = self.session / 'toggle'
        self.toggle_count = 0
        self.toggle_path.write_text('0', encoding='ascii')
        self.stream = self.log_path.open('w', encoding='utf8')
        self.log_position = 0
        args = [
            '--worker', '--games', str(games), '--output', str(self.session / 'runs'),
            '--control-file', str(self.stop_path), '--start-key', self.start_key.get(),
            '--stop-key', self.stop_key.get(), '--model', DEFAULT_MODEL,
            '--wait-for-start', '--state-file', str(self.state_path),
        ]
        if self.session_developer:
            args.append('--developer-mode')
        if self.burst_after_dish.get():
            args.append('--burst-after-dish')
        command = [sys.executable] + args if getattr(sys, 'frozen', False) else [sys.executable, str(ROOT / 'gui.py')] + args
        try:
            self.child = subprocess.Popen(
                command, cwd=ROOT, stdout=self.stream, stderr=subprocess.STDOUT,
                env={**os.environ, 'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8'},
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError as e:
            self.stream.close()
            self.stream = None
            self.append(str(e))
            self.set_state('error')
            return
        self.set_state('loading')
        self.count.configure(text=self.completion_text(0, games))
        self.configure_hotkeys()

    def start(self):
        if self.help_dialog is not None or self.closing or self.capturing is not None:
            return
        if not self.child:
            if self.run_state not in ('idle', 'finished', 'error'):
                return
            self.start_requested = True
            self.load_models()
            if not self.child:
                self.start_requested = False
            return
        if self.run_state != 'ready' or self.stop_path.exists() or self.child.poll() is not None:
            return
        self.start_requested = False
        request_game_foreground()
        pending = self.start_path.with_suffix('.pending')
        pending.write_text(json.dumps({'start': True}), encoding='utf8')
        pending.replace(self.start_path)
        self.set_state('starting')

    _WORKER_EXACT_TW = {
        'Canceled before loading.': '載入前已取消。',
        'Canceled during model loading.': '模型載入中已取消。',
        'Canceled after loading.': '載入完成後已取消。',
        'Canceled before starting.': '開始前已取消。',
        'Model ready. Waiting for an explicit start request.': '模型已就緒，等待開始操作。',
        'Canceled without starting the game.': '尚未開始遊戲即已取消。',
        'Continuing the next game automatically.': '自動進入下一局。',
        'Paused': '已暫停',
        'Running': '執行中',
        'Run time limit reached': '已達執行時間上限。',
        'Gameplay ended or unrecognized screen; stopped.': '本局已結束或畫面無法辨識，已停止。',
        'Finished. Review final.jpg and game.mp4. Ten dishes are not assumed from the internal counter.': '本局已完成。',
        'Session start canceled or game was not ready.': '開始已取消或遊戲畫面尚未就緒。',
        'Automatic next-game transition stopped; inspect the game or focus.': '自動續局已停止，請檢查遊戲畫面或視窗焦點。',
    }
    _WORKER_EXACT_EN = {
        'Finished. Review final.jpg and game.mp4. Ten dishes are not assumed from the internal counter.': 'Round finished.',
    }
    _WORKER_PREFIX_TW = (
        ('Loading Collect Cooking models… ', '正在載入料理模型… '),
        ('Diagnostic archive failed: ', '診斷包儲存失敗：'),
        ('Game window not found: ', '找不到遊戲視窗：'),
        ('Game window minimized: ', '遊戲視窗已最小化：'),
    )
    _WORKER_ERROR_TW = (
        ('Use a normal 16:9 game window', '請使用一般 16:9 遊戲視窗'),
        ('Game window resized or closed; restart the program', '遊戲視窗大小已變更或已關閉，請重新開始'),
        ('Click is outside the game', '點擊位置超出遊戲視窗'),
        ('DirectML execution provider unavailable', '無法使用 DirectML 推論後端'),
        ('No hardware DirectX 12 GPU available', '找不到可用的 DirectX 12 硬體顯示卡'),
        ('Requested DirectML GPU unavailable', '無法使用指定的 DirectML 顯示卡'),
        ('Model loading canceled', '模型載入已取消'),
        ('Diagnostic store is closed', '診斷儲存器已關閉'),
        ('JPEG encoder unavailable', 'JPEG 編碼器無法使用'),
        ('Final result screenshot encoding failed', '結算截圖編碼失敗'),
        ('TensorRT could not deserialize the engine', '無法載入 TensorRT 引擎'),
        ('TensorRT execution context unavailable', '無法建立 TensorRT 執行環境'),
        ('TensorRT binding failed', 'TensorRT 緩衝區繫結失敗'),
        ('TensorRT execution failed', 'TensorRT 推論執行失敗'),
        ('Diagnostic archive failed: ', '診斷包儲存失敗：'),
    )
    _BATCH_RE = re.compile(r'^Fixed-version batch (\S+): (\d+) games\. Session: (.+)$')
    _TRT_BUILD_RE = re.compile(r'^Building TensorRT engine: (.+) \(([^)]+)\)$')
    _INFERENCE_USES_RE = re.compile(r'^Inference uses ([^:]+): (.+)$')

    def log_tr(self, key):
        lang_name = '繁體中文' if log_language(self.language.get()) == 'zh-TW' else 'English'
        return UI[lang_name][key]

    def format_worker_log(self, text):
        lang = log_language(self.language.get())
        start_key = self.start_key.get() if hasattr(self, 'start_key') else 'F8'
        stop_key = self.stop_key.get() if hasattr(self, 'stop_key') else 'Esc'
        dev_mode = bool(getattr(self, 'session_developer', False))
        lines = []
        for raw in text.splitlines():
            stripped = raw.strip()
            if stripped.startswith('Recording/log directory: '):
                continue
            matched = self._BATCH_RE.match(stripped)
            if matched:
                count = matched.group(2)
                if lang == 'zh-TW':
                    lines.append(f'開始執行（{count} 局）。')
                    if dev_mode:
                        lines.append(f'診斷目錄：{self.diagnostic_base()}')
                else:
                    lines.append(f'Started ({count} games).')
                    if dev_mode:
                        lines.append(f'Diagnostics folder: {self.diagnostic_base()}')
                continue
            if stripped == 'Ready. Focus the game at its Order screen, then press F8. F8 pauses; Escape exits.':
                lines.append(
                    f'已就緒。請切回遊戲點單畫面後按 {start_key}；執行中按 {start_key} 暫停，按 {stop_key} 結束。'
                    if lang == 'zh-TW' else
                    f'Ready. Focus the Order screen and press {start_key} ({start_key} pauses; {stop_key} stops).'
                )
                continue
            if stripped == 'Ready. Focus the game at its results, kitchen menu, or Order screen, then press F8. Escape exits.':
                lines.append(
                    f'已就緒。請切回遊戲結算頁、廚房選單或點單畫面後按 {start_key}，按 {stop_key} 結束。'
                    if lang == 'zh-TW' else
                    f'Ready. Focus the results, kitchen menu, or Order screen and press {start_key} ({stop_key} stops).'
                )
                continue
            if stripped == 'Focus changed; paused. Return to game and press F8.':
                lines.append(
                    f'遊戲失去焦點，已暫停。請切回遊戲後按 {start_key} 繼續。'
                    if lang == 'zh-TW' else
                    f'Game lost focus; paused. Return to the game and press {start_key}.'
                )
                continue
            if stripped.startswith('{') and stripped.endswith('}'):
                try:
                    payload = json.loads(stripped)
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and 'completed' in payload and 'steps' in payload:
                    if lang == 'zh-TW':
                        lines.append(f"進度：已完成 {payload['completed']} 道，已操作 {payload['steps']} 步")
                    else:
                        lines.append(f"Progress: {payload['completed']} dishes completed, {payload['steps']} steps")
                    continue
            if lang == 'en':
                if stripped in self._WORKER_EXACT_EN:
                    lines.append(self._WORKER_EXACT_EN[stripped])
                else:
                    lines.append(localize_capture_error(raw, 'en'))
                continue
            if stripped in self._WORKER_EXACT_TW:
                lines.append(self._WORKER_EXACT_TW[stripped])
                continue
            trt_match = self._TRT_BUILD_RE.match(stripped)
            if trt_match:
                lines.append(f'正在建立 TensorRT 引擎：{trt_match.group(1)}（{trt_match.group(2)}）')
                continue
            inf_match = self._INFERENCE_USES_RE.match(stripped)
            if inf_match:
                lines.append(f'推論後端：{inf_match.group(1)}（{inf_match.group(2)}）')
                continue
            converted = localize_capture_error(raw, 'zh-TW')
            for prefix, zh_prefix in self._WORKER_PREFIX_TW:
                if stripped.startswith(prefix):
                    converted = zh_prefix + stripped[len(prefix):]
                    break
            for src, dst in self._WORKER_ERROR_TW:
                if src in converted:
                    converted = converted.replace(src, dst)
            lines.append(converted)
        return '\n'.join(lines)

    def append(self, text):
        self.log.configure(state='normal')
        self.log.insert('end', text + '\n')
        if int(self.log.index('end-1c').split('.')[0]) > 500:
            self.log.delete('1.0', '100.0')
        self.log.see('end')
        self.log.configure(state='disabled')

    def stop(self):
        self.start_requested = False
        if self.child:
            self.stop_path.touch()
            self.set_state('stopping')

    def toggle(self):
        if self.child and not self.stop_path.exists():
            self.toggle_count += 1
            pending = self.toggle_path.with_suffix('.pending')
            pending.write_text(str(self.toggle_count), encoding='ascii')
            self.publish_toggle()

    def publish_toggle(self):
        if not self.child or self.stop_path.exists():
            return
        try:
            self.toggle_path.with_suffix('.pending').replace(self.toggle_path)
        except PermissionError:
            self.root.after(10, self.publish_toggle)
        except FileNotFoundError:
            pass

    def poll(self):
        while not self.messages.empty():
            event, value = self.messages.get_nowait()
            if event == 'start' and not self.closing and self.capturing is None and self.help_dialog is None:
                if self.run_state in ('idle', 'finished', 'error', 'ready'):
                    self.start()
                elif self.child and self.run_state in ('running', 'paused'):
                    self.toggle()
            elif event == 'stop':
                self.stop()
            elif event == 'error':
                self.append(localize_capture_error(value, self.language.get()))
            elif event == 'hotkey_error':
                self.append(self.log_tr('hotkey_error').format(key=value[0], error=value[1]))
        if self.child:
            try:
                with self.log_path.open(encoding='utf8', errors='replace') as f:
                    f.seek(self.log_position)
                    text = f.read()
                    self.log_position = f.tell()
                if text:
                    formatted = self.format_worker_log(text.rstrip())
                    if formatted:
                        self.append(formatted)
                if self.state_path.exists() and not self.stop_path.exists():
                    state = json.loads(self.state_path.read_text(encoding='utf8'))
                    if state.get('revision') != self.state_revision:
                        self.state_revision = state.get('revision')
                        self.set_state(state['state'])
                summaries = list((self.session / 'runs').glob('session-*/summary.json'))
                if summaries:
                    data = json.loads(summaries[-1].read_text(encoding='utf8'))
                    self.completed = len(data['games'])
                    self.count.configure(text=self.completion_text(self.completed))
            except (OSError, ValueError, KeyError):
                pass
            code = self.child.poll()
            if code is None and self.start_requested and self.run_state == 'ready':
                self.start()
            if code is not None:
                self.start_requested = False
                self.stream.close()
                self.stream = None
                self.child = None
                if self.session_developer:
                    archive = self.session_archive if self.session_archive and self.session_archive.is_file() else None
                    if archive is None:
                        archives = list(self.session.glob('*.zip')) if self.session.is_dir() else []
                        archive = archives[-1] if archives else None
                    if archive is not None:
                        self.append(self.log_tr('diagnostic_saved').format(path=archive))
                        if self.session.name.startswith(STAGING_PREFIX) and archive.parent != self.session:
                            cleanup_staging_dir(self.session)
                            prune_old_archives(self.diagnostic_base(), mode='cooking')
                elif self.session.parent == Path(tempfile.gettempdir()) and self.session.name.startswith('cooking-run-'):
                    shutil.rmtree(self.session, ignore_errors=True)
                self.set_state('finished' if code == 0 else 'error')
                self.configure_hotkeys()
                if self.closing:
                    self.destroy()
                    return
        self.root.after(100, self.poll)

    def destroy(self):
        if self.help_dialog is not None:
            self.help_dialog.destroy()
            self.help_dialog = None
        for job in self.root.tk.call('after', 'info'):
            self.root.after_cancel(job)
        self.start_listener.close()
        self.stop_listener.close()
        self.root.destroy()

    def close(self):
        if self.child:
            self.closing = True
            self.stop()
        else:
            self.destroy()

    def is_busy(self):
        return self.child is not None and self.run_state not in ('ready', 'idle', 'error', 'completed')

    def can_edit_language(self):
        return not self.language_choice.instate(['disabled'])

    def can_edit_shortcuts(self, *, shared_capture=False):
        if self.is_busy() or self.child is not None or self.closing or self.help_dialog is not None:
            return False
        if not shared_capture and self.capturing is not None:
            return False
        return not any(entry.instate(['disabled']) for entry in self.shortcut_entries)

    def suspend_shortcuts(self, target='start'):
        self.capturing = self.start_key if target == 'start' else self.stop_key
        self.configure_hotkeys()
        self.start_listener.configure(enabled=False)
        self.stop_listener.configure(enabled=False)

    def resume_shortcuts(self):
        self.end_capture()

    def apply_embedded_language(self, language):
        self.language.set(language)
        self.translate()

    def apply_embedded_settings(self, language, start_key, stop_key):
        self.suspend_shortcuts()
        self.start_key.set(start_key)
        self.stop_key.set(stop_key)
        self.start_display.set(start_key)
        self.stop_display.set(stop_key)
        self.apply_embedded_language(language)
        self.save_settings()
        self.configure_hotkeys()
        self.resume_shortcuts()

    def embedded_state(self):
        return {'_completed': self.completed}

    def restore_embedded_state(self, saved):
        self.completed = saved.get('_completed', 0)
        self.translate()
        self.set_controls()

    open_help = show_developer_help


def publish_state(path, state, **details):
    if path is None:
        return
    pending = path.with_suffix('.pending')
    pending.write_text(json.dumps({'state': state, 'revision': time.time_ns(), **details}, ensure_ascii=False), encoding='utf8')
    for attempt in range(20):
        try:
            pending.replace(path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.01)


def wait_for_start(start_file, stop_file):
    while not stop_file.exists():
        try:
            if json.loads(start_file.read_text(encoding='utf8')).get('start') is True:
                return not stop_file.exists()
        except (OSError, ValueError, AttributeError):
            pass
        time.sleep(0.05)
    return False


def worker():
    parser = argparse.ArgumentParser()
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--games', type=int, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--control-file', type=Path, required=True)
    parser.add_argument('--developer-mode', action='store_true')
    parser.add_argument('--burst-after-dish', action='store_true')
    parser.add_argument('--start-key', default='F8')
    parser.add_argument('--stop-key', default='Esc')
    parser.add_argument('--autostart', action='store_true')
    parser.add_argument('--model', choices=(DEFAULT_MODEL,), default=DEFAULT_MODEL)
    parser.add_argument('--wait-for-start', action='store_true')
    parser.add_argument('--state-file', type=Path)
    parser.add_argument('--check-model-only', action='store_true', help='Load and verify the chosen model, then exit without game capture or input.')
    parser.add_argument('--check-result-screen', type=Path, help='Read and archive a saved result image without loading models or sending input.')
    args = parser.parse_args()
    import diagnostic_store as diagnostics

    previous = os.environ.get('COOKING_DIAGNOSTICS')
    store = diagnostics.configure(args.output.parent, args.developer_mode, version=VERSION, model=args.model, requested_games=args.games)
    error = None
    try:
        if args.check_result_screen:
            return check_result_screen(args)
        return run_worker(args, store)
    except BaseException:
        import traceback

        error = traceback.format_exc()
        raise
    finally:
        if store is not None:
            try:
                store.finish(error)
            except Exception as packing_error:
                print('Diagnostic archive failed: ' + str(packing_error), flush=True)
        diagnostics._active = None
        if previous is None:
            os.environ.pop('COOKING_DIAGNOSTICS', None)
        else:
            os.environ['COOKING_DIAGNOSTICS'] = previous


def check_result_screen(args):
    import cv2
    import diagnostic_store as diagnostics
    from image_io import read_image
    from result_reader import ResultReader
    from screen_state import ScreenState

    args.output.parent.mkdir(parents=True, exist_ok=True)
    frame = read_image(str(args.check_result_screen))
    if frame is None:
        raise ValueError('Result image could not be read')
    h, w = frame.shape[:2]
    canonical = cv2.resize(frame[max(0, h - round(w * 9 / 16)):], (1536, 864))
    result = ResultReader().read(canonical, ScreenState().classify(canonical))
    result.update(source='offline_result_check', game_inputs_sent=0, confirmation='offline_still_image')
    directory = args.output / 'standalone-offline-result-check'
    diagnostics.save_frame(directory / 'final.jpg', frame)
    diagnostics.save_round(directory, result)
    (args.output.parent / 'result-check.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')


def run_worker(args, store=None):
    selected_point_model = point_model(ROOT)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None:
        sys.stdout = (args.output.parent / 'launcher.log').open('a', encoding='utf8', buffering=1)
    if sys.stderr is None:
        sys.stderr = sys.stdout
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf8', errors='backslashreplace', line_buffering=True)
    os.environ['COOKING_STOP_FILE'] = str(args.control_file)
    os.environ['COOKING_TOGGLE_FILE'] = str(args.control_file.with_name('toggle'))
    os.environ['COOKING_RECORD_VIDEO'] = '0'
    os.environ['COOKING_START_KEY'] = args.start_key
    os.environ['COOKING_STOP_KEY'] = args.stop_key
    sys.path.insert(0, str(BOT))
    print('Loading Collect Cooking models… ' + args.model, flush=True)
    publish_state(args.state_file, 'loading', model=args.model)
    import standalone

    if args.control_file.exists():
        print('Canceled before loading.', flush=True)
        return
    try:
        checked = standalone.load_models(str(selected_point_model))
    except InterruptedError:
        if args.control_file.exists():
            print('Canceled during model loading.', flush=True)
            return
        raise
    import numpy as np

    checked.point_classifier.classify([np.zeros((64, 64, 3), dtype=np.uint8)])
    checked.classifier.classify([np.zeros((64, 64, 3), dtype=np.uint8)])
    checked.surface(np.zeros((280, 448, 3), dtype=np.uint8))
    checked.supplement.model.surface(np.zeros((280, 448, 3), dtype=np.uint8))
    if checked.device == 'directml':
        for size in (112, 160):
            checked.surface(np.zeros((size, size, 3), dtype=np.uint8))
            checked.supplement.model.surface(np.zeros((size, size, 3), dtype=np.uint8))
    if store is not None:
        store.details.update(device=checked.device, inference=checked.runtime.info)
    if args.control_file.exists():
        print('Canceled after loading.', flush=True)
        return
    if args.check_model_only:
        import hashlib
        from radius_policy import PROFILE

        classifier = checked.point_classifier
        if classifier is None or classifier.architecture != args.model or not checked.human_point_model:
            raise RuntimeError('Selected point classifier did not load correctly')
        report = {
            'passed': True,
            'model': args.model,
            'loaded_architecture': classifier.architecture,
            'parameters': classifier.parameters,
            'labels': classifier.labels,
            'point_model': str(selected_point_model),
            'sha256': hashlib.sha256(selected_point_model.read_bytes()).hexdigest(),
            'capture_implementation': standalone.Recording.__module__,
            'human_point_model': checked.human_point_model,
            'icon_template_count': len(checked.icons.bank),
            'supplement_mode': 'selected_fallback',
            'supplement_shares_classifier': checked.supplement.model.point_classifier is classifier,
            'radius_profile': PROFILE,
            'warmup_completed': True,
            'game_inputs_sent': 0,
            'inference': checked.runtime.info,
            'torch_imported': any(name == 'torch' or name.startswith('torch.') for name in sys.modules),
        }
        (args.output.parent / 'model-check.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return
    if args.control_file.exists():
        print('Canceled before starting.', flush=True)
        return
    if args.wait_for_start:
        publish_state(args.state_file, 'ready', model=args.model)
        print('Model ready. Waiting for an explicit start request.', flush=True)
        if not wait_for_start(args.control_file.with_name('start.json'), args.control_file):
            print('Canceled without starting the game.', flush=True)
            return
    sys.argv = ['standalone.py', '--games', str(args.games), '--output', str(args.output), '--point-model', str(selected_point_model)]
    if args.autostart:
        sys.argv.append('--autostart')
    if args.wait_for_start:
        sys.argv.append('--wait-for-focus')
    if args.burst_after_dish:
        sys.argv.append('--burst-after-dish')
    standalone.main(model=checked, status_callback=lambda state: publish_state(args.state_file, state, model=args.model))


if __name__ == '__main__':
    if '--worker' in sys.argv:
        try:
            worker()
        except Exception:
            import traceback

            traceback.print_exc()
            raise SystemExit(1)
    else:
        enable_dpi_awareness()
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('HololiveDreams.CollectCookingAuto')
        except (AttributeError, OSError):
            pass
        CookingApp(tk.Tk()).root.mainloop()
