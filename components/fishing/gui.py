from __future__ import annotations
import argparse
import ctypes
import os
import queue
import threading
import time
import webbrowser
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk
from PIL import Image, ImageTk
from global_hotkey import GlobalHotkey
from startup_trace import startup_log, remove_legacy_startup_logs
from auto_fishing import enable_dpi_awareness, run
from app_locale import GAME_LANGUAGES, text as tr
from app_settings import (FishingCounter, parse_stop_hotkey, captured_hotkey, hotkeys_conflict,
                          load_shortcuts, save_shortcuts, validated_shortcuts)
from holodori.diagnostic_io import STAGING_PREFIX, diagnostics_dir, staging_archive_path
from holodori.settings import localize_capture_error, log_language
from holodori.tk_theme import CARD_GAP, CARD_PADDING, build_developer_help_dialog, configure_ui_fonts
from holodori.windows import default_window_geometry, window_dpi, window_work_area
from fluent_theme import FluentTheme, BG, TEXT, MUTED, SURFACE

APP_VERSION = '1.1.2'
APP_BUILD = '1.1.2'
PROJECT_URL = 'https://github.com/harrykuang-dev/Hololive-Dreams-Fishing-Auto'


def asset_path(name):
    return Path(__file__).resolve().parent/'assets'/name


