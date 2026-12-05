"""Run one unchanged upstream UI in its own interpreter and Tk container."""
from __future__ import annotations

import argparse
import ctypes
import importlib
import os
import re
from pathlib import Path
import runpy
import sys
import traceback

from holodori.channel import read_json, write_json
from holodori.modules import BY_ID
from holodori.settings import LANGUAGES, hotkeys_conflict


def validate_shared_settings(language, start_key, stop_key):
    if language not in LANGUAGES:
        raise ValueError(f'Unsupported language: {language}')
    if hotkeys_conflict(start_key, stop_key):
        raise ValueError('Start and stop shortcuts conflict')


def shortcut_values(app):
    result = {}
    for name in ('start_key', 'stop_key'):
        value = getattr(app, name, None)
        result[name] = value.get() if hasattr(value, 'get') else value
    return result


def shortcut_widgets(app):
    widgets = [widget for name in ('start_key_label', 'stop_key_label', 'start_shortcut_label',
               'shortcut_label', 'start_entry', 'stop_entry', 'start_shortcut_entry', 'shortcut_entry')
               if (widget := getattr(app, name, None)) is not None]
    widgets.extend(getattr(app, 'shortcut_entries', ()))
    frames = getattr(app, 'field_frames', {})
    widgets.extend(frames[name] for name in ('start', 'stop') if name in frames)
    return tuple(dict.fromkeys(widgets))


def language_variable(app, module_id):
    return getattr(app, 'game_language' if module_id == 'fishing' else 'language', None)


def widget_disabled(widget):
    if hasattr(widget, 'instate'):
        return widget.instate(['disabled'])
    return str(widget.cget('state')) == 'disabled'


def language_enabled(app):
    choice = getattr(app, 'language_choice', None)
    return choice is None or not widget_disabled(choice)


def hide_shared_controls(app):
    """Replace original language/shortcut rows with the shared host controls."""
    widgets = tuple(widget for name in ('language_label', 'language_choice')
                    if (widget := getattr(app, name, None)) is not None)
    widgets += shortcut_widgets(app)
    widgets += chrome_widgets(app)
    for name in ('form_rows', 'form_labels'):
        rows = getattr(app, name, None)
        if isinstance(rows, list):
            rows[:] = [widget for widget in rows if widget not in widgets]
    for widget in widgets:
        if widget.winfo_manager() == 'grid':
            widget.grid_remove()
        elif widget.winfo_manager() == 'pack':
            widget.pack_forget()
    normalize_embedded_layout(app)
    return all(not widget.winfo_manager() for widget in widgets)


def normalize_embedded_layout(app):
    """Let the host own page margins while upstream keeps its card spacing."""
    main = getattr(app, 'main', None) or getattr(app, 'main_frame', None)
    if main is None or not hasattr(app, 'px'):
        return
    scrollbar = next((widget for name in ('page_scroll', 'window_scroll', 'page_scrollbar')
                      if (widget := getattr(app, name, None)) is not None), None)
    gutter = scrollbar.winfo_reqwidth() if scrollbar is not None and scrollbar.winfo_manager() else 0
    margin = app.px(20)
    padding = (margin, 0, max(0, margin-gutter), 0)
    current = tuple(str(value) for value in main.cget('padding'))
    if current != tuple(map(str, padding)):
        main.configure(padding=padding)
    # Fishing compresses vertical padding based on the embedded client height.
    # Reserve the same action row in every mode, independently of that spacing.
    start, stop = (getattr(app, name, None) for name in ('start_button', 'stop_button'))
    if start is not None and stop is not None and start.master is stop.master:
        controls = start.master
        height = app.px(40)
        if int(controls.cget('height')) != height:
            controls.configure(height=height)
        if controls.grid_propagate():
            controls.grid_propagate(False)
        controls.rowconfigure(0, weight=1)
        for button in (start, stop):
            if set(button.grid_info()['sticky']) != set('nsew'):
                button.grid_configure(sticky='nsew')


