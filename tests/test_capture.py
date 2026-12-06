import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from holodori.capture import CaptureFocusLost, CaptureUnavailable, ClientCapture


RECT = (100, 200, 4, 3)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.reader = ClientCapture(1, target_fps=10)
        self.addCleanup(self.reader.close)
        self.camera = Mock(is_capturing=True, latest_frame_time=time.monotonic())
        self.camera._peek_latest_buffered_frame.return_value = np.zeros((3, 4, 3), dtype=np.uint8)
        rect = patch("holodori.capture.client_rect", return_value=RECT)
        camera = patch("holodori.capture.open_camera", return_value=self.camera)
        self.rect = self.enterContext(rect)
        self.open_camera = self.enterContext(camera)

    def test_static_read_reuses_frame_but_fresh_read_waits(self):
        packet = self.reader.read(timeout=0)
        self.assertEqual(self.reader.read(timeout=0).timestamp, packet.timestamp)
        self.assertIsNone(self.reader.read(after=packet.timestamp, timeout=0))
        self.camera.latest_frame_time += .1
        newer = self.reader.read(after=packet.timestamp, timeout=0)
        self.assertGreater(newer.timestamp, packet.timestamp)
        self.assertEqual(newer.rect, RECT)
        self.open_camera.assert_called_once_with(RECT, 10, False)

    def test_frame_changed_during_copy_is_not_published(self):
        def copy_frame(**kwargs):
            self.camera.latest_frame_time += .1
            return np.zeros((3, 4, 3), dtype=np.uint8)

        self.camera._peek_latest_buffered_frame.side_effect = copy_frame
        self.assertIsNone(self.reader.read(timeout=0))

    def test_focus_loss_drops_previously_valid_frame(self):
        self.assertIsNotNone(self.reader.read(timeout=0))
        self.rect.side_effect = CaptureFocusLost("lost focus")
        with self.assertRaises(CaptureFocusLost):
            self.reader.read(timeout=0)
        self.camera.release.assert_called_once()
        self.rect.side_effect = None
        self.assertIsNone(self.reader.read(timeout=0))
        self.camera.latest_frame_time = time.monotonic()
        self.assertIsNotNone(self.reader.read(timeout=0))

    def test_move_during_copy_drops_frame(self):
        self.rect.side_effect = [RECT, RECT, (101, *RECT[1:])]
        with self.assertRaises(CaptureUnavailable):
            self.reader.read(timeout=0)
        self.camera.release.assert_called_once()

    def test_stop_does_not_open_capture(self):
        with self.assertRaises(InterruptedError):
            self.reader.read(stop_requested=lambda: True)
        self.open_camera.assert_not_called()
