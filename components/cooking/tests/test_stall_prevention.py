from pathlib import Path
import sys
import unittest
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'outputs' / 'kitchen-bot'))
from planner import Planner
from shuffle_state import shuffle_state


def _make_shuffle_canvas(*, gold_rows, blue_rows, cream=True):
    hsv = np.zeros((864, 1536, 3), dtype=np.uint8)
    roi = hsv[710:780, 205:265]
    if gold_rows > 0:
        roi[:gold_rows, :] = (25, 180, 200)
    if blue_rows > 0:
        roi[gold_rows:gold_rows + blue_rows, :] = (110, 150, 200)
    bgr = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    if cream:
        bgr[731:748, 224:247] = (200, 240, 248)
    else:
        bgr[731:748, 224:247] = (80, 80, 80)
    return bgr


class CookingStallPreventionTests(unittest.TestCase):
    def test_order_overlay_click_never_lands_inside_any_tray_slot(self):
        planner = Planner()
        perception = {
            'phase': 'order',
            'overlay': True,
            'complete_overlay': False,
            'counters': [],
            'recipe': [],
            'scale': 1.0,
            'top': 0,
        }
        action = planner.propose(perception)
        self.assertEqual(action['kind'], 'continue')
        x, y = action['x'], action['y']
        for slot in range(7):
            cx = 385 + slot * 128
            in_classifier_roi = (cx - 42 <= x < cx + 42) and (755 <= y < 835)
            in_template_roi = (cx - 50 <= x < cx + 50) and (750 <= y < 842)
            self.assertFalse(in_classifier_roi, f'Click ({x},{y}) inside classifier tray slot {slot}')
            self.assertFalse(in_template_roi, f'Click ({x},{y}) inside template tray slot {slot}')

    def test_shuffle_state_accepts_dimmed_ready_and_rejects_cooldown_and_flash(self):
        dimmed_ready = _make_shuffle_canvas(gold_rows=9, blue_rows=8, cream=True)
        res_dim = shuffle_state(dimmed_ready, 'playing')
        self.assertTrue(res_dim['ready'], res_dim)
        self.assertGreaterEqual(res_dim['blue_fraction'], 0.10)
        self.assertLess(res_dim['blue_fraction'], 0.145)

        normal_ready = _make_shuffle_canvas(gold_rows=9, blue_rows=14, cream=True)
        self.assertTrue(shuffle_state(normal_ready, 'playing')['ready'])

        cooldown = _make_shuffle_canvas(gold_rows=0, blue_rows=16, cream=False)
        self.assertFalse(shuffle_state(cooldown, 'playing')['ready'])

        flash = _make_shuffle_canvas(gold_rows=8, blue_rows=4, cream=True)
        res_flash = shuffle_state(flash, 'playing')
        self.assertFalse(res_flash['ready'], res_flash)


if __name__ == '__main__':
    unittest.main()