def embedded_layout(app):
    main = getattr(app, 'main', None) or getattr(app, 'main_frame', None)
    root = getattr(app, 'root', None)
    if main is None or root is None:
        return {}
    cards = sorted((widget for widget in main.winfo_children()
                    if widget.winfo_manager() == 'grid' and 'style' in widget.keys()
                    and str(widget.cget('style')) == 'Card.TFrame'),
                   key=lambda widget: int(widget.grid_info()['row']))
    if len(cards) < 2 or cards[0].winfo_width() <= 1:
        return {}
    first, second = cards[:2]
    return dict(first_card={
        'left': first.winfo_rootx()-root.winfo_rootx(),
        'right': first.winfo_rootx()-root.winfo_rootx()+first.winfo_width(),
        'top': first.winfo_rooty()-root.winfo_rooty(),
    }, card_gap=second.winfo_rooty()-first.winfo_rooty()-first.winfo_height(),
       action_buttons={name: {'height': widget.winfo_height(),
                              'requested_height': widget.winfo_reqheight(),
                              'width': widget.winfo_width()}
                       for name in ('start_button', 'stop_button')
                       if (widget := getattr(app, name, None)) is not None})


def chrome_widgets(app):
    """Move introductory text to the host and hide repeated headings/versions."""
    widgets = []
    for name in ('title_label','subtitle','title'):
        heading = getattr(getattr(app,name,None),'master',None)
        if heading is not None:
            widgets.append(heading)
    widgets.extend(widget for name in ('instructions','status','version_label')
                   if (widget := getattr(app,name,None)) is not None)
    root = getattr(app,'root',None)
    if root is not None and hasattr(root,'winfo_children'):
        pending = list(root.winfo_children())
        while pending:
            widget = pending.pop()
            pending.extend(widget.winfo_children())
            if 'text' in widget.keys() and re.fullmatch(r'[vV]\d+\.\d+(?:\.\d+)?', str(widget.cget('text')).strip()):
                widgets.append(widget)
    return tuple(dict.fromkeys(widgets))


def intro_status(app):
    def label_value(name, option):
        widget = getattr(app,name,None)
        return str(widget.cget(option)) if widget is not None else ''
    return dict(instructions=label_value('instructions','text'),
                display_status=label_value('status','text'),
                status_color=label_value('status','foreground'))


def language_selector_hidden(app):
    return all(not widget.winfo_manager() for name in ('language_label', 'language_choice')
               if (widget := getattr(app, name, None)) is not None)


def shortcuts_enabled(app, module_id, *, shared_capture=False):
    if busy(app, module_id) or (module_id == 'cooking' and getattr(app, 'child', None) is not None):
        return False
    if any(getattr(app, name, False) for name in ('closing', '_closing', 'reset_confirming')):
        return False
    if any(getattr(app, name, None) is not None for name in ('help_dialog', '_developer_help_dialog')):
        return False
    if not shared_capture and any(getattr(app, name, False) for name in (
            'capture_target', '_shortcut_capturing', '_capturing', 'capturing')):
        return False
    for name in ('start_entry', 'stop_entry', 'start_shortcut_entry', 'shortcut_entry'):
        widget = getattr(app, name, None)
        if widget is not None and widget_disabled(widget):
            return False
    return True


def suspend_shortcuts(app, module_id, target='start'):
    """Match original capture guards as well as disabling native listeners."""
    if module_id == 'high_low':
        if app.capture_target != target:
            app.capture_target = target
            app.configure_hotkeys()  # Invalidates already queued shortcut messages.
        app.start_hotkey.configure(enabled=False)
        app.stop_hotkey.configure(enabled=False)
    elif module_id == 'fishing':
        app._shortcut_capturing = True
        app._hotkey_enabled = False
        app._hotkey.configure(enabled=False)
    elif module_id == 'jump_rope':
        if not app._capturing:
            app._hotkey_generation += 1
        app._capturing = True
        app.hotkey.configure(enabled=False)
    elif module_id == 'puka_puka':
        app.begin_capture()
    else:
        app.capturing = app.start_key if target == 'start' else app.stop_key
        app.configure_hotkeys()
        app.start_listener.configure(enabled=False)
        app.stop_listener.configure(enabled=False)