class FishingApp:
    BG,TEXT,MUTED = BG,TEXT,MUTED
    CYAN,GREEN,RED = '#1B6798','#187B38','#B42318'

    def __init__(self,root,*,shortcuts=None,persist_shortcuts=True):
        self.root = root
        bindings = load_shortcuts() if shortcuts is None else validated_shortcuts(shortcuts)
        self._persist_shortcuts = persist_shortcuts
        self._saved_shortcuts = bindings.copy()
        root.configure(bg=self.BG)
        root.protocol('WM_DELETE_WINDOW',self.close)
        self.dpi = window_dpi(root)
        self.scale = self.dpi/96
        self.spacing = 1.
        root.tk.call('tk','scaling',self.dpi/72)
        self._configure_fonts()
        (default_w,default_h),(min_w,min_h),_ = default_window_geometry(root,self.dpi)
        self._set_window_size(default_w,default_h,minimum=(min_w,min_h))
        self.messages = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self._closing = self.has_error = False
        self.counter = FishingCounter()
        self.game_language = tk.StringVar(value='繁體中文')
        self.language = self.game_language
        self.target = tk.StringVar(value='0')
        self.target_mode = tk.StringVar(value='unlimited')
        self.target_amount = tk.StringVar(value='1')
        self._target_syncing = False
        self._controls_running = False
        self.start_key = tk.StringVar(value=bindings['start_key'])
        self.start_shortcut_display = tk.StringVar(value=bindings['start_key'])
        self._launch_lock = threading.Lock()
        self._run_id = 0
        self._display_run_id = 0
        self._start_snapshot = None
        self._hotkey_enabled = True
        self._capture_target = 'stop'
        self.stop_key = tk.StringVar(value=bindings['stop_key'])
        self.shortcut_display = tk.StringVar(value=bindings['stop_key'])
        self._shortcut_capturing = False
        self._developer_help_dialog = None
        self.diagnostics = tk.BooleanVar(value=False)
        self.session_args = self.bot_args('zh-TW')
        self._build()
        self._apply_language()
        try: root.iconbitmap(default=str(asset_path('fishing-hook.ico')))
        except tk.TclError: pass
        root.bind('<Configure>',self._dpi_changed,add='+')
        root.bind('<Configure>',self._fit_content,add='+')
        root.bind('<MouseWheel>',self._scroll_window,add='+')
        root.bind('<FocusIn>',self._reveal_focus,add='+')
        root.bind('<Button-1>',self._cancel_shortcut_on_click,add='+')
        self._hotkey = GlobalHotkey(self._hotkey_start, self._hotkey_report)
        self.target.trace_add('write',self._target_value_changed)
        for variable in (self.target_mode,self.target_amount):
            variable.trace_add('write',self._target_controls_changed)
        for variable in (self.game_language,self.target,self.start_key,self.stop_key,self.diagnostics):
            variable.trace_add('write',self._snapshot_settings)
        for variable in (self.start_key,self.stop_key):
            variable.trace_add('write',self._save_shortcut_preferences)
        self._snapshot_settings()
        self._hotkey.start()
        root.bind('<Destroy>',self._destroy_listener,add='+')
        root.after(100,self._poll)

    def px(self,value): return round(value*self.scale)
    def py(self,value): return round(value*self.scale*self.spacing)

    def _set_window_size(self,width,height,*,minimum=None):
        work_width,work_height = window_work_area(self.root)
        available_width = max(1,work_width-self.px(40))
        available_height = max(1,work_height-self.px(40))
        if minimum is None:
            min_w,min_h = min(self.px(320),available_width),min(self.px(580),available_height)
            content_width,content_height = min(width,available_width),min(height,available_height)
        else:
            min_w,min_h = minimum
            content_width,content_height = width,height
        self.root.minsize(min_w,min_h)
        if not hasattr(self,'main_frame'):
            self.spacing = .5 if content_height/self.scale<680 else 1.
        self.root.geometry(f'{content_width}x{content_height}')

    def _configure_fonts(self):
        configure_ui_fonts(self.root, dpi=self.dpi)

    def _dpi_changed(self,event):
        if event.widget is not self.root: return
        dpi = window_dpi(self.root)
        if dpi==self.dpi: return
        old_scale = self.scale
        self.dpi,self.scale = dpi,dpi/96
        self._configure_fonts()
        self._scale_layout(self.scale/old_scale)
        self._activate_theme()
        if self.root.state()!='zoomed':
            self._set_window_size(round(self.root.winfo_width()*self.scale/old_scale),round(self.root.winfo_height()*self.scale/old_scale))
        else:
            work_width,work_height = window_work_area(self.root)
            self.root.minsize(min(self.px(320),work_width),min(self.px(580),work_height))

    def _scale_layout(self,ratio):
        def scaled(value):
            values = self.root.tk.splitlist(value) if isinstance(value,(str,tuple,list)) else (value,)
            result = tuple(round(float(v)*ratio) for v in values)
            return result[0] if len(result)==1 else result
        def visit(widget):
            for key in ('padding','wraplength','padx','pady','spacing3'):
                if key in widget.keys():
                    value = widget.cget(key)
                    if str(value):
                        widget.configure(**{key:scaled(value)})
            manager = widget.winfo_manager()
            if manager in ('grid','pack'):
                info = widget.grid_info() if manager=='grid' else widget.pack_info()
                spacing = {key:scaled(info[key]) for key in ('padx','pady','ipadx','ipady') if key in info}
                if manager=='grid': widget.grid_configure(**spacing)
                else: widget.pack_configure(**spacing)
            for child in widget.winfo_children(): visit(child)
        for child in self.root.winfo_children(): visit(child)

    def _activate_theme(self):
        key = round(self.scale*96)
        if key not in self._themes:
            self._themes[key] = FluentTheme(self.root,self.scale)
        self.theme = self._themes[key]
        self.theme.activate()
        self.style = self.theme.style
        if key not in self._logo_images:
            with Image.open(asset_path('snowsea-angel-thumb.png')) as source:
                artwork=source.convert('RGBA')
                artwork=artwork.crop(artwork.getchannel('A').getbbox())
                artwork.thumbnail((self.px(72),self.px(50)),Image.Resampling.LANCZOS)
                self._logo_images[key]=ImageTk.PhotoImage(artwork,master=self.root)
        self.game_logo.configure(image=self._logo_images[key])
        for button,icons in ((self.start_button,self.theme.play_icons),(self.stop_button,self.theme.stop_icons)):
            button.configure(image=(icons['normal'],'disabled',icons['disabled']),compound='left')
        self.help_button.configure(image=self.theme.help_icon)
        for name in ('Primary','Secondary'):
            self.style.configure(name+'.TButton',padding=(self.px(12),self.py(10)))

    def _build(self):
        self._themes = {self.dpi:FluentTheme(self.root,self.scale)}
        self.theme = self._themes[self.dpi]
        self.style = self.theme.style
        self._logo_images = {}
        self.viewport = tk.Canvas(self.root,bg=self.BG,bd=0,highlightthickness=0)
        self.viewport.pack(side='left',fill='both',expand=True)
        self.window_scroll = ttk.Scrollbar(self.root,orient='vertical',command=self.viewport.yview)
        self.viewport.configure(yscrollcommand=self.window_scroll.set)
        self._layout_callback = None
        main = self.main_frame = ttk.Frame(self.viewport,padding=(self.px(24),self.py(24)))
        self._content_window = self.viewport.create_window(0,0,window=main,anchor='nw')
        main.bind('<Configure>',self._queue_viewport_layout)
        self.viewport.bind('<Configure>',self._queue_viewport_layout)
        self.viewport.bind('<Configure>',self._fit_content,add='+')
        main.columnconfigure(0,weight=1)
        main.rowconfigure(7,weight=1)
        heading=ttk.Frame(main)
        heading.grid(row=0,column=0,sticky='ew')
        heading.columnconfigure(1,weight=1)
        self.game_logo=ttk.Label(heading)
        self.game_logo.grid(row=0,column=0,padx=(0,self.px(12)))
        self.subtitle = ttk.Label(heading,style='Title.TLabel',wraplength=self.px(318),justify='left')
        self.subtitle.grid(row=0,column=1,sticky='ew')
        self.instructions = ttk.Label(main,style='Muted.TLabel',wraplength=self.px(552),justify='left')
        card_pad = (self.px(CARD_PADDING[0]),self.px(CARD_PADDING[1]))
        summary = self.summary_card = ttk.Frame(main,style='Card.TFrame',padding=card_pad)
        summary.grid(row=3,column=0,sticky='ew',pady=(0,self.px(CARD_GAP)))
        summary.columnconfigure(0,weight=1)
        self.status = ttk.Label(summary,style='CardStatus.TLabel',foreground=self.CYAN,wraplength=self.px(520),justify='left')
        self.status.grid(row=0,column=0,sticky='ew',pady=(0,self.px(4)))
        self.count_label = ttk.Label(summary,style='Count.TLabel',wraplength=self.px(520))
        self.count_label.grid(row=1,column=0,sticky='ew')
        form = self.settings_card = ttk.Frame(main,style='Card.TFrame',padding=card_pad)
        form.grid(row=4,column=0,sticky='ew',pady=(0,self.px(CARD_GAP)))
        form.columnconfigure(1,weight=1)
        self.language_label = ttk.Label(form,style='Card.TLabel')
        self.language_label.grid(row=0,column=0,sticky='w',padx=(0,self.px(16)),pady=self.py(6))
        self.language_choice = ttk.Combobox(form,textvariable=self.game_language,state='readonly',values=tuple(GAME_LANGUAGES),width=12)
        self.language_choice.grid(row=0,column=1,sticky='ew',pady=self.py(6))
        self.language_choice.bind('<<ComboboxSelected>>',self._apply_language)
        self.target_label = ttk.Label(form,style='Card.TLabel')
        self.target_label.grid(row=1,column=0,sticky='w',padx=(0,self.px(16)),pady=self.py(6))
        target_options=ttk.Frame(form,style='Surface.TFrame')
        target_options.grid(row=1,column=1,sticky='ew',pady=self.py(6))
        target_options.columnconfigure(2,weight=1)
        self.unlimited_choice=ttk.Radiobutton(target_options,variable=self.target_mode,value='unlimited')
        self.unlimited_choice.grid(row=0,column=0,sticky='w',padx=(0,self.px(10)))
        self.amount_choice=ttk.Radiobutton(target_options,variable=self.target_mode,value='count',text='')
        self.amount_choice.grid(row=0,column=1,sticky='w')
        self.target_entry = ttk.Entry(target_options,textvariable=self.target_amount,width=6,state='disabled')
        self.target_entry.grid(row=0,column=2,sticky='ew')
        self.start_shortcut_label = ttk.Label(form,style='Card.TLabel')
        self.start_shortcut_label.grid(row=2,column=0,sticky='w',padx=(0,self.px(16)),pady=self.py(6))
        self.start_shortcut_entry = ttk.Entry(form,textvariable=self.start_shortcut_display,state='readonly',width=16)
        self.start_shortcut_entry.grid(row=2,column=1,sticky='ew',pady=self.py(6))
        self.start_shortcut_entry.bind('<Button-1>',lambda event:self._begin_shortcut_capture(event,'start'))
        self.start_shortcut_entry.bind('<FocusOut>',self._end_shortcut_capture)
        self.start_shortcut_entry.bind('<KeyPress>',self._capture_shortcut)
        self.shortcut_label = ttk.Label(form,style='Card.TLabel')
        self.shortcut_label.grid(row=3,column=0,sticky='w',padx=(0,self.px(16)),pady=self.py(6))
        self.shortcut_entry = ttk.Entry(form,textvariable=self.shortcut_display,state='readonly',width=16)
        self.shortcut_entry.grid(row=3,column=1,sticky='ew',pady=self.py(6))
        self.shortcut_entry.bind('<Button-1>',self._begin_shortcut_capture)
        self.shortcut_entry.bind('<FocusOut>',self._end_shortcut_capture)
        self.shortcut_entry.bind('<KeyPress>',self._capture_shortcut)
        controls = self.controls = ttk.Frame(main)
        controls.grid(row=5,column=0,sticky='ew',pady=(0,self.px(CARD_GAP)))
        controls.columnconfigure((0,1),weight=1,uniform='actions')
        self.start_button = ttk.Button(controls,command=self.start,style='Primary.TButton')
        self.stop_button = ttk.Button(controls,command=self.stop,style='Secondary.TButton',state='disabled')
        self.start_button.grid(row=0,column=0,sticky='nsew',padx=(0,self.px(6)))
        self.stop_button.grid(row=0,column=1,sticky='nsew',padx=(self.px(6),0))
        developer = self.developer_row = ttk.Frame(main)
        developer.grid(row=6,column=0,sticky='ew',pady=(0,self.px(CARD_GAP)))
        self.diagnostics_check = ttk.Checkbutton(developer,variable=self.diagnostics)
        self.diagnostics_check.pack(side='left')
        self.help_button = ttk.Button(developer,style='Help.TButton',command=self.show_developer_help)
        self.help_button.pack(side='left',padx=(self.px(1),0))
        activity = self.log_card = ttk.Frame(main,style='Card.TFrame',padding=self.px(12))
        activity.grid(row=7,column=0,sticky='nsew')
        activity.columnconfigure(0,weight=1)
        activity.rowconfigure(0,weight=1)
        log_frame = ttk.Frame(activity,style='Surface.TFrame')
        log_frame.grid(row=0,column=0,sticky='nsew')
        self.log = tk.Text(log_frame,wrap='word',state='disabled',height=1,width=1,bg=SURFACE,fg=self.TEXT,
                           relief='flat',bd=0,highlightthickness=0,**self.theme.log_options())
        scroll = ttk.Scrollbar(log_frame,orient='vertical',command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y',padx=(self.px(8),0))
        self.log.pack(fill='both',expand=True)
        self.footer = ttk.Label(main,style='Muted.TLabel',wraplength=self.px(552),cursor='hand2',takefocus=True)
        self.footer.grid(row=8,column=0,sticky='w',pady=(self.py(12),0))
        for sequence in ('<Button-1>','<Return>','<space>'):
            self.footer.bind(sequence,self.open_project)
        self._wrap_width = None
        self._activate_theme()

    def _queue_viewport_layout(self,_event=None):
        if self._layout_callback is None:
            self._layout_callback = self.root.after_idle(self._layout_viewport)

    def _layout_viewport(self):
        self._layout_callback = None
        width,height = self.viewport.winfo_width(),self.viewport.winfo_height()
        if width<2 or height<2: return
        content_height = max(height,self.main_frame.winfo_reqheight())
        current = tuple(float(self.viewport.itemcget(self._content_window,key)) for key in ('width','height'))
        if current != (width,content_height):
            self.viewport.itemconfigure(self._content_window,width=width,height=content_height)
        self.viewport.configure(scrollregion=(0,0,width,content_height))
        if content_height>height:
            if not self.window_scroll.winfo_manager(): self.window_scroll.pack(side='right',fill='y')
        else:
            self.window_scroll.pack_forget()
            self.viewport.yview_moveto(0)

    def _scroll_window(self,event):
        if event.widget is self.log or not self.window_scroll.winfo_manager() or not event.delta:
            return
        self.viewport.yview_scroll(-1 if event.delta>0 else 1,'units')
        return 'break'

    def _reveal_focus(self,event):
        if not self.window_scroll.winfo_manager(): return
        widget = event.widget
        if not str(widget).startswith(str(self.main_frame)+'.'): return
        y = widget.winfo_rooty()-self.viewport.winfo_rooty()
        height = self.viewport.winfo_height()
        bottom = y+widget.winfo_height()
        adjustment = y if y<0 else bottom-height if bottom>height else 0
        if adjustment:
            content_height = float(self.viewport.itemcget(self._content_window,'height'))
            self.viewport.yview_moveto((self.viewport.canvasy(0)+adjustment)/content_height)

    def _fit_content(self,event):
        if event.widget not in (self.root,self.viewport): return
        spacing = .5 if self.root.winfo_height()/self.scale<680 else 1.
        if spacing != self.spacing:
            ratio,self.spacing = spacing/self.spacing,spacing
            def scaled(value):
                values = self.root.tk.splitlist(value) if isinstance(value,(str,tuple,list)) else (value,)
                result = tuple(round(float(v)*ratio) for v in values)
                return result[0] if len(result)==1 else result
            fixed = (self.summary_card,self.settings_card,self.controls,self.developer_row,self.status,self.log)
            def visit(widget):
                if widget not in fixed:
                    if widget.winfo_manager()=='grid':
                        info = widget.grid_info()
                        widget.grid_configure(pady=scaled(info['pady']),ipady=scaled(info['ipady']))
                    if 'pady' in widget.keys():
                        widget.configure(pady=scaled(widget.cget('pady')))
                for child in widget.winfo_children(): visit(child)
            visit(self.main_frame)
            self.main_frame.configure(padding=(self.px(24),self.py(24)))
            for name in ('Primary','Secondary'):
                self.style.configure(name+'.TButton',padding=(self.px(12),self.py(10)))
        width = max(self.px(200),self.viewport.winfo_width()-self.px(48))
        key = (width,self.dpi)
        if key==self._wrap_width: return
        self._wrap_width = key
        for label in (self.instructions,self.footer): label.configure(wraplength=width)
        self.subtitle.configure(wraplength=max(self.px(120),width-self.px(84)))
        for label in (self.status,self.count_label): label.configure(wraplength=max(1,width-self.px(32)))

    def language_code(self): return GAME_LANGUAGES[self.game_language.get()]

    def _update_target_controls(self):
        self.target_entry.configure(state='disabled' if self._controls_running or self.target_mode.get()=='unlimited' else 'normal')
        for widget in (self.unlimited_choice,self.amount_choice):
            widget.configure(state='disabled' if self._controls_running else 'normal')

    def _target_controls_changed(self,*_):
        if self._target_syncing: return
        self._target_syncing=True
        try:
            value='0' if self.target_mode.get()=='unlimited' else self.target_amount.get()
            if self.target_mode.get()=='count':
                try:
                    if int(value)<=0: value='-1'
                except ValueError:
                    pass
            self.target.set(value)
        finally:
            self._target_syncing=False
        self._update_target_controls()
        self._snapshot_settings()

    def _target_value_changed(self,*_):
        if self._target_syncing: return
        self._target_syncing=True
        try:
            self.target_mode.set('unlimited' if self.target.get()=='0' else 'count')
            if self.target.get()!='0': self.target_amount.set(self.target.get())
        finally:
            self._target_syncing=False
        self._update_target_controls()
        self._snapshot_settings()

    def _begin_shortcut_capture(self,_event=None,target='stop'):
        entry = self.start_shortcut_entry if target=='start' else self.shortcut_entry
        if not entry.instate(['disabled']):
            self._end_shortcut_capture()
            self._capture_target = target
            self._shortcut_capturing = True
            self._hotkey.configure(enabled=False)
            entry.focus_set()
            display = self.start_shortcut_display if target=='start' else self.shortcut_display
            display.set(tr(self.language_code(),'capture_shortcut'))
        return 'break'

    def _end_shortcut_capture(self,_event=None):
        self._shortcut_capturing = False
        self.shortcut_display.set(self.stop_key.get())
        self.start_shortcut_display.set(self.start_key.get())

    def _cancel_shortcut_on_click(self,event):
        if event.widget not in (self.shortcut_entry,self.start_shortcut_entry):
            self._end_shortcut_capture()

    def _capture_shortcut(self,event):
        entry = self.start_shortcut_entry if self._capture_target=='start' else self.shortcut_entry
        if not self._shortcut_capturing or entry.instate(['disabled']):
            return
        value = captured_hotkey(event.keysym,event.state,event.keycode)
        if value:
            variable = self.start_key if self._capture_target=='start' else self.stop_key
            other = self.stop_key if self._capture_target=='start' else self.start_key
            self._hotkey.configure(enabled=False)
            self._end_shortcut_capture()
            if hotkeys_conflict(value,other.get()):
                messagebox.showerror(tr(self.language_code(),'error'),tr(self.language_code(),'shortcut_conflict'),parent=self.root)
            else:
                variable.set(value)
                self._end_shortcut_capture()
        return 'break'

    def _snapshot_settings(self,*_):
        self._start_snapshot = (self.language_code(),self.game_language.get(),
                                self.target.get(),self.start_key.get(),self.stop_key.get(),self.diagnostics.get())
        self._hotkey.configure(value=self.start_key.get())

    def _save_shortcut_preferences(self,*_):
        if not self._persist_shortcuts:
            return
        try:
            values = validated_shortcuts(dict(start_key=self.start_key.get(),stop_key=self.stop_key.get()))
        except ValueError:
            return
        if values != self._saved_shortcuts:
            try:
                save_shortcuts(values)
                self._saved_shortcuts = values
            except OSError as error:
                self.messages.put(('settings_error',str(error)))

    def _hotkey_report(self,value,registered,error):
        startup_log(f'{APP_BUILD} hotkey {value} registered={registered} error={error}')
        self.messages.put(('hotkey_status',(value,registered,error)))

    def _poll_start_hotkey(self):
        self._hotkey_enabled = (not self._closing and not self._shortcut_capturing
                                and self.root.grab_current() is None)
        self._hotkey.configure(enabled=self._hotkey_enabled)

    def _hotkey_start(self):
        if self._closing or self._shortcut_capturing or not self._hotkey_enabled:
            return
        startup_log(f'{APP_BUILD} global start received')
        try:
            self._launch(self._start_snapshot,'hotkey')
        except Exception as exc:
            startup_log(f'{APP_BUILD} global launch failed: {exc}')
            self.messages.put(('settings_error',str(exc)))

    def _destroy_listener(self,event):
        if event.widget is self.root:
            self._hotkey.close()

    def _apply_language(self,_event=None):
        lang = self.language_code()
        self.root.title(f'Hololive Dreams — {tr(lang,"subtitle")}')
        for widget,key in ((self.subtitle,'subtitle'),(self.instructions,'instructions'),(self.language_label,'game_language'),
                           (self.target_label,'target_count'),(self.unlimited_choice,'unlimited'),(self.shortcut_label,'stop_shortcut'),(self.start_shortcut_label,'start_shortcut'),
                           (self.start_button,'start'),(self.stop_button,'stop'),(self.diagnostics_check,'developer_mode')):
            widget.configure(text=tr(lang,key))
        self.footer.configure(text=f'v{APP_VERSION}')
        self._refresh_count()
        if not self.worker or not self.worker.is_alive():
            self._set_status(tr(lang,'error' if self.has_error else 'idle'),self.RED if self.has_error else self.CYAN)

    def _refresh_count(self):
        self.count_label.configure(text=tr(self.language_code(),'counter',count=self.counter.total))

    @staticmethod
    def bot_args(language='auto'):
        return argparse.Namespace(window_title='hololive-Dreams',language=language,fps=40.,lead=.20,deadband=.018,
            pulse_hz=7.,once=False,target_streak=0,target_catches=0,stop_hotkey='F9',max_seconds=0.,debug_dir=None,record=False)

    @staticmethod
    def diagnostic_base():
        return diagnostics_dir('fishing')

    def show_developer_help(self):
        if self._developer_help_dialog and self._developer_help_dialog.winfo_exists():
            self._developer_help_dialog.lift()
            return self._developer_help_dialog
        lang = self.language_code()
        marker = '__DIAGNOSTIC_FOLDER__'
        before,_,after = tr(lang,'developer_help',path=marker).partition(marker)
        dialog = self._developer_help_dialog = build_developer_help_dialog(
            self.root, self.px, self.theme,
            title=tr(lang,'developer_help_title'),
            heading=tr(lang,'developer_mode'),
            body=before.rstrip(),
            folder_text=self.diagnostic_base(),
            on_open_folder=self.open_diagnostics,
            detail=after.strip(),
            project_heading=tr(lang,'project_address'),
            project_url=PROJECT_URL,
            on_open_project=self.open_project,
            close_text=tr(lang,'close_help'),
            on_close=self.close_developer_help,
            link_color=self.CYAN,
            icon_path=asset_path('fishing-hook.ico'),
            modal=True,
        )
        return dialog

    def close_developer_help(self):
        if self._developer_help_dialog is not None:
            if self._developer_help_dialog.winfo_exists():
                self._developer_help_dialog.destroy()
            self._developer_help_dialog = None

    @staticmethod
    def open_project(_event=None):
        webbrowser.open_new_tab(PROJECT_URL)
        return 'break'

    def open_diagnostics(self,_event=None):
        try:
            directory = self.diagnostic_base().resolve()
            directory.mkdir(parents=True,exist_ok=True)
            os.startfile(str(directory))
        except OSError as exc:
            parent = self._developer_help_dialog or self.root
            messagebox.showerror(tr(self.language_code(),'error'),str(exc),parent=parent)
        return 'break'

    def _append_log(self,message):
        self.log.configure(state='normal')
        self.log.insert('end',message+'\n')
        if int(self.log.index('end-1c').split('.')[0])>1000: self.log.delete('1.0','101.0')
        self.log.see('end')
        self.log.configure(state='disabled')

    def _set_status(self,text,color=None):
        self.status.configure(text=text,foreground=color or self.CYAN)

    def start(self):
        self._snapshot_settings()
        try:
            info = self._launch(self._start_snapshot,'button')
        except ValueError as exc:
            messagebox.showerror(tr(self.language_code(),'error'),str(exc),parent=self.root)
            return
        if info:
            self._show_start(info)

    def _launch(self,snapshot,source):
        lang,language_name,target_text,start_key,stop_key,diagnostics = snapshot
        try:
            target = int(target_text)
            if target < 0: raise ValueError()
            parse_stop_hotkey(start_key)
            parse_stop_hotkey(stop_key)
        except ValueError:
            raise ValueError(tr(lang,'invalid_settings')) from None
        if hotkeys_conflict(start_key,stop_key):
            raise ValueError(tr(lang,'shortcut_conflict'))
        with self._launch_lock:
            if self._closing or (self.worker and self.worker.is_alive()):
                return None
            self._run_id += 1
            run_id = self._run_id
            args = self.bot_args(lang)
            args.target_catches, args.stop_hotkey = target,stop_key.strip()
            args.start_source = source
            if diagnostics:
                stamp = time.strftime('%Y-%m-%d_%H-%M-%S') + f'-{time.time_ns()%1000000000:09d}'
                args.debug_dir = str(self.diagnostic_base()/f'{STAGING_PREFIX}{stamp}')
            self.session_args = args
            self.stop_event.clear()
            info = (run_id,args,language_name,source)
            self.messages.put((run_id,'starting',info))
            startup_log(f'{APP_BUILD} launch run={run_id} source={source} start={start_key} stop={stop_key}', args.debug_dir)
            self.worker = threading.Thread(target=self._run_bot,args=(args,run_id),name='fishing-bot',daemon=True)
            try:
                self.worker.start()
            except Exception as exc:
                startup_log(f'{APP_BUILD} cannot start worker: {exc}', args.debug_dir)
                self.messages.put((run_id,'error',str(exc)))
                self.messages.put((run_id,'done',None))
            return info

    _LOG_STATE_KEYS = (
        'waiting', 'tap', 'reeling', 'tracking_lost', 'ending',
        'reward', 'reward_continue', 'encyclopedia', 'item_detail', 'action', 'result_continue',
    )
    _FISHING_ERROR_EN = (
        ('找不到視窗：', 'Game window not found: '),
        ('遊戲視窗沒有可擷取的客戶區域', 'Game window has no capturable client area'),
        ('遊戲視窗位置已改變，請重新開始。', 'Game window moved or resized; please restart.'),
        ('操作座標超出遊戲客戶區，已停止。', 'Click point is outside the game client area; stopped.'),
        ('操作位置被其他視窗遮擋，已停止。', 'Click point is covered by another window; stopped.'),
    )
    _FISHING_ERROR_TW = (
        ('Diagnostic ZIP failed CRC validation; originals retained', '診斷包 CRC 驗證失敗，已保留原始檔案'),
        ('Duplicate ZIP entries; originals retained', '診斷包項目重複，已保留原始檔案'),
        ('Unexpected diagnostic path; originals retained', '診斷檔案路徑異常，已保留原始檔案'),
        ('Diagnostic original differs from ZIP; originals retained', '診斷原始檔與壓縮包不一致，已保留原始檔案'),
        ('Diagnostic image must be a local JPEG filename', '診斷圖片必須為本機 JPEG 檔名'),
        ('JPEG encoding failed', 'JPEG 編碼失敗'),
        ('Unsupported game language: ', '不支援的遊戲語言：'),
        ('Catch count moved backwards within a run', '本次執行中釣獲計數異常倒退'),
    )

    @classmethod
    def _localize_log_error(cls, value, lang):
        text = localize_capture_error(value, lang)
        if log_language(lang) == 'zh-TW':
            for src, dst in cls._FISHING_ERROR_TW:
                if src in text:
                    text = text.replace(src, dst)
            return text
        for src, dst in cls._FISHING_ERROR_EN:
            if src in text:
                text = text.replace(src, dst)
        return text

    def _show_start(self,info):
        run_id,args,language_name,source = info
        if self._display_run_id == run_id:
            return
        self._display_run_id = run_id
        self.counter.begin_run()
        self._refresh_count()
        self.has_error = False
        self._set_controls(True)
        self._set_status(tr(args.language,'connecting'),self.CYAN)
        log_lang = log_language(args.language)
        self._append_log(tr(log_lang,'started'))
        self._append_log(tr(log_lang,'start_source',source=tr(log_lang,'source_'+source),build=APP_BUILD))
        if args.debug_dir:
            self._append_log(tr(log_lang,'diagnostic_path',path=self.diagnostic_base()))

    def _set_controls(self,running):
        self._controls_running=running
        self._end_shortcut_capture()
        self.start_button.configure(state='disabled' if running else 'normal')
        self.stop_button.configure(state='normal' if running else 'disabled')
        self.language_choice.configure(state='disabled' if running else 'readonly')
        self.shortcut_entry.configure(state='disabled' if running else 'readonly')
        self.start_shortcut_entry.configure(state='disabled' if running else 'readonly')
        for widget in (self.target_entry,self.diagnostics_check):
            widget.configure(state='disabled' if running else 'normal')
        self._update_target_controls()

    def _run_bot(self,args,run_id):
        try:
            run(args,stop_event=self.stop_event,status_callback=lambda value:self.messages.put((run_id,'log',value)),
                progress_callback=lambda value:self.messages.put((run_id,'progress',value)))
        except Exception as exc:
            startup_log(f'{APP_BUILD} run={run_id} failed: {exc}', args.debug_dir)
            self.messages.put((run_id,'error',str(exc)))
        finally:
            self.messages.put((run_id,'done',None))
            if args.debug_dir:
                folder = Path(args.debug_dir)
                staged_archive = staging_archive_path(folder, 'fishing')
                already_archived = (staged_archive is not None and staged_archive.is_file()) or (folder.is_dir() and any(folder.glob('diagnostics-*.zip')))
                if not already_archived:
                    startup_log(f'{APP_BUILD} run={run_id} finished', args.debug_dir)
                if ((folder/'startup.log').is_file() and not already_archived
                        and not (folder/'trace.csv').exists() and not (folder/'diagnostics.json').exists()):
                    try:
                        from diagnostics import DiagnosticWriter
                        archive = DiagnosticWriter(folder).close()
                        if archive:
                            self.messages.put((run_id,'log',tr(log_language(args.language),'diagnostic_archive',path=archive)))
                    except Exception as exc:
                        self.messages.put((run_id,'log',str(exc)))

    def stop(self):
        if self.worker and self.worker.is_alive():
            self.stop_event.set()
            self.stop_button.configure(state='disabled')
            self._set_status(tr(self.session_args.language,'stopping'),self.CYAN)

    def _handle_message(self,item):
        if len(item)==3:
            run_id,kind,value = item
            if run_id != self._run_id:
                return
        else:
            kind,value = item
        lang = self.session_args.language
        log_lang = log_language(lang)
        if kind=='starting':
            self._show_start(value)
        elif kind=='hotkey_status':
            key,registered,error = value
            if parse_stop_hotkey(key) != parse_stop_hotkey(self.start_key.get()):
                return
            self._append_log(tr(log_language(self.language_code()),'hotkey_ready' if registered else 'hotkey_unavailable',hotkey=key,error=error))
        elif kind=='settings_error':
            messagebox.showerror(tr(lang,'error'),value,parent=self.root)
        elif kind=='progress':
            self.counter.update(value['catches'])
            self._refresh_count()
        elif kind=='log' and value:
            localized = self._localize_log_error(value, log_lang)
            self._append_log(localized)
            prefix = tr(log_lang,'state_prefix')
            if localized.startswith(prefix):
                state_text = localized[len(prefix):]
                state_key = next((key for key in self._LOG_STATE_KEYS if tr(log_lang, key) == state_text), None)
                self._set_status(tr(lang, state_key) if state_key else state_text)
            elif localized in (
                    tr(log_lang,'connected_window',title=self.session_args.window_title),
                    tr(log_lang,'connected_hotkey',title=self.session_args.window_title,hotkey=self.session_args.stop_hotkey)):
                self._set_status(tr(lang,'waiting'))
        elif kind=='error':
            self.has_error = True
            sep = '：' if log_lang == 'zh-TW' else ': '
            self._append_log(f'{tr(log_lang,"error")}{sep}{self._localize_log_error(value, log_lang)}')
            self._set_status(tr(lang,'error'),self.RED)
            if not self._closing: messagebox.showerror(tr(lang,'error_title'),value,parent=self.root)
        elif kind=='done':
            self._set_controls(False)
            if not self.has_error: self._set_status(tr(lang,'stopped'),self.CYAN)

    def _poll(self):
        try:
            self._poll_start_hotkey()
            for _ in range(100):
                item = self.messages.get_nowait()
                try:
                    self._handle_message(item)
                except Exception as exc:
                    startup_log(f'{APP_BUILD} UI message failed: {exc}', self.session_args.debug_dir)
                    self.root.report_callback_exception(type(exc),exc,exc.__traceback__)
        except queue.Empty:
            pass
        finally:
            if not self._closing:
                self.root.after(100,self._poll)

    def close(self):
        self._closing = True
        self._hotkey_enabled = False
        self._hotkey.close()
        self.stop_event.set()
        self.root.after(150,self._finish_close)

    def _finish_close(self):
        if self.worker and self.worker.is_alive(): self.root.after(100,self._finish_close)
        else: self.root.destroy()

    def is_busy(self):
        return bool(self.worker and self.worker.is_alive())

    def can_edit_language(self):
        return not self.language_choice.instate(['disabled'])

    def can_edit_shortcuts(self, *, shared_capture=False):
        if self.is_busy() or self._closing:
            return False
        if self._developer_help_dialog is not None and self._developer_help_dialog.winfo_exists():
            return False
        if not shared_capture and self._shortcut_capturing:
            return False
        return not any(entry.instate(['disabled']) for entry in (self.start_shortcut_entry, self.shortcut_entry))

    def suspend_shortcuts(self, target='start'):
        self._shortcut_capturing = True
        self._hotkey_enabled = False
        self._hotkey.configure(enabled=False)

    def resume_shortcuts(self):
        self._end_shortcut_capture()
        self._snapshot_settings()
        self._poll_start_hotkey()

    def apply_embedded_language(self, language):
        self.game_language.set(language)
        self._apply_language()

    def apply_embedded_settings(self, language, start_key, stop_key):
        self.suspend_shortcuts()
        self.start_key.set(start_key)
        self.stop_key.set(stop_key)
        self.start_shortcut_display.set(start_key)
        self.shortcut_display.set(stop_key)
        self.apply_embedded_language(language)
        self._snapshot_settings()
        self.resume_shortcuts()

    def embedded_state(self):
        return {'_counter': dict(total=self.counter.total, run_catches=self.counter.run_catches)}

    def restore_embedded_state(self, saved):
        for name, value in saved.get('_counter', {}).items():
            setattr(self.counter, name, value)
        self._apply_language()
        self._snapshot_settings()

    open_help = show_developer_help


def main():
    remove_legacy_startup_logs()
    enable_dpi_awareness()
    try: ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('HololiveFishingAuto.Desktop.HookIcon')
    except (AttributeError,OSError): pass
    root = tk.Tk()
    FishingApp(root)
    root.mainloop()


if __name__=='__main__': main()
