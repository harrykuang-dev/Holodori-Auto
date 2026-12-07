"""Check the integration boundary without reading the game or sending input."""
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from holodori.channel import read_json, write_json
from holodori.modules import MODULES
from holodori import runtime
from holodori.runtime import (EmbeddedSession, apply_shared_settings, busy, change_language,
    chrome_widgets, hide_shared_controls, restore, shortcut_values, shortcuts_enabled, snapshot,
    validate_shared_settings)
from holodori.windows import DEFAULT_ASPECT_RATIO, compute_default_client_geometry


class Variable:
    def __init__(self, value): self.value = value
    def get(self): return self.value
    def set(self, value): self.value = value


class Widget:
    def __init__(self, manager='grid', disabled=False):
        self.manager, self.disabled = manager, disabled
    def winfo_manager(self): return self.manager
    def grid_remove(self): self.manager = ''
    def pack_forget(self): self.manager = ''
    def instate(self, _states): return self.disabled


class FakeEmbeddedApp:
    def __init__(self, *, busy=False):
        self._busy = busy
        self.language = Variable('繁體中文')
        self.language_label = Widget()
        self.language_choice = Widget()
        self.start_key = Variable('F8')
        self.stop_key = Variable('Insert')
        self.start_display = Variable('F8')
        self.stop_display = Variable('Insert')
        self.start_entry = Widget('pack')
        self.stop_entry = Widget('pack')
        self.field_frames = {'start': Widget(), 'stop': Widget(), 'target': Widget()}
        self.form_rows = [self.language_label, self.language_choice, self.field_frames['start'], self.field_frames['target']]
        self.form_labels = [self.language_label]
        self.capturing = False
        self.help_dialog = None
        self.state = {'_counter': {'total': 7}}
        self.close = Mock()
        self.open_help = Mock()
        self.suspended = []
        self.resumed = 0
        self.language_calls = []

    def is_busy(self):
        return self._busy

    def can_edit_language(self):
        return not self.language_choice.instate(['disabled'])

    def can_edit_shortcuts(self, *, shared_capture=False):
        if self._busy or self.help_dialog is not None:
            return False
        if not shared_capture and self.capturing:
            return False
        return not (self.start_entry.instate(['disabled']) or self.stop_entry.instate(['disabled']))

    def suspend_shortcuts(self, target='start'):
        self.capturing = True
        self.suspended.append(target)

    def resume_shortcuts(self):
        self.capturing = False
        self.resumed += 1

    def apply_embedded_language(self, language):
        self.language.set(language)
        self.language_calls.append(language)

    def apply_embedded_settings(self, language, start_key, stop_key):
        self.suspend_shortcuts()
        self.start_key.set(start_key)
        self.stop_key.set(stop_key)
        self.start_display.set(start_key)
        self.stop_display.set(stop_key)
        self.apply_embedded_language(language)
        self.resume_shortcuts()

    def embedded_state(self):
        return dict(self.state)

    def restore_embedded_state(self, saved):
        if '_counter' in saved:
            self.state['_counter'] = dict(saved['_counter'])