def resume_shortcuts(app, module_id):
    if module_id == 'fishing':
        app._end_shortcut_capture()
        app._snapshot_settings()
        app._poll_start_hotkey()
    else:
        app.end_capture()


def apply_shared_settings(app, module_id, language, start_key, stop_key):
    """Validate all fields before changing native listeners or Tk variables."""
    validate_shared_settings(language, start_key, stop_key)
    suspend_shortcuts(app, module_id)
    if module_id == 'high_low':
        app.start_key, app.stop_key = start_key, stop_key
    else:
        app.start_key.set(start_key)
        app.stop_key.set(stop_key)
    for name, value in (('start_display', start_key), ('stop_display', stop_key),
                        ('start_shortcut_display', start_key), ('shortcut_display', stop_key)):
        display = getattr(app, name, None)
        if display is not None:
            display.set(value)
    change_language(app, module_id, language)
    if module_id == 'high_low':
        app.configure_hotkeys()
        app.save_settings()
    elif module_id == 'fishing':
        app._snapshot_settings()
    elif module_id == 'cooking':
        app.save_settings()
        app.configure_hotkeys()
    resume_shortcuts(app, module_id)
    hide_shared_controls(app)


def change_language(app, module_id, language):
    if language not in LANGUAGES:
        raise ValueError(f'Unsupported language: {language}')
    variable = language_variable(app, module_id)
    if variable is None:
        raise ValueError(f'Missing language variable for {module_id}')
    variable.set(language)
    handler = {'high_low': 'change_language', 'fishing': '_apply_language',
               'jump_rope': 'apply_language', 'cooking': 'translate', 'puka_puka': 'translate'}[module_id]
    getattr(app, handler)()
    hide_shared_controls(app)


def dpi_awareness():
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        pass


def preserve_host_title(root):
    """Embedded Tk shares the host's native window; only the host names it."""
    original_title = root.wm_title

    def embedded_title(string=None):
        if string is None:
            return original_title()
        return ''

    root.title = root.wm_title = embedded_title


def capture_window_size(root):
    """Record upstream defaults without resizing the native embedded container."""
    result = {}
    geometry, minsize = root.geometry, root.minsize

    def embedded_geometry(value=None):
        if value is None:
            return geometry()
        match = re.match(r'^(\d+)x(\d+)', value)
        if match:
            result['size'] = [int(item) for item in match.groups()]
        return ''

    def embedded_minsize(width=None, height=None):
        if width is None:
            return tuple(result.get('minimum', minsize()))
        result['minimum'] = [int(width), int(height)]
        return ''

    root.geometry = root.wm_geometry = embedded_geometry
    root.minsize = root.wm_minsize = embedded_minsize
    return result


def activate_source(module_id):
    module = BY_ID[module_id]
    if not (module.path / (module.entry + '.py')).is_file():
        raise FileNotFoundError(f'Missing component source: {module.path}')
    os.chdir(module.path)
    sys.path.insert(0, str(module.path))
    return module


def cooking_worker():
    module = activate_source('cooking')
    # The standalone frozen layout puts models at _MEIPASS/models. Integration
    # keeps them with the unchanged cooking source and shares the import root.
    sys.path.insert(0, str(module.path / 'outputs' / 'kitchen-bot'))
    backend = importlib.import_module('inference_backend')
    backend.MODEL_DIRECTORY = module.path / 'models' / 'inference'
    runpy.run_path(str(module.path / 'gui.py'), run_name='__main__')


