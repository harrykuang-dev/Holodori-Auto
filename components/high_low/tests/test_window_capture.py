from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

import auto_bot


class WindowCaptureTests(unittest.TestCase):
    def setUp(self):
        self.rect = (100, 150, 640, 360)
        self.user32 = Mock()
        self.user32.IsWindowVisible.return_value = True
        self.user32.IsIconic.return_value = False
        self.user32.GetForegroundWindow.return_value = 31
        self.enterContext(patch.object(auto_bot, '_user32', self.user32))
        self.enterContext(patch.object(auto_bot, 'bot_running', True))
        self.enterContext(patch.object(auto_bot, '_capture_context', None))
        self.enterContext(patch.object(auto_bot, '_capture_source', None))
        self.enterContext(patch.object(auto_bot, '_capture_after', None))
        self.enterContext(patch.object(auto_bot, '_capture_timestamp', None))
        self.enterContext(patch.object(auto_bot, 'find_game_window', return_value=31))
        self.geometry = self.enterContext(patch.object(
            auto_bot, '_get_client_geometry', return_value=self.rect))
        self.capture = Mock(hwnd=31)
        self.capture.read.return_value = SimpleNamespace(
            image=np.full((360, 640, 3), (18, 75, 122), dtype=np.uint8),
            rect=self.rect,
            timestamp=12.0,
        )
        self.camera = self.enterContext(patch.object(auto_bot, 'ClientCapture', return_value=self.capture))

    def test_capture_waits_while_minimized_and_resumes_after_restore(self):
        self.user32.IsIconic.return_value = True
        self.assertEqual(auto_bot.capture_game_window(), (None, 0, 0))
        self.assertIsNone(auto_bot._capture_context)
        self.camera.assert_not_called()
        self.user32.SetForegroundWindow.assert_not_called()

        self.user32.IsIconic.return_value = False
        frame, left, top = auto_bot.capture_game_window()
        self.assertEqual((left, top), (100, 150))
        self.assertEqual(frame.shape, (1080, 1920, 3))
        self.assertEqual(tuple(frame[0, 0]), (18, 75, 122))
        self.assertEqual(auto_bot._capture_context, (31, self.rect))
        self.camera.assert_called_once_with(31, target_fps=25)

    def test_title_only_window_is_neither_captured_nor_activated(self):
        self.geometry.return_value = (-31991, -31962, 181, 0)
        self.assertEqual(auto_bot.capture_game_window(), (None, 0, 0))
        self.assertFalse(auto_bot._bring_game_to_front(31))
        self.camera.assert_not_called()
        self.user32.SetForegroundWindow.assert_not_called()

    def test_focus_loss_drops_capture_and_requires_new_session(self):
        auto_bot.capture_game_window()
        self.user32.GetForegroundWindow.return_value = 42
        self.assertEqual(auto_bot.capture_game_window(), (None, 0, 0))
        self.assertIsNone(auto_bot._capture_context)
        self.capture.close.assert_called_once_with()
        self.user32.SetForegroundWindow.assert_not_called()

        self.user32.GetForegroundWindow.return_value = 31
        auto_bot.capture_game_window()
        self.assertEqual(self.camera.call_count, 2)

    def test_waits_for_frame_after_last_click(self):
        auto_bot.capture_game_window()
        with patch.object(auto_bot.win32api, 'GetCursorPos', side_effect=[(15, 15), (420, 330)]), \
                patch.object(auto_bot.random, 'randint', return_value=0), \
                patch('holodori.windows.win32gui.WindowFromPoint', return_value=4321), \
                patch('holodori.windows.win32gui.GetAncestor', return_value=31), \
                patch.object(auto_bot, 'move_cursor'), patch.object(auto_bot, 'mouse_button'), \
                patch.object(auto_bot.time, 'sleep'), patch.object(auto_bot.time, 'monotonic', return_value=17.0):
            self.assertTrue(auto_bot.safe_click(960, 540, 100, 150))

        self.capture.read.return_value = None
        self.assertEqual(auto_bot.capture_game_window(), (None, 0, 0))
        self.assertEqual(self.capture.read.call_args.kwargs['after'], 17.0)
        self.camera.assert_called_once()
        self.assertIsNone(auto_bot._capture_context)

    def test_flip_tracking_requires_new_frame_without_blocking(self):
        auto_bot.capture_game_window()
        self.capture.read.return_value = None
        self.assertEqual(auto_bot.capture_game_window(fresh=True), (None, 0, 0))
        self.assertEqual(self.capture.read.call_args.kwargs['after'], 12.0)
        self.assertEqual(self.capture.read.call_args.kwargs['timeout'], 0)

    def test_window_move_between_observation_and_press_cancels_click(self):
        auto_bot.capture_game_window()
        with patch.object(auto_bot.win32api, 'GetCursorPos', side_effect=[(15, 15), (420, 330)]), \
                patch.object(auto_bot.random, 'randint', return_value=0), \
                patch.object(auto_bot, 'move_cursor'), patch.object(auto_bot, 'mouse_button') as click, \
                patch.object(auto_bot.time, 'sleep', side_effect=lambda _: self.geometry.configure_mock(
                    return_value=(101, 150, 640, 360))):
            self.assertFalse(auto_bot.safe_click(960, 540, 100, 150))
        click.assert_not_called()