class RuntimeContractTests(unittest.TestCase):
    def test_cooking_worker_remaps_models_without_changing_shared_frozen_root(self):
        source = Path('C:/bundle/upstream/cooking')
        backend = SimpleNamespace(MODEL_DIRECTORY=Path('C:/bundle/models/inference'))
        with (patch.object(runtime, 'activate_source', return_value=SimpleNamespace(path=source)),
              patch.object(runtime.importlib, 'import_module', return_value=backend),
              patch.object(runtime.runpy, 'run_path') as run,
              patch.object(runtime.sys, 'path', list(runtime.sys.path)),
              patch.object(runtime.sys, '_MEIPASS', 'C:/bundle', create=True)):
            runtime.cooking_worker()
            self.assertEqual(backend.MODEL_DIRECTORY, source/'models/inference')
            self.assertEqual(runtime.sys._MEIPASS, 'C:/bundle')
            run.assert_called_once_with(str(source/'gui.py'), run_name='__main__')

    def test_embedded_size_contract_records_original_dpi_scaled_defaults(self):
        root = SimpleNamespace(geometry=Mock(return_value='500x930+0+0'), minsize=Mock(return_value=(1, 1)))
        geometry, minimum = root.geometry, root.minsize
        defaults = runtime.capture_window_size(root)
        root.geometry('517x1055+100+200')
        root.minsize(450, 800)
        self.assertEqual(defaults, {'size': [517, 1055], 'minimum': [450, 800]})
        geometry.assert_not_called()
        minimum.assert_not_called()
        self.assertEqual(root.geometry(), '500x930+0+0')
        self.assertEqual(root.minsize(), (450, 800))

    def test_fishing_listener_starts_only_with_the_shared_shortcut(self):
        reports = []

        class Listener:
            def __init__(self): self.key = 'F8'
            def configure(self, value): self.key = value
            def start(self): reports.append(self.key)

        upstream = SimpleNamespace(GlobalHotkey=Listener)
        start_configured = runtime.defer_hotkey_start(upstream)
        listener = upstream.GlobalHotkey()
        listener.start()
        listener.start()
        self.assertEqual(reports, [])
        listener.configure('PAGEUP')
        start_configured()
        self.assertEqual(reports, ['PAGEUP'])
        self.assertIs(upstream.GlobalHotkey, Listener)
        start_configured()
        self.assertEqual(reports, ['PAGEUP'])

    def make_session(self, directory, running):
        app = FakeEmbeddedApp(busy=running)
        root = SimpleNamespace(after=Mock())
        spec = SimpleNamespace(id='fishing', fields=())
        return EmbeddedSession(root, app, spec, directory), app

    def test_switch_cannot_interrupt_an_active_worker(self):
        with tempfile.TemporaryDirectory() as temporary:
            channel = Path(temporary)
            session, app = self.make_session(channel, True)
            write_json(channel / 'command.json', {'request': 1, 'action': 'deactivate'})
            session.poll()
            self.assertEqual(read_json(channel / 'status.json')['state'], 'blocked')
            app.close.assert_not_called()
            self.assertFalse(session.closing)

    def test_host_close_calls_original_stop_even_while_busy(self):
        with tempfile.TemporaryDirectory() as temporary:
            channel = Path(temporary)
            session, app = self.make_session(channel, True)
            write_json(channel / 'command.json', {'request': 1, 'action': 'close'})
            session.poll()
            app.close.assert_called_once()
            status = read_json(channel / 'status.json')
            self.assertEqual(status['state'], 'closing')
            self.assertEqual(status['snapshot']['_counter']['total'], 7)

    def test_callback_error_stops_original_worker_and_keeps_traceback(self):
        with tempfile.TemporaryDirectory() as temporary:
            channel = Path(temporary)
            session, app = self.make_session(channel, True)
            session.callback_error(ValueError, ValueError('callback failed'), None)
            app.close.assert_called_once()
            self.assertTrue(session.closing)
            self.assertIn('callback failed', read_json(channel / 'status.json')['errors'][0])

    def test_snapshot_and_restore_roundtrip_fields_and_embedded_state(self):
        spec = SimpleNamespace(id='fishing', fields=('start_display', 'stop_display'))
        app = FakeEmbeddedApp()
        saved = snapshot(app, spec)
        self.assertEqual(saved['start_display'], 'F8')
        self.assertEqual(saved['_counter']['total'], 7)
        saved['start_display'] = 'F7'
        saved['_counter'] = {'total': 12}
        restore(app, spec, saved)
        self.assertEqual(app.start_display.get(), 'F7')
        self.assertEqual(app.state['_counter']['total'], 12)

    def test_shared_controls_stay_hidden_without_removing_other_fields(self):
        app = FakeEmbeddedApp()
        self.assertTrue(hide_shared_controls(app))
        self.assertEqual(app.form_rows, [app.field_frames['target']])
        self.assertEqual(app.form_labels, [])
        self.assertEqual(app.field_frames['target'].winfo_manager(), 'grid')
        app.language_choice.manager = app.field_frames['start'].manager = 'grid'
        self.assertTrue(hide_shared_controls(app))
        self.assertEqual(app.language_choice.winfo_manager(), '')
        self.assertEqual(app.start_entry.winfo_manager(), '')

    def test_language_and_shared_settings_dispatch_through_app_contract(self):
        app = FakeEmbeddedApp()
        change_language(app, '日本語')
        self.assertEqual(app.language.get(), '日本語')
        self.assertEqual(app.language_calls, ['日本語'])
        self.assertEqual(shortcut_values(app), dict(start_key='F8', stop_key='Insert'))

        apply_shared_settings(app, 'English', 'Ctrl+F7', 'Alt+F10')
        self.assertEqual(shortcut_values(app), dict(start_key='Ctrl+F7', stop_key='Alt+F10'))
        self.assertEqual(app.start_display.get(), 'Ctrl+F7')
        self.assertEqual(app.language.get(), 'English')
        self.assertTrue(shortcuts_enabled(app))

    def test_invalid_shared_settings_do_not_mutate_any_field_or_listener(self):
        app = FakeEmbeddedApp()
        with self.assertRaises(ValueError):
            apply_shared_settings(app, 'English', 'F8', 'Ctrl+F8')
        self.assertEqual(shortcut_values(app), dict(start_key='F8', stop_key='Insert'))
        self.assertEqual(app.language.get(), '繁體中文')
        self.assertEqual(app.suspended, [])

    def test_shared_settings_validate_overlapping_physical_shortcuts(self):
        validate_shared_settings('English', 'Ctrl+F8', 'Alt+F8')
        with self.assertRaisesRegex(ValueError, 'shortcuts conflict'):
            validate_shared_settings('English', 'Escape', 'Ctrl+ESC')
        with self.assertRaisesRegex(ValueError, 'Unsupported language'):
            validate_shared_settings('French', 'F8', 'INSERT')

    def test_capture_suspends_shortcuts_and_settings_commit_ends_capture(self):
        with tempfile.TemporaryDirectory() as temporary:
            channel = Path(temporary)
            app = FakeEmbeddedApp()
            root = SimpleNamespace(after=Mock(), after_idle=Mock(), bind=Mock())
            session = EmbeddedSession(root, app, SimpleNamespace(id='jump_rope', fields=()), channel)
            write_json(channel / 'command.json', {'request': 1, 'action': 'capture', 'enabled': True, 'target': 'stop'})
            session.poll()
            status = read_json(channel / 'status.json')
            self.assertTrue(status['capture_active'])
            self.assertTrue(status['capture_accepted'])
            self.assertEqual(app.suspended[-1], 'stop')
            write_json(channel / 'command.json', {'request': 2, 'action': 'settings',
                'language': 'English', 'start_key': 'F7', 'stop_key': 'Ctrl+F10'})
            session.poll()
            status = read_json(channel / 'status.json')
            self.assertTrue(status['settings_accepted'])
            self.assertFalse(status['capture_active'])
            self.assertTrue(status['shared_controls_hidden'])
            self.assertEqual(status['start_key'], 'F7')
            self.assertEqual(status['stop_key'], 'Ctrl+F10')

    def test_live_worker_capture_is_rejected_without_suspending_shortcuts(self):
        with tempfile.TemporaryDirectory() as temporary:
            channel = Path(temporary)
            app = FakeEmbeddedApp(busy=True)
            session = EmbeddedSession(SimpleNamespace(after=Mock()), app,
                                      SimpleNamespace(id='high_low', fields=()), channel)
            write_json(channel / 'command.json', {'request': 1, 'action': 'capture', 'enabled': True})
            session.poll()
            self.assertFalse(read_json(channel / 'status.json')['capture_accepted'])
            self.assertEqual(app.suspended, [])

    def test_dialog_smoke_action_calls_uniform_open_help(self):
        with tempfile.TemporaryDirectory() as temporary:
            channel = Path(temporary)
            app = FakeEmbeddedApp()
            root = SimpleNamespace(after=Mock())
            session = EmbeddedSession(root, app, SimpleNamespace(id='jump_rope', fields=()), channel, smoke=True)
            write_json(channel / 'command.json', {'request': 1, 'action': 'dialog'})
            session.poll()
            app.open_help.assert_called_once_with()

    def test_permission_updates_are_conditional_and_keep_dialog_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            channel = Path(temporary)
            app = FakeEmbeddedApp()
            root = SimpleNamespace(after=Mock(), after_idle=Mock(), bind=Mock())
            session = EmbeddedSession(root, app, SimpleNamespace(id='fishing', fields=()), channel)
            session.publish('ready', dialog_checked=True)
            with patch('holodori.runtime.write_json', wraps=write_json) as write:
                session.poll()
                self.assertEqual(write.call_count, 0)
                app.language_choice.disabled = True
                session.poll()
                self.assertEqual(write.call_count, 1)
                status = read_json(channel / 'status.json')
                self.assertFalse(status['language_enabled'])
                self.assertTrue(status['dialog_checked'])
                session.poll()
                self.assertEqual(write.call_count, 1)

    def test_changed_status_is_republished_without_a_settings_change(self):
        class Caption(Widget):
            text = 'Ready'
            def cget(self, name): return self.text if name == 'text' else '#6D43AA'
        with tempfile.TemporaryDirectory() as temporary:
            channel = Path(temporary)
            app = FakeEmbeddedApp()
            app.status = Caption()
            session = EmbeddedSession(SimpleNamespace(after=Mock()), app,
                SimpleNamespace(id='fishing', fields=()), channel)
            app.status.text = 'Running'
            session.poll()
            status = read_json(channel / 'status.json')
            self.assertEqual(status['display_status'], 'Running')
            self.assertNotIn('instructions', status)
            self.assertNotIn(app.status, chrome_widgets(app))

    def test_module_status_colors_are_readable_on_white_and_page_bg(self):
        def luminance(hex_color):
            rgb = [int(hex_color[i:i+2], 16) / 255.0 for i in (1, 3, 5)]
            lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
            return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

        white_lum = luminance('#FFFFFF')
        for module in MODULES:
            ratio = (white_lum + 0.05) / (luminance(module.status_color) + 0.05)
            self.assertGreaterEqual(ratio, 3.0, f'{module.id} status_color {module.status_color} lacks contrast')

    def test_default_window_geometry_preserves_slender_ratio_across_screens(self):
        # 1440p @ 125% DPI: full default 450x1055
        size, minimum = compute_default_client_geometry(2560, 1380, 120, frame_width=18, frame_height=47)
        self.assertEqual(size, [450, 1055])
        self.assertEqual(minimum, [400, 725])
        self.assertAlmostEqual(size[0] / size[1], DEFAULT_ASPECT_RATIO, places=3)

        # 1080p @ 100% DPI: full logical 360x844
        size100, min100 = compute_default_client_geometry(1920, 1032, 96, frame_width=16, frame_height=39)
        self.assertEqual(size100, [360, 844])
        self.assertEqual(min100, [320, 580])
        self.assertAlmostEqual(size100[0] / size100[1], DEFAULT_ASPECT_RATIO, places=3)

        # 1080p @ 125% DPI: height clamped to work area, width scaled proportionally to keep ~0.4265 ratio
        size125, _ = compute_default_client_geometry(1920, 1020, 120, frame_width=18, frame_height=47)
        self.assertEqual(size125[1], 973)
        self.assertAlmostEqual(size125[0] / size125[1], DEFAULT_ASPECT_RATIO, places=2)

        # 1080p @ 150% DPI: respects minimum usable width
        size150, min150 = compute_default_client_geometry(1920, 1008, 144, frame_width=20, frame_height=56)
        self.assertEqual(size150[1], 952)
        self.assertGreaterEqual(size150[0], min150[0])


if __name__ == '__main__':
    unittest.main()