def check_high_low():
    """Exercise the packaged OCR and poker optimizer without game capture."""
    import json
    parser = argparse.ArgumentParser()
    parser.add_argument('--check-high-low-only', action='store_true')
    parser.add_argument('--fixture', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    fixture, report = args.fixture.resolve(), args.report.resolve()
    activate_source('high_low')
    try:
        import cv2
        import numpy as np
        from auto_bot import ocr
        from poker_core import verify_engine
        from reward_vision import read_result_number

        frame = cv2.imdecode(np.fromfile(fixture, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise ValueError('Cannot read the settlement reference frame')
        if frame.shape[:2] != (1080, 1920):
            frame = cv2.resize(frame[30:], (1920, 1080), interpolation=cv2.INTER_CUBIC)
        reward = read_result_number(frame, (990, 290, 600, 150), ocr)
        if reward != 12800:
            raise ValueError(f'Expected a settlement of 12800, got {reward!r}')
        verify_engine()
        result = dict(passed=True, reward=reward, optimizer_verified=True, game_inputs_sent=0)
    except Exception:
        result = dict(passed=False, error=traceback.format_exc(), game_inputs_sent=0)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2), encoding='utf-8')
    if not result['passed']:
        raise SystemExit(1)


def check_jump_model():
    """Exercise the original detector with synthetic pixels and no game adapter."""
    import json
    parser = argparse.ArgumentParser()
    parser.add_argument('--check-jump-model-only', action='store_true')
    parser.add_argument('--backend', choices=('auto', 'gpu', 'directml'), default='auto')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    args.report = args.report.resolve()
    spec = activate_source('jump_rope')
    import numpy as np
    from detector import FullFrameDetector
    detector = None
    try:
        detector = FullFrameDetector(backend=args.backend)
        observation = detector.observe(np.zeros((720,1280,3), dtype=np.uint8))
        result = dict(passed=True, backend=detector.backend, fallback_reason=detector.fallback_reason,
                      detections=len(observation.detections), game_inputs_sent=0,
                      capture='synthetic arrays only', torch_imported='torch' in sys.modules,
                      model_directory=str(spec.path/'models'))
        if 'tensorrt' in sys.modules:
            import tensorrt
            result.update(tensorrt=tensorrt.__version__, tensorrt_module=tensorrt.__file__)
    except Exception:
        result = dict(passed=False, error=traceback.format_exc(), game_inputs_sent=0)
    finally:
        if detector is not None and hasattr(detector.runtime, 'close'):
            detector.runtime.close()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, indent=2), encoding='utf-8')
    if not result['passed']:
        raise SystemExit(1)


