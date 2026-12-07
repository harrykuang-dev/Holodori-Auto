"""Check focus and shortcut behavior without operating the game."""
from importlib import import_module
from pathlib import Path
from queue import SimpleQueue
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch


COMPONENT = Path(__file__).resolve().parents[1] / 'components' / 'puka_puka'
with patch.object(sys, 'path', [str(COMPONENT), *sys.path]):
    window = import_module('win_window')
    ui = import_module('puka_ui')


class ForegroundTests(unittest.TestCase):
    def test_background_window_is_brought_forward_without_restoring_or_moving(self):
        bounds = (50, 80, 1280, 790)
        switch = Mock()
        restore = Mock()
        with patch.multiple(window, set_dpi=Mock(), key=Mock(return_value=0),
                            foreground=Mock(side_effect=[10, 10, 20, 20]),
                            is_game_window=Mock(return_value=False), find_game_window=Mock(return_value=20),
                            is_iconic=Mock(return_value=False), visible_client_bounds=Mock(return_value=bounds),
                            set_foreground=switch, show_async=restore):
            game = window.GameWindow(lambda: False)
        switch.assert_called_once_with(20)
        restore.assert_not_called()
        self.assertEqual(game.bounds, bounds)

    def test_minimized_window_is_verified_after_restore(self):
        bounds = (50, 80, 1280, 790)
        restore = Mock()
        with patch.multiple(window, set_dpi=Mock(), key=Mock(return_value=0),
                            foreground=Mock(side_effect=[10, 20, 20, 20]),
                            is_game_window=Mock(return_value=False), find_game_window=Mock(return_value=20),
                            is_iconic=Mock(side_effect=[True, False]), visible_client_bounds=Mock(return_value=bounds),
                            set_foreground=Mock(), show_async=restore):
            game = window.GameWindow(lambda: False)
        restore.assert_called_once_with(20, 9)
        self.assertEqual(game.bounds, bounds)

    def test_windows_refusal_does_not_start_play(self):
        app = SimpleNamespace(messages=SimpleQueue(), stop_event=Mock())
        with patch.object(ui, 'GameWindow', side_effect=OSError('foreground refused')), \
             patch.object(ui, 'warmup_native_search'), \
             patch.object(ui, 'run') as run:
            ui.PukaPukaApp.play(app, 1, auto_refill=False)
        run.assert_not_called()
        self.assertEqual(app.messages.get_nowait(), ('error', 'foreground refused'))

    def test_search_is_warmed_before_activating_the_game(self):
        app = SimpleNamespace(messages=SimpleQueue(), stop_event=Mock())
        events = Mock()
        with (patch.object(ui, 'warmup_native_search', events.warmup),
              patch.object(ui, 'GameWindow', events.window),
              patch.object(ui, 'run', events.run)):
            ui.PukaPukaApp.play(app, 1, auto_refill=False)

        self.assertEqual(events.mock_calls[:2], [call.warmup(), call.window(app.stop_event.is_set)])
        self.assertEqual(app.messages.get_nowait(), ('playing',))
        self.assertEqual(app.messages.get_nowait(), ('finished',))

    def test_shortcut_dispatches_only_the_current_generation(self):
        for generation, should_start in [(1, False), (2, True)]:
            with self.subTest(generation=generation):
                messages = SimpleQueue()
                messages.put(('start_shortcut', generation))
                app = SimpleNamespace(
                    messages=messages, start_generation=2, worker=None,
                    closing=False, smoke=False, stop_shortcut=((), 45), stop_held=False,
                    capturing=False, help_dialog=None, root=Mock(), start=Mock(), stop=Mock(), poll=Mock(),
                )
                with patch.object(ui, 'shortcut_down', return_value=False):
                    ui.PukaPukaApp.poll(app)
                self.assertEqual(app.start.call_count, int(should_start))

    def test_prewarm_reuse_and_interruptible_wait(self):
        from threading import Event

        # Completed prewarm is reused with zero duplicate warmup calls.
        done = Event()
        done.set()
        app = SimpleNamespace(
            messages=SimpleQueue(), stop_event=Event(),
            _warmup_done=done, _warmup_started=True,
        )
        with (patch.object(ui, 'warmup_native_search') as w_search,
              patch.object(ui, 'warmup_board_model') as w_board,
              patch.object(ui, 'GameWindow'),
              patch.object(ui, 'run')):
            ui.PukaPukaApp.play(app, 1, auto_refill=False)
        w_search.assert_not_called()
        w_board.assert_not_called()

        # In-flight prewarm aborts cleanly if stop_event is set while waiting.
        pending = Event()
        stop_ev = Event()
        stop_ev.set()
        app2 = SimpleNamespace(
            messages=SimpleQueue(), stop_event=stop_ev,
            _warmup_done=pending, _warmup_started=True,
        )
        with (patch.object(ui, 'GameWindow') as gw,
              patch.object(ui, 'run') as run_fn):
            ui.PukaPukaApp.play(app2, 1, auto_refill=False)
        gw.assert_not_called()
        run_fn.assert_not_called()
        self.assertEqual(app2.messages.get_nowait(), ('stopped',))

        # Smoke mode must never launch prewarming.
        smoke_app = SimpleNamespace(
            closing=False, smoke=True, _prewarm_job=None, _warmup_started=False,
        )
        ui.PukaPukaApp.start_prewarm(smoke_app)
        self.assertFalse(smoke_app._warmup_started)

    def test_error_state_uses_dark_red_and_recovers_to_status_color(self):
        app = SimpleNamespace(
            status=Mock(), count_label=Mock(), entry=Mock(), refill_checkbox=Mock(),
            diagnostics_checkbox=Mock(), developer_help=Mock(), inspect_button=Mock(),
            start_button=Mock(), stop_button=Mock(),
            text=dict(zip(ui.TEXT_FIELDS, ui.COPY['繁體中文'])),
            state='error', target=None, rounds=SimpleNamespace(get=lambda: '1'),
            completed=0, worker=None, inspect_worker=None, help_dialog=None,
            closing=False, smoke=True, stop_event=SimpleNamespace(is_set=lambda: False),
        )
        ui.PukaPukaApp.refresh(app)
        app.status.configure.assert_called_with(text='發生錯誤', foreground=ui.ERROR_COLOR)
        app.state = 'ready'
        ui.PukaPukaApp.refresh(app)
        app.status.configure.assert_called_with(text='等待開始', foreground=ui.STATUS_COLOR)
