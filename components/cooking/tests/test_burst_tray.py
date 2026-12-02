"""Exercise selection before and after the first confirmed dish."""
from collections import Counter
from pathlib import Path
import sys
import unittest

BOT = Path(__file__).resolve().parents[1] / 'outputs' / 'kitchen-bot'
sys.path.insert(0, str(BOT))
from planner import Planner


RECIPE = ('ham', 'cucumber', 'potato')
FOODS = (*RECIPE, 'milk', 'egg')


def playing(order=1, foods=FOODS, tray=(), remaining=None):
    counts = Counter(tray)
    if remaining is None:
        remaining = [3 - counts[label] for label in RECIPE]
    candidates = [
        {'label': label, 'x': 400 + 80 * i, 'y': 350, 'cx': 400 + 80 * i, 'cy': 350,
         'confidence': .999, 'radius': 22, 'local_classifier': {'label': label, 'score': .999}}
        for i, label in enumerate(foods)
    ]
    return {'phase': 'playing', 'overlay': False, 'order': order, 'scale': 1, 'top': 0,
            'human_point_model': True, 'recipe': [{'label': label, 'score': 1} for label in RECIPE],
            'counters': [{'remaining': count} for count in remaining], 'candidates': candidates,
            'tray': [{'label': label, 'index': i, 'score': 1} for i, label in enumerate(tray)]}


COMPLETE = {'phase': 'dish_complete', 'complete_overlay': True, 'scale': 1, 'top': 0}


class BurstTrayTests(unittest.TestCase):
    def test_default_continues_to_cook_after_completing_a_dish(self):
        planner = Planner()
        self.assertIn(planner.propose(playing())['label'], RECIPE)
        self.assertEqual(planner.propose(COMPLETE)['kind'], 'continue')
        self.assertIn(planner.propose(playing(order=2))['label'], RECIPE)

    def test_armed_round_picks_diverse_foods_until_the_tray_bursts(self):
        planner = Planner(burst_after_dish=True)
        self.assertIn(planner.propose(playing())['label'], RECIPE)
        self.assertEqual(planner.propose(COMPLETE)['kind'], 'continue')
        tray = []
        for _ in range(7):
            pick = planner.propose(playing(order=2, tray=tray))
            self.assertEqual(pick['kind'], 'food', pick)
            self.assertLess(tray.count(pick['label']), 2)
            tray.append(pick['label'])
            planner.commit()
        self.assertGreaterEqual(len(set(tray)), 4)
        self.assertEqual(planner.propose({'phase': 'burst'})['kind'], 'stop')
        fresh_round = Planner(burst_after_dish=True)
        self.assertIn(fresh_round.propose(playing())['label'], RECIPE)

    def test_starting_mid_match_and_zero_counters_do_not_arm_burst(self):
        planner = Planner(burst_after_dish=True)
        self.assertIn(planner.propose(playing(order=2))['label'], RECIPE)
        self.assertEqual(planner.propose(playing(order=2, remaining=(0, 0, 0)))['kind'], 'wait')
        self.assertIn(planner.propose(playing(order=2))['label'], RECIPE)

    def test_missed_overlay_requires_two_readings_of_the_next_order(self):
        planner = Planner(burst_after_dish=True)
        planner.propose(playing())
        self.assertEqual(planner.propose(playing(order=2))['kind'], 'wait')
        self.assertIn(planner.propose(playing())['label'], RECIPE)
        self.assertEqual(planner.propose(playing(order=2))['kind'], 'wait')
        self.assertEqual(planner.propose(playing(order=2, remaining=(None, None, None)))['kind'], 'wait')
        self.assertEqual(planner.propose(playing(order=2))['kind'], 'wait')
        self.assertNotIn(planner.propose(playing(order=2))['label'], RECIPE)

    def test_full_tray_waits_for_different_food_if_only_triples_are_visible(self):
        planner = Planner(burst_after_dish=True)
        planner.propose(playing())
        planner.propose(COMPLETE)
        tray = ('ham', 'ham', 'cucumber', 'cucumber', 'potato', 'potato')
        self.assertEqual(planner.propose(playing(order=2, foods=RECIPE, tray=tray))['kind'], 'wait')
        self.assertEqual(planner.propose(playing(order=2, tray=tray))['label'], 'milk')


if __name__ == '__main__':
    unittest.main()