def check_raft_search():
    """Run the packaged Raft Chess solver without capturing or clicking the game."""
    parser = argparse.ArgumentParser()
    parser.add_argument('--check-raft-search-only', action='store_true')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    report = args.report.resolve()
    try:
        activate_source('puka_puka')
        from solver import NATIVE_SEARCH_SOURCE, Move, Position, recommend, warmup_native_search

        if not warmup_native_search():
            raise RuntimeError('The native Raft Chess solver could not start')
        won = Position((0, 0, 0, 0, 0, 1, -1, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        lost = Position((0, 1, 4, 0, 0, 2, 0, 0, -3, 0, 0, -2, 0, -1, 0, -4), (), (3,))
        win, defeat = [recommend(pos, seconds=15) for pos in (won, lost)]
        if win != (1, 1, [Move(5, 6)], NATIVE_SEARCH_SOURCE):
            raise ValueError(f'Unexpected result for the forced win: {win!r}')
        if defeat[:2] != (-1, 3) or not defeat[2] or defeat[3] != NATIVE_SEARCH_SOURCE:
            raise ValueError(f'Unexpected result for the forced loss: {defeat!r}')
        result = dict(passed=True, backend=win[3], winning_plies=win[1], longest_loss_plies=defeat[1])
    except Exception:
        result = dict(passed=False, error=traceback.format_exc())
    result['game_inputs_sent'] = 0
    report.parent.mkdir(parents=True, exist_ok=True)
    write_json(report, result)
    if not result['passed']:
        raise SystemExit(1)


def defer_hotkey_start(upstream):
    """Keep constructor defaults unregistered until shared settings are applied."""
    original = upstream.GlobalHotkey
    pending = []

    class DeferredHotkey(original):
        def start(self):
            if self not in pending:
                pending.append(self)

    upstream.GlobalHotkey = DeferredHotkey

    def start_configured():
        for listener in pending:
            original.start(listener)
        pending.clear()
        upstream.GlobalHotkey = original

    return start_configured


def snapshot(app, spec):
    saved = {name: getattr(app, name).get() for name in spec.fields}
    # Keep the displayed result when returning to a stopped function.
    if spec.id == 'high_low':
        saved['_keys'] = dict(start=app.start_key, stop=app.stop_key)
    elif spec.id == 'fishing':
        saved['_counter'] = dict(total=app.counter.total, run_catches=app.counter.run_catches)
    elif spec.id == 'jump_rope':
        saved['_summary'] = (dict(done=app.session.completed_rounds,
            target=app.session.config.rounds, inputs=app.session.inputs)
            if app.session else getattr(app, '_holodori_summary', None))
    elif spec.id in ('cooking', 'puka_puka'):
        saved['_completed'] = app.completed
    return saved


def restore(app, spec, saved):
    for name in spec.fields:
        if name in saved:
            getattr(app, name).set(saved[name])
    if spec.id == 'fishing':
        for name, value in saved.get('_counter', {}).items():
            setattr(app.counter, name, value)
        app._apply_language()
        app._snapshot_settings()
    elif spec.id == 'jump_rope':
        app._holodori_summary = saved.get('_summary')
        if app._holodori_summary:
            import types
            original_refresh = app.refresh_counts
            def refresh_counts(self):
                if self.session or not self._holodori_summary:
                    return original_refresh()
                summary = self._holodori_summary
                self.counter.configure(text=self.tr('counter', done=summary['done'], target=summary['target']))
                self.inputs_label.configure(text=self.tr('inputs', count=summary['inputs']))
            app.refresh_counts = types.MethodType(refresh_counts, app)
        app.apply_language()
        app.set_controls(False)
    elif spec.id == 'cooking':
        app.completed = saved.get('_completed', 0)
        app.translate()
        app.set_controls()
    elif spec.id == 'puka_puka':
        app.completed = saved.get('_completed', 0)
        app.translate()
    elif spec.id == 'high_low':
        keys = saved.get('_keys', {})
        app.start_key = keys.get('start', app.start_key)
        app.stop_key = keys.get('stop', app.stop_key)
        app.start_display.set(app.start_key)
        app.stop_display.set(app.stop_key)
        app.start_hotkey.configure(value=app.start_key)
        app.stop_hotkey.configure(value=app.stop_key)
        app.apply_language()


def busy(app, module_id):
    if module_id == 'cooking':
        return app.child is not None and app.run_state not in ('ready', 'idle', 'error', 'completed')
    worker = getattr(app, 'worker', None)
    return bool(worker and worker.is_alive())


class EmbeddedSession:
    def __init__(self, root, app, spec, channel, *, smoke=False):
        self.root, self.app, self.spec, self.channel = root, app, spec, channel
        self.request = 0
        self.closing = False
        self.errors = []
        self.smoke = smoke
        self.last_state = 'ready'
        self.status_extra = {}
        self.permission_signature = None
        self.hide_job = None
        self.capture_active = False
        self.capture_target = 'start'
        root.report_callback_exception = self.callback_error
        hide_shared_controls(app)
        if hasattr(root, 'bind'):
            root.bind('<Configure>', self.schedule_hide_language, add='+')
        self.publish('ready')
        root.after(75, self.poll)

    def language_status(self):
        variable = language_variable(self.app, self.spec.id)
        hidden = hide_shared_controls(self.app)
        return dict(language=variable.get() if variable is not None else None,
                    language_enabled=language_enabled(self.app),
                    language_selector_hidden=language_selector_hidden(self.app),
                    shared_controls_hidden=hidden,
                    embedded_chrome_hidden=all(not widget.winfo_manager() for widget in chrome_widgets(self.app)),
                    shortcuts_enabled=shortcuts_enabled(self.app, self.spec.id, shared_capture=self.capture_active),
                    capture_active=self.capture_active,
                    window_defaults=getattr(self.app, '_holodori_window_defaults', {}),
                    layout=embedded_layout(self.app),
                    **shortcut_values(self.app), **intro_status(self.app))

    def publish(self, state, **extra):
        self.last_state = state
        self.status_extra.update(extra)
        language = self.language_status()
        active = busy(self.app, self.spec.id)
        self.permission_signature = repr((active, language))
        write_json(self.channel / 'status.json', dict(
            state=state, request=self.request, module=self.spec.id,
            busy=active, snapshot=snapshot(self.app, self.spec),
            errors=self.errors, **language, **self.status_extra))

    def schedule_hide_language(self, _event=None):
        if not self.closing and self.hide_job is None:
            self.hide_job = self.root.after_idle(self.finish_hide_language)

    def finish_hide_language(self):
        self.hide_job = None
        if not self.closing:
            hide_shared_controls(self.app)

    def publish_permission_change(self):
        language = self.language_status()
        signature = repr((busy(self.app, self.spec.id), language))
        if signature != self.permission_signature:
            self.publish(self.last_state)

    def callback_error(self, kind, error, tb):
        self.errors.append(''.join(traceback.format_exception(kind, error, tb)))
        self.publish('callback_error')
        if not self.closing:
            self.closing = True
            self.app.close()

    def poll(self):
        command = read_json(self.channel / 'command.json', {})
        if command.get('request', 0) > self.request:
            self.request = command['request']
            action = command.get('action')
            if action in ('close', 'deactivate'):
                if action == 'deactivate' and busy(self.app, self.spec.id):
                    self.publish('blocked')
                else:
                    self.closing = True
                    self.publish('closing')
                    self.app.close()
                    return
            elif action == 'snapshot':
                self.publish('ready')
            elif action == 'language':
                value = command.get('language')
                accepted = value in LANGUAGES and language_enabled(self.app)
                if accepted:
                    change_language(self.app, self.spec.id, value)
                    if self.capture_active:
                        suspend_shortcuts(self.app, self.spec.id, self.capture_target)
                self.publish('ready', language_accepted=accepted)
            elif action == 'capture':
                enabled = bool(command.get('enabled'))
                target = command.get('target', 'start')
                accepted = (not enabled or target in ('start', 'stop') and
                            shortcuts_enabled(self.app, self.spec.id, shared_capture=self.capture_active))
                if accepted:
                    if enabled:
                        self.capture_active = True
                        self.capture_target = target
                        suspend_shortcuts(self.app, self.spec.id, target)
                    elif self.capture_active:
                        self.capture_active = False
                        resume_shortcuts(self.app, self.spec.id)
                self.publish('ready', capture_accepted=accepted)
            elif action == 'settings':
                settings = command.get('settings', command)
                accepted = shortcuts_enabled(self.app, self.spec.id, shared_capture=self.capture_active)
                accepted = accepted and language_enabled(self.app)
                problem = None
                if accepted:
                    try:
                        apply_shared_settings(self.app, self.spec.id, settings.get('language'),
                                              settings.get('start_key'), settings.get('stop_key'))
                        self.capture_active = False
                    except (ValueError, TypeError, AttributeError) as error:
                        accepted, problem = False, str(error)
                self.publish('ready', settings_accepted=accepted, settings_error=problem)
            elif action == 'set_fields' and self.smoke:
                restore(self.app, self.spec, command['fields'])
                self.publish('ready')
            elif action == 'dialog' and self.smoke:
                # Test original help dialogs, without starting any automation.
                method = {'high_low': 'show_strategy_help', 'fishing': 'show_developer_help',
                          'jump_rope': 'show_help', 'cooking': 'show_developer_help',
                          'puka_puka': 'show_help'}[self.spec.id]
                getattr(self.app, method)()
                self.root.after(150, self.close_dialogs)
        if not self.closing:
            if self.capture_active and busy(self.app, self.spec.id):
                self.capture_active = False
                resume_shortcuts(self.app, self.spec.id)
            if self.capture_active:
                suspend_shortcuts(self.app, self.spec.id, self.capture_target)
            self.publish_permission_change()
            self.root.after(75, self.poll)

    def close_dialogs(self):
        import tkinter as tk
        for child in self.root.winfo_children():
            if isinstance(child, tk.Toplevel):
                protocol = child.protocol('WM_DELETE_WINDOW')
                if protocol:
                    child.tk.call(protocol)
                else:
                    child.destroy()
        self.publish('ready', dialog_checked=True)


def embedded_main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--embedded', choices=BY_ID, required=True)
    parser.add_argument('--container', required=True)
    parser.add_argument('--channel', type=Path, required=True)
    parser.add_argument('--language', choices=LANGUAGES, default='繁體中文')
    parser.add_argument('--start-key', default='F8')
    parser.add_argument('--stop-key', default='INSERT')
    parser.add_argument('--smoke', action='store_true')
    args = parser.parse_args()
    dpi_awareness()
    try:
        spec = activate_source(args.embedded)
        upstream = importlib.import_module(spec.entry)
        import tkinter as tk
        if args.smoke:
            class NoHotkey:
                def __init__(self, *a, **k): pass
                def start(self): pass
                def configure(self, *a, **k): pass
                def close(self): pass
            upstream.GlobalHotkey = NoHotkey
            if spec.id == 'high_low':
                original = upstream.HololiveBotUI.__init__
                upstream.HololiveBotUI.__init__ = lambda self, root: original(self, root, hotkey_factory=NoHotkey)
        root = tk.Tk(use=args.container)
        preserve_host_title(root)
        window_defaults = capture_window_size(root)
        start_configured = defer_hotkey_start(upstream) if spec.id == 'fishing' else None
        if spec.id == 'high_low':
            upstream.prepare_user_data(upstream.auto_bot.APP_DIR)
        constructor = getattr(upstream, spec.app_class)
        if spec.id == 'fishing':
            app = constructor(root, shortcuts=dict(start_key=args.start_key, stop_key=args.stop_key),
                              persist_shortcuts=False)
        elif spec.id == 'puka_puka':
            app = constructor(root, smoke=args.smoke)
        else:
            app = constructor(root)
        app._holodori_window_defaults = window_defaults
        saved = read_json(args.channel / 'restore.json', {})
        if saved:
            restore(app, spec, saved)
        apply_shared_settings(app, spec.id, args.language, args.start_key, args.stop_key)
        if start_configured is not None:
            start_configured()
        session = EmbeddedSession(root, app, spec, args.channel, smoke=args.smoke)
        root.mainloop()
        write_json(args.channel / 'status.json', dict(state='closed', request=session.request,
                   module=spec.id, errors=session.errors,
                   error='\n'.join(session.errors),
                   snapshot=read_json(args.channel / 'status.json', {}).get('snapshot', {})))
        if session.errors:
            raise SystemExit(1)
    except Exception:
        write_json(args.channel / 'status.json', {'state': 'error', 'error': traceback.format_exc()})
        # The host owns error presentation. An uncaught frozen exception would
        # open a second modal window and prevent the failed process from exiting.
        raise SystemExit(1)
