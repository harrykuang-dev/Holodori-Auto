"""Check screen and turn detection using graphics with no labels."""

from importlib import import_module
from itertools import count
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import cv2
import numpy as np


COMPONENT = Path(__file__).resolve().parents[1] / 'components' / 'puka_puka'
with patch.object(sys, 'path', [str(COMPONENT), *sys.path]):
    pilot = import_module('pilot')
    stages = import_module('stages')
    vision = import_module('vision')


class PukaScreenTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((915, 1626, 3), dtype=np.uint8)

    def test_lobby_uses_globe_and_stamina_icon(self):
        self.frame[795:832, 73:127] = (240, 172, 54)
        self.frame[799:814, 80:120] = 255
        self.frame[755:775, 1365:1384] = (152, 222, 104)
        self.frame[805:854, 1280:1525] = (235, 174, 53)
        self.assertEqual(stages.classify_screen(self.frame), 'hub')
        self.frame[755:775, 1365:1384] = 0
        self.assertIsNone(stages.classify_screen(self.frame))

    def test_stage_menu_uses_only_the_ready_center_card(self):
        self.frame[29:72, 46:106] = 245
        self.frame[47:95, 1517:1597] = 245
        self.frame[441:473, 1562:1576] = 245
        for x in (298, 1326):
            self.frame[247:334, x-160:x-112] = (244, 237, 214)
            self.frame[721:755, x-105:x+104] = (235, 174, 53)
        self.frame[247:334, 652:700] = (191, 164, 150)
        self.assertEqual(stages.classify_screen(self.frame), 'level_menu')

        self.frame[247:334, 652:700] = (244, 237, 214)
        self.frame[721:755, 707:916] = (235, 174, 53)
        for badge in ((122, 220, 75), (245, 148, 132)):
            self.frame[189:204, 740:757] = badge
            self.assertEqual(stages.classify_screen(self.frame), 'stage_start')

        for x in (686, 812, 938):
            cv2.circle(self.frame, (x, 548), 27, (245, 245, 245), 9)
            cv2.circle(self.frame, (x, 548), 13, (245, 245, 245), -1)
        self.assertEqual(stages.classify_screen(self.frame), 'level_menu')
        self.frame[513:584, 651:973] = 0
        self.frame[134:173, 736:888] = (241, 73, 42)
        self.frame[150:168, 752:872] = (44, 227, 249)
        self.assertEqual(stages.classify_screen(self.frame), 'level_menu')
        # Cleared center card is replayable ONLY when the next card on the right is already unlocked (bright),
        # never when the right card is locked/dimmed waiting to auto-unlock and slide right on first clear.
        self.assertTrue(stages.replay_card_ready(self.frame))
        self.frame[247:334, 1326-160:1326-112] = (191, 164, 150)
        self.frame[721:755, 1326-105:1326+104] = (160, 140, 110)
        self.assertFalse(stages.replay_card_ready(self.frame))

    def test_event_next_uses_shared_settlement_controls(self):
        self.frame[29:72, 46:106] = 245
        self.frame[805:854, 1280:1525] = (235, 174, 53)
        self.assertIsNone(stages.classify_screen(self.frame))
        self.frame[788:792, 1265:1480] = 245
        self.frame[868:875, 1265:1480] = 245
        self.assertEqual(stages.classify_screen(self.frame), 'result')

        self.frame[41:100, 1515:1595] = 245
        self.assertNotEqual(stages.classify_screen(self.frame), 'event_next')
        check = np.array([(1365, 825), (1371, 833), (1385, 819)], dtype=np.int32)
        cv2.polylines(self.frame, [check], False, (245, 245, 245), 3)
        self.assertNotEqual(stages.classify_screen(self.frame), 'event_next')
        self.frame[805:854, 1280:1525] = (235, 174, 53)
        arrow = np.array([(1313, 827), (1324, 827), (1324, 821), (1337, 831),
                          (1324, 841), (1324, 835), (1313, 835)], dtype=np.int32)
        cv2.fillPoly(self.frame, [arrow], (245, 245, 245))
        for artwork in ((20, 35, 91), (220, 37, 144)):
            self.frame[224:714, 170:775] = artwork
            self.frame[300:639, 793:1502] = artwork
            self.assertEqual(stages.classify_screen(self.frame), 'event_next')
        self.frame[805:854, 1280:1525] = 130
        self.assertIsNone(stages.classify_screen(self.frame))

    def test_result_confirmation_uses_the_checkmark_regardless_of_reward_card(self):
        self.frame[29:72, 46:106] = 245
        self.frame[805:854, 1280:1525] = (235, 174, 53)
        self.frame[788:792, 1265:1480] = 245
        self.frame[868:875, 1265:1480] = 245
        self.frame[395:425, 1060:1495] = 245
        self.frame[440:550, 1430:1495] = 245
        self.assertEqual(stages.classify_screen(self.frame), 'result')
        check = np.array([(1320, 826), (1326, 832), (1340, 818)], dtype=np.int32)
        cv2.polylines(self.frame, [check], False, (245, 245, 245), 3)
        self.assertEqual(stages.classify_screen(self.frame), 'result_ok')
        # Also verify slightly lower-left-tail checkmarks (e.g. English "✓ OK!" at lower/scaled window sizes).
        self.frame[808:852, 1230:1470] = (235, 174, 53)
        low_arm_check = np.array([(1327, 832), (1333, 837), (1345, 822)], dtype=np.int32)
        cv2.polylines(self.frame, [low_arm_check], False, (245, 245, 245), 2)
        self.assertEqual(stages.classify_screen(self.frame), 'result_ok')
        for fill in (0, 255, (70, 131, 225)):
            self.frame[297:639, 793:1502] = fill
            self.assertEqual(stages.classify_screen(self.frame), 'result_ok')
        self.frame[788:792, 1265:1480] = 0
        self.assertIsNone(stages.classify_screen(self.frame))

    def test_refill_requires_the_item_dialog_and_default_quantity(self):
        self.frame[143:193, 931:1045] = 245
        self.frame[700:757, 930:1085] = (250, 150, 40)
        self.frame[304:389, 1337:1400] = (138, 200, 100)
        self.frame[304:379, 1028:1119] = (240, 168, 50)
        self.frame[575:598, 1100:1124] = 245
        self.frame[816:856, 992:1170] = 245
        self.frame[816:856, 1258:1475] = (240, 168, 50)
        self.assertEqual(stages.classify_screen(self.frame), 'refill')

        self.frame[575:598, 1100:1124] = (230, 224, 201)
        self.assertEqual(stages.classify_screen(self.frame), 'refill_panel')
        self.frame[575:598, 1100:1124] = 245
        self.frame[816:856, 1258:1475] = 175
        self.assertEqual(stages.classify_screen(self.frame), 'refill_panel')
        self.frame[304:379, 1028:1119] = 245
        self.assertNotIn(stages.classify_screen(self.frame), stages.REFILL_STATES)

    def test_challenge_requires_both_cards_and_reads_the_cost_color(self):
        self.frame[305:680, 478:776] = (152, 45, 250)
        self.frame[400:482, 583:668] = 250
        self.frame[305:680, 844:1150] = (250, 192, 46)
        self.frame[320:660, 867:1137] = 250
        self.frame[402:473, 960:1032] = (250, 192, 46)
        self.assertIsNone(stages.classify_screen(self.frame))

        for color, expected in ((250, 'challenge_continue'), ((40, 44, 248), 'challenge_low_energy')):
            with self.subTest(expected=expected):
                self.frame[275:295, 639:671] = color
                self.assertEqual(stages.classify_screen(self.frame), expected)
        self.frame[:, 844:1150] = 0
        self.assertIsNone(stages.classify_screen(self.frame))

    def test_board_uses_move_diagram_color(self):
        self.frame[112:319, 37:52] = 231
        self.frame[112:319, 218:234] = 231
        self.frame[56:82, 1245:1275] = (220, 162, 36)
        self.frame[53:87, 1442:1469] = 215
        self.frame[113:136, 193:216] = (229, 134, 46)
        self.assertTrue(vision.is_ready(self.frame))
        self.frame[113:136, 193:216] = (55, 168, 241)
        self.assertFalse(vision.is_ready(self.frame))

    def test_boards_wait_for_the_warning_to_clear_before_reading_hats(self):
        for rows in (3, 4):
            with self.subTest(rows=rows):
                self.frame[88:116, 510:675] = (118, 68, 66)
                self.frame[88:116, 1000:1135] = (118, 68, 66)
                with self.assertRaisesRegex(vision.VisionError, '提示移開'):
                    tuple(vision.observe_board(self.frame, rows=rows))
                self.frame[88:116, 1000:1135] = 0
                self.assertEqual(len(tuple(vision.observe_board(self.frame, rows=rows))), rows * 4)

    def test_reserve_detection_ignores_background_between_icons(self):
        self.frame[806:819, 1229:1312] = (222, 70, 60)
        self.frame[821:855, 1296:1380] = (222, 70, 60)
        self.frame[807:855, 1415:1515] = (220, 60, 208)
        self.assertEqual(vision.hand_read(self.frame, vision.ORANGE),
                         [(1465, 847, vision.DOLPHIN), (1338, 847, vision.WHALE)])

    def test_reserve_detection_covers_all_slots_in_display_order(self):
        for side, first in ((vision.BLUE, 210), (vision.ORANGE, 1465)):
            with self.subTest(side=side):
                self.frame[:] = 0
                entries = []
                for slot in range(6):
                    x = first + side * slot * 127
                    self.frame[810:855, x-45:x+45] = (70, 210, 65)
                    entries.append((x, 847, vision.TURTLE))
                self.assertEqual(vision.hand_read(self.frame, side), entries)

    def test_reward_layout_requires_the_turquoise_band(self):
        self.frame[328:380, 100:1510] = (226, 217, 109)
        self.assertEqual(stages.classify_screen(self.frame), 'reward')
        self.frame[328:380, 100:800] = 0
        self.assertIsNone(stages.classify_screen(self.frame))



class PukaEntryTests(unittest.TestCase):
    def setUp(self):
        time_ticks = count(step=.2)
        self.enterContext(patch.object(pilot, 'time', SimpleNamespace(monotonic=lambda: next(time_ticks),
                                                                      sleep=lambda _: None)))
        self.enterContext(patch.object(pilot, 'classify_screen', side_effect=lambda scene: scene))
        self.enterContext(patch.object(pilot, 'read_position', return_value='ready position'))

    def game(self, first_scene, *after_click):
        scenes = iter(after_click)
        game = SimpleNamespace(scene=first_scene)
        game.capture = lambda: game.scene
        game.click = Mock(side_effect=lambda *_: setattr(game, 'scene', next(scenes)))
        return game

    def test_start_on_event_page_passes_through_remaining_rewards(self):
        game = self.game('event_next', 'reward', 'stage_start', 'board')
        self.assertEqual(pilot.prepare(game, Mock()), ('board', 'ready position'))
        self.assertEqual(game.click.call_args_list, [call(*stages.CLICK[state])
            for state in ('event_next', 'reward', 'stage_start')])

    def test_start_on_tutorial_can_still_enter_a_stage(self):
        game = self.game('tutorial', 'stage_start', 'board')
        self.assertEqual(pilot.prepare(game, Mock()), ('board', 'ready position'))
        self.assertEqual(game.click.call_args_list,
                         [call(*stages.CLICK['tutorial']), call(*stages.CLICK['stage_start'])])

    def test_start_can_resume_any_result_page(self):
        for result in sorted(stages.RESULT_STATES):
            with self.subTest(result=result):
                game = self.game(result, 'challenge_continue')
                notify = Mock()
                events = Mock()
                events.attach_mock(notify, 'notify')
                events.attach_mock(game.click, 'click')

                pilot.run(game, 1, notify)

                self.assertEqual(game.click.call_args_list, [call(*stages.CLICK[result])])
                self.assertLess(events.mock_calls.index(call.notify('completed', 1, 1)),
                                events.mock_calls.index(call.click(*stages.CLICK[result])))
                self.assertEqual(notify.call_args_list.count(call('completed', 1, 1)), 1)

    def test_results_count_once_even_with_multiple_settlement_pages(self):
        game = self.game('board', 'result_ok', 'event_next', 'reward',
                         'challenge_continue', 'board', 'challenge_continue')
        notify = Mock()
        events = Mock()
        events.attach_mock(notify, 'notify')
        events.attach_mock(game.click, 'click')
        results = iter(('result', 'result_ok'))

        def finish_round(*_):
            game.scene = next(results)
            return game.scene

        with patch.object(pilot, 'play_match', side_effect=finish_round) as play:
            pilot.run(game, 2, notify)

        self.assertEqual(play.call_count, 2)
        self.assertEqual([event for event in notify.call_args_list if event.args[0] == 'completed'],
                         [call('completed', 1, 2), call('completed', 2, 2)])
        self.assertLess(events.mock_calls.index(call.notify('completed', 1, 2)),
                        events.mock_calls.index(call.click(*stages.CLICK['result'])))
        self.assertEqual(game.click.call_args_list.count(call(*stages.CLICK['challenge_continue'])), 1)

    def test_stopping_during_settlement_keeps_the_completed_round(self):
        game = self.game('result')
        game.click.side_effect = InterruptedError
        notify = Mock()
        with self.assertRaises(InterruptedError):
            pilot.run(game, 1, notify)
        notify.assert_any_call('completed', 1, 1)

    def test_waits_for_the_game_to_center_the_next_stage(self):
        frames = iter(('level_menu', 'stage_start', 'level_menu', *('stage_start',) * 5))
        game = self.game('level_menu', 'board')

        def capture():
            if game.scene == 'board':
                return 'board'
            self.assertFalse(game.click.called)
            return next(frames)

        game.capture = capture
        self.assertEqual(pilot.prepare(game, Mock()), ('board', 'ready position'))
        game.click.assert_called_once_with(812, 737)

    def test_prepare_replays_cleared_stage_only_when_next_card_is_already_unlocked(self):
        game = self.game('level_menu', 'board')
        with patch.object(pilot, 'replay_card_ready', return_value=True):
            self.assertEqual(pilot.prepare(game, Mock()), ('board', 'ready position'))
        game.click.assert_called_once_with(812, 737)

    def test_refill_is_off_by_default(self):
        game = self.game('refill')
        with self.assertRaisesRegex(pilot.StopPlay, '能量不足'):
            pilot.prepare(game, Mock())
        game.click.assert_not_called()

    def test_refill_retries_the_original_stage(self):
        game = self.game('stage_start', 'refill', 'stage_start', 'board')
        self.assertEqual(pilot.prepare(game, Mock(), auto_refill=True), ('board', 'ready position'))
        stage = call(*stages.CLICK['stage_start'])
        self.assertEqual(game.click.call_args_list, [stage, call(*stages.CLICK['refill']), stage])

    def test_unavailable_or_repeated_refill_stops(self):
        unavailable = self.game('refill_panel')
        with self.assertRaisesRegex(pilot.StopPlay, '一瓶道具'):
            pilot.prepare(unavailable, Mock(), auto_refill=True)
        unavailable.click.assert_not_called()

        repeated = self.game('stage_start', 'refill', 'stage_start', 'refill')
        with self.assertRaisesRegex(pilot.StopPlay, '補充後仍然需要能量'):
            pilot.prepare(repeated, Mock(), auto_refill=True)
        self.assertEqual(repeated.click.call_args_list.count(call(*stages.CLICK['refill'])), 1)

    def test_challenge_continues_without_refilling_when_energy_is_sufficient(self):
        game = self.game('challenge_continue', 'board')
        self.assertEqual(pilot.prepare(game, Mock()), ('board', 'ready position'))
        game.click.assert_called_once_with(*stages.CLICK['challenge_continue'])

    def test_challenge_low_energy_requires_enabling_refills(self):
        game = self.game('challenge_low_energy')
        with self.assertRaisesRegex(pilot.StopPlay, '能量不足'):
            pilot.prepare(game, Mock())
        game.click.assert_not_called()

    def test_challenge_refills_once_and_retries_the_same_card(self):
        game = self.game('challenge_low_energy', 'refill', 'challenge_continue', 'board')
        self.assertEqual(pilot.prepare(game, Mock(), auto_refill=True), ('board', 'ready position'))
        play = call(*stages.CLICK['challenge_continue'])
        self.assertEqual(game.click.call_args_list, [play, call(*stages.CLICK['refill']), play])

    def test_challenge_stops_if_still_low_after_refilling(self):
        game = self.game('challenge_low_energy', 'refill', 'challenge_low_energy')
        with self.assertRaises(pilot.StopPlay):
            pilot.prepare(game, Mock(), auto_refill=True)
        self.assertEqual(game.click.call_args_list, [call(*stages.CLICK['challenge_continue']),
                                                    call(*stages.CLICK['refill'])])


class PukaSettlementTests(unittest.TestCase):
    def test_event_and_rewards_are_acknowledged_once_before_next_round(self):
        game = Mock()
        states = iter(('result_ok', 'event_next', 'reward', 'stage_start'))
        waits = []

        def wait(_game, allowed, **kwargs):
            state = next(states)
            self.assertIn(state, allowed)
            waits.append(set(allowed))
            return state

        with patch.object(pilot, 'wait_menu', side_effect=wait):
            pilot.settle(game, 'result', Mock())

        self.assertEqual(game.click.call_args_list, [call(*stages.CLICK[state])
            for state in ('result', 'result_ok', 'event_next', 'reward')])
        self.assertNotIn('event_next', waits[2])
        self.assertNotIn('reward', waits[3])

    def test_a_draw_or_loss_can_finish_without_a_proven_win(self):
        game = Mock()
        with patch.object(pilot, 'wait_menu', return_value='stage_start'):
            pilot.settle(game, 'result_ok', Mock())
        game.click.assert_called_once_with(*stages.CLICK['result_ok'])

    def test_ok_remains_available_after_event_settlement(self):
        game = Mock()
        states = iter(('event_next', 'result_ok', 'challenge_continue'))

        def wait(_game, allowed, **kwargs):
            state = next(states)
            self.assertIn(state, allowed)
            if state == 'challenge_continue':
                self.assertNotIn('result_ok', allowed)
            return state

        with patch.object(pilot, 'wait_menu', side_effect=wait):
            pilot.settle(game, 'result', Mock())
        self.assertEqual(game.click.call_args_list, [call(*stages.CLICK[state])
            for state in ('result', 'event_next', 'result_ok')])

    def test_challenge_leaves_the_continue_card_unclicked_at_the_round_limit(self):
        for card in ('challenge_continue', 'challenge_low_energy'):
            with self.subTest(card=card):
                game, notify = Mock(), Mock()
                waits = []

                def wait(_game, allowed, **kwargs):
                    waits.append(allowed)
                    self.assertIn(card, allowed)
                    return card

                with patch.object(pilot, 'prepare', return_value=(None, 'ready board')) as prepare, \
                        patch.object(pilot, 'play_match', return_value='event_next'), \
                        patch.object(pilot, 'wait_menu', side_effect=wait):
                    pilot.run(game, 1, notify, auto_refill=True)
                self.assertEqual(len(waits), 1)
                prepare.assert_called_once_with(game, notify, auto_refill=True)
                game.click.assert_called_once_with(*stages.CLICK['event_next'])
                self.assertEqual(notify.call_args_list, [call('completed', 1, 1), call('waiting_result')])


class PukaTrackingTests(unittest.TestCase):
    def test_four_row_search_has_a_15_second_budget(self):
        solver = import_module('solver')
        board = (0, 1, 0, 0, 0, 2, 0, -1, 0, 0, 0, -4)
        move = solver.Move(1, 2)
        for position, budget in ((solver.Position(board), 4.),
                                 (solver.Position(board + (0,) * 4), 15.)):
            with (self.subTest(rows=position.rows),
                  patch.object(pilot, 'recommend', return_value=(1, 1, [move], 'proof')) as search):
                self.assertEqual(pilot.choose(position, [], Mock()), move)
                search.assert_called_once_with(position, [], seconds=budget, online=False)

    def test_post_click_reserve_mismatch_rereads_and_continues_the_match(self):
        solver = import_module('solver')
        board = (0, 1, 0, 0, 0, 0, 0, -4, 0, 0, -4, -1)
        prior = solver.Position(board, (2,), (2, 3))
        actual = solver.Position(board, (2, 3), (2, 3))
        submitted = solver.Move(1, 5)
        after = actual.next(submitted)
        reply = after.next(solver.Move(-solver.DOLPHIN, 3))
        next_move = solver.Move(5, 2)
        game = SimpleNamespace(seconds=0., submitted_at=None, selection=False, finished=False)
        clock = SimpleNamespace(monotonic=lambda: game.seconds,
                                sleep=lambda seconds: setattr(game, 'seconds', game.seconds + seconds))

        def capture():
            if game.finished:
                return 'result_ok'
            if game.selection:
                return 'selected'
            if game.submitted_at is None:
                return 'initial'
            elapsed = game.seconds - game.submitted_at
            if elapsed < 2.:
                return 'opponent turn'
            if elapsed < 8.:
                return 'old board'
            if elapsed < 10.:
                return 'after our move'
            return 'opponent reply'

        positions = {'initial': prior, 'old board': actual, 'after our move': after, 'opponent reply': reply}
        clicks = []
        sample_times = []

        def scene(frame):
            if frame in positions:
                return 'board'
            return 'result_ok' if frame == 'result_ok' else None

        def hands(frame):
            pos = positions[frame]
            if frame == 'old board' and round((game.seconds - game.submitted_at) / .14) % 2:
                return prior.blue, pos.orange
            return pos.blue, pos.orange

        def observe(frame, *, rows, timestamp):
            self.assertEqual(rows, actual.rows)
            sample_times.append(timestamp - game.submitted_at)
            pos = positions[frame]
            return vision.PositionSample(timestamp, tuple(piece or None for piece in pos.board),
                                         tuple(piece == 0 for piece in pos.board), pos.blue, pos.orange)

        def click(x, y):
            clicks.append((x, y))
            if game.selection:
                game.selection = False
                if game.submitted_at is None:
                    game.submitted_at = game.seconds
                else:
                    game.finished = True
            else:
                if game.submitted_at is not None:
                    self.assertEqual(capture(), 'opponent reply')
                game.selection = True

        def observe_probs(frame, *, rows=None, require_ready=False):
            board = positions[frame].board
            probs = np.full((len(board), 11), 1e-4, dtype=np.float32)
            for idx, piece in enumerate(board):
                probs[idx, piece + 5] = 0.999
            return probs, len(board) // 4, 1.0

        game.capture = capture
        game.click = click
        with (patch.object(pilot, 'time', clock),
              patch.object(pilot, 'is_ready', side_effect=positions.__contains__),
              patch.object(pilot, 'classify_screen', side_effect=scene),
              patch.object(pilot, 'read_position', side_effect=lambda frame, **_: positions[frame]),
              patch.object(pilot, 'hand_inventory', side_effect=hands),
              patch.object(vision, 'observe_board_probabilities', side_effect=observe_probs),
              patch.object(pilot, 'selection_ready', side_effect=lambda frame, *_: frame == 'selected'),
              patch.object(pilot, 'observe_position', side_effect=observe),
              patch.object(pilot, 'choose', side_effect=[submitted, next_move]) as choose):
            self.assertEqual(pilot.play_match(game, 'initial', prior, Mock()), 'result_ok')

        self.assertGreaterEqual(sample_times[0], 6.)
        self.assertLess(sample_times[0], 6.3)
        self.assertEqual([invocation.args[0] for invocation in choose.call_args_list], [prior, reply])
        self.assertEqual(clicks, [vision.point(1), vision.point(5, selected=True),
                                 vision.point(5), vision.point(2, selected=True)])

    def test_post_click_unmatched_board_rereads_even_with_matching_reserves(self):
        solver = import_module('solver')
        prior = solver.Position((1, 4, 0, 0, 0, 0, 4, -3, 0, 2, -1, 0), (3,))
        actual = solver.Position((*prior.board[:8], -2, *prior.board[9:]), prior.blue)
        submitted = solver.Move(-solver.DOLPHIN, 5)
        reply = actual.next(submitted).next(solver.Move(8, 5))
        next_move = solver.Move(0, 4)
        game = SimpleNamespace(seconds=0., clicks=[])
        clock = SimpleNamespace(monotonic=lambda: game.seconds,
                                sleep=lambda seconds: setattr(game, 'seconds', game.seconds + seconds))
        game.click = lambda x, y: game.clicks.append((x, y))

        def capture():
            if len(game.clicks) == 2:
                return 'result_ok'
            return 'opponent turn' if game.seconds < 2. else 'board'

        def observe(_frame, *, rows, timestamp):
            self.assertEqual(rows, prior.rows)
            self.assertGreaterEqual(timestamp, 6.)
            return vision.PositionSample(timestamp, tuple(piece or None for piece in reply.board),
                                         tuple(piece == 0 for piece in reply.board), reply.blue, reply.orange)

        reply_probs = np.full((len(reply.board), 11), 1e-4, dtype=np.float32)
        for idx, piece in enumerate(reply.board):
            reply_probs[idx, piece + 5] = 0.999

        game.capture = capture
        notify = Mock()
        with (patch.object(pilot, 'time', clock),
              patch.object(pilot, 'classify_screen', side_effect=lambda scene: scene),
              patch.object(pilot, 'is_ready', side_effect=lambda scene: scene == 'board'),
              patch.object(pilot, 'hand_inventory', return_value=(reply.blue, reply.orange)),
              patch.object(vision, 'observe_board_probabilities', return_value=(reply_probs, reply.rows, 1.0)),
              patch.object(pilot, 'observe_position', side_effect=observe),
              patch.object(pilot, 'select_move'),
              patch.object(pilot, 'choose', side_effect=[submitted, next_move]) as choose):
            self.assertEqual(pilot.play_match(game, None, prior, notify), 'result_ok')

        self.assertEqual([invocation.args[0] for invocation in choose.call_args_list], [prior, reply])
        self.assertEqual(game.clicks, [vision.point(5, selected=True), vision.point(4, selected=True)])
        notify.assert_called_once_with('waiting_board')

    def test_recovery_counts_separated_votes_and_requires_clear_empty_rafts(self):
        solver = import_module('solver')
        board = (1, 4, 0, 0, 0, 0, 4, -3, -2, 2, -1, 0)
        for votes, blanks, result in (
                ((-2, None, None, -2, None, None, -2, None), (), -2),
                ((-2, None, 2, -2, None, 2, -2, None), (), None),
                ((-2, -2, -2, None, None, None, None, None), (), None),
                ((None,) * 8, range(8), 0),
                ((None,) * 8, range(7), None)):
            with self.subTest(votes=votes, blanks=blanks):
                window = pilot.BoardWindow(3)
                clock = SimpleNamespace(monotonic=Mock())

                def observe(index, *, rows, timestamp):
                    pieces = tuple(piece or None for piece in board)
                    empty = tuple(index in blanks if square == 8 else piece == 0
                                  for square, piece in enumerate(board))
                    return vision.PositionSample(timestamp, (*pieces[:8], votes[index], *pieces[9:]),
                                                 empty, (3,), ())

                with (patch.object(pilot, 'time', clock),
                      patch.object(pilot, 'is_ready', return_value=True),
                      patch.object(pilot, 'observe_position', side_effect=observe)):
                    for index in range(7):
                        clock.monotonic.return_value = index * .15
                        with self.assertRaises(vision.VisionError):
                            window(index)
                    clock.monotonic.return_value = 1.05
                    if result is None:
                        with self.assertRaises(vision.VisionError):
                            window(7)
                    else:
                        self.assertEqual(window(7), solver.Position((*board[:8], result, *board[9:]), (3,)))

    def test_recovery_does_not_vote_multiple_times_from_one_dxgi_frame(self):
        window = pilot.BoardWindow(3)
        sample = vision.PositionSample(1.0, (None,) * 12, (True,) * 12, (), ())
        with (patch.object(pilot, 'is_ready', return_value=True),
              patch.object(pilot, 'observe_position', return_value=sample) as observe):
            with self.assertRaises(vision.VisionError):
                window(None, timestamp=1.0)
            for _ in range(8):
                with self.assertRaises(pilot.NoFreshBoardSample):
                    window(None, timestamp=1.0)
            observe.assert_called_once()
            self.assertEqual(len(window.samples), 1)

    def test_failed_preclick_check_rereads_the_same_turn_and_chooses_again(self):
        solver = import_module('solver')
        real = solver.Position((1, 4, 0, 0, 0, 0, 4, -3, -2, 2, -1, 0), (3,))
        missed = solver.Position((*real.board[:8], 0, *real.board[9:]), real.blue)
        correct_move = solver.Move(0, 4)
        game = SimpleNamespace(scene='board', seconds=0.)
        clock = SimpleNamespace(monotonic=lambda: game.seconds,
                                sleep=lambda seconds: setattr(game, 'seconds', game.seconds + seconds))
        game.capture = lambda: game.scene
        clicks = []

        def click(x, y):
            clicks.append((x, y))
            game.scene = 'selected' if len(clicks) == 1 else 'result_ok'

        def observe(_frame, *, rows, timestamp):
            self.assertEqual(rows, 3)
            self.assertGreaterEqual(timestamp, 4.)
            pieces = tuple(piece or None for piece in real.board)
            if round(timestamp / .14) % 2:
                pieces = (*pieces[:8], None, *pieces[9:])
            return vision.PositionSample(timestamp, pieces, tuple(piece == 0 for piece in real.board),
                                         real.blue, real.orange)

        def choose(pos, *_):
            return solver.Move(-solver.DOLPHIN, 5) if pos == missed else correct_move

        game.click = click
        with (patch.object(pilot, 'time', clock),
              patch.object(pilot, 'read_position', return_value=real),
              patch.object(pilot, 'observe_position', side_effect=observe, create=True) as recovered,
              patch.object(pilot, 'is_ready', side_effect=lambda frame: frame == 'board'),
              patch.object(pilot, 'classify_screen', side_effect=lambda frame: frame),
              patch.object(pilot, 'selection_ready', side_effect=lambda frame, *_: frame == 'selected'),
              patch.object(pilot, 'choose', side_effect=choose) as selected):
            self.assertEqual(pilot.play_match(game, 'board', missed, Mock()), 'result_ok')
        self.assertGreaterEqual(recovered.call_count, 8)
        self.assertEqual([call.args[0] for call in selected.call_args_list], [missed, real])
        self.assertEqual(clicks, [vision.point(0), vision.point(4, selected=True)])

    def test_selection_rechecks_a_transient_board_mismatch_before_clicking(self):
        solver = import_module('solver')
        move = solver.Move(2, 5)
        ticks = count(step=.2)
        clock = SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None)
        game = SimpleNamespace(capture=Mock(side_effect=['initial', 'different',
                                                        'initial', 'initial', 'selected', 'selected']))

        def click(*_):
            self.assertEqual(game.capture.call_count, 4)

        game.click = Mock(side_effect=click)
        with (patch.object(pilot, 'time', clock),
              patch.object(pilot, 'source_point', return_value=(10, 10)),
              patch.object(pilot, 'selection_ready', side_effect=lambda frame, *_: frame == 'selected')):
            pilot.select_move(game, 'initial', move, lambda frame: frame)
        game.click.assert_called_once_with(10, 10)

    def test_selection_retries_only_on_the_same_board(self):
        solver = import_module('solver')
        move = solver.Move(2, 5)
        for changed in (False, True):
            with self.subTest(changed=changed):
                ticks = count(step=.2)
                clock = SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None)
                game = SimpleNamespace(scene='initial')
                game.capture = lambda: game.scene

                def click(*_):
                    if game.click.call_count == 1:
                        if changed:
                            game.scene = 'different'
                    else:
                        game.scene = 'selected'

                game.click = Mock(side_effect=click)
                with (patch.object(pilot, 'time', clock),
                      patch.object(pilot, 'source_point', return_value=(10, 10)),
                      patch.object(pilot, 'selection_ready', side_effect=lambda frame, *_: frame == 'selected')):
                    if changed:
                        with self.assertRaises(pilot.StopPlay) as stopped:
                            pilot.select_move(game, 'initial', move, lambda frame: frame)
                        self.assertNotIsInstance(stopped.exception, pilot.PreClickCheckFailed)
                    else:
                        pilot.select_move(game, 'initial', move, lambda frame: frame)
                self.assertEqual(game.click.call_count, 1 if changed else 2)

    def test_next_move_revalidates_with_the_confirmed_reply(self):
        solver = import_module('solver')
        prior = solver.from_table_code('S/R-g/-cl/--E/-GL/E')
        deploy = solver.Move(-solver.WHALE, 2)
        expected = prior.next(deploy).next(solver.Move(6, 5))
        next_move = solver.Move(2, 5)
        virtual_time = count(step=.2)
        clock = SimpleNamespace(monotonic=lambda: next(virtual_time), sleep=lambda _: None)
        game = SimpleNamespace(scene='initial')
        game.capture = lambda: game.scene

        class NextSelection(Exception):
            pass

        def click(*_):
            if game.scene == 'reply':
                raise NextSelection
            game.scene = 'selection' if game.scene == 'initial' else 'reply'

        def read_position(frame, *, rows):
            if frame == 'initial':
                self.assertEqual(rows, prior.rows)
                return prior
            raise vision.VisionError('key raft obscured')

        game.click = click
        with (patch.object(pilot, 'time', clock),
              patch.object(pilot, 'read_position', side_effect=read_position),
              patch.object(pilot, 'observe_position', create=True) as recovered,
              patch.object(pilot, 'next_player_position', return_value=expected),
              patch.object(pilot, 'classify_screen', return_value='board'),
              patch.object(pilot, 'selection_ready', side_effect=lambda frame, *_: frame == 'selection'),
              patch.object(pilot, 'source_point', return_value=(10, 10)),
              patch.object(pilot, 'choose', side_effect=[deploy, next_move])):
            with self.assertRaises(NextSelection):
                pilot.play_match(game, 'initial', prior, Mock())
        recovered.assert_not_called()

    def test_waiting_for_opponent_clears_mismatch_timer_during_promotion(self):
        solver = import_module('solver')
        prior = solver.Position((1, 0, 4, 0,  0, 0, 0, -1,  0, 0, 0, 0))
        submitted = solver.Move(2, 3)  # Turtle promotes to Gold
        after = prior.next(submitted)
        reply = after.next(solver.Move(7, 6))
        next_move = solver.Move(3, 6)
        game = SimpleNamespace(seconds=0., clicks=[])
        clock = SimpleNamespace(monotonic=lambda: game.seconds,
                                sleep=lambda s: setattr(game, 'seconds', game.seconds + s))
        game.click = lambda x, y: game.clicks.append((x, y))

        def capture():
            if len(game.clicks) == 2:
                return 'result_ok'
            # Brief 1-frame mismatch at 0.2s, then 5.0s of clean "after" (promotion animation), then opponent reply!
            if game.seconds < 0.3:
                return 'transient_mismatch'
            if game.seconds < 5.3:
                return 'after_move'
            return 'opponent_reply'

        def fake_next(frame, _pos, _move, **_kw):
            if frame == 'transient_mismatch':
                raise vision.ReplyTrackingMismatch('sparkle')
            if frame == 'after_move':
                raise pilot.WaitingForOpponent('等待對方完成落子')
            return reply

        game.capture = capture
        notify = Mock()
        with (patch.object(pilot, 'time', clock),
              patch.object(pilot, 'classify_screen', side_effect=lambda s: 'result_ok' if s == 'result_ok' else 'board'),
              patch.object(pilot, 'next_player_position', side_effect=fake_next),
              patch.object(pilot, 'observe_position', create=True) as recovered,
              patch.object(pilot, 'select_move'),
              patch.object(pilot, 'choose', side_effect=[submitted, next_move])):
            self.assertEqual(pilot.play_match(game, 'initial', prior, notify), 'result_ok')
        recovered.assert_not_called()
        self.assertNotIn(call('waiting_board'), notify.call_args_list)

    def test_turn_prefetcher_reuses_exact_match_and_discards_mismatch(self):
        solver = import_module('solver')
        pos_a = solver.Position((0, 0, 0, 0,  0, 1, -1, 0,  0, 0, 0, 0))
        pos_b = solver.Position((0, 0, 0, 0,  1, 0, -1, 0,  0, 0, 0, 0))
        mv = solver.Move(5, 6)
        prefetcher = pilot._TurnPrefetcher()
        with (patch.object(pilot, 'lookup_offline_book', return_value=None),
              patch.object(pilot, 'recommend', return_value=(1, 1, [mv], 'test')) as rec):
            self.assertTrue(prefetcher.maybe_start(pos_a, ()))
            # Duplicate start for same position is a no-op
            self.assertFalse(prefetcher.maybe_start(pos_a, ()))
            got = prefetcher.consume(pos_a, ())
            self.assertEqual(got, (1, 1, [mv], 'test'))
            self.assertEqual(rec.call_count, 1)

            # Mismatched confirmed position discards prefetched result cleanly
            self.assertTrue(prefetcher.maybe_start(pos_a, ()))
            self.assertIsNone(prefetcher.consume(pos_b, ()))

    def test_highlighted_rejects_ocean_and_accepts_cyan_highlight(self):
        frame = np.zeros((vision.HEIGHT, vision.WIDTH, 3), dtype=np.uint8)
        # Fill entire frame with typical blue-green ocean water BGR=(232, 153, 55)
        frame[:, :] = (232, 153, 55)
        for rows in (3, 4):
            for sq in range(rows * 4):
                self.assertFalse(vision.highlighted(frame, sq, rows=rows))
        # Paint D2 selected quad interior with true cyan highlight BGR=(238, 206, 75)
        q_d2 = np.array(vision.board_quads(3, True)[7], dtype=np.int32)
        cv2.fillConvexPoly(frame, q_d2, (238, 206, 75))
        self.assertTrue(vision.highlighted(frame, 7, rows=3))

    def test_selected_layout_visible_blocks_unzoomed_outer_decks_on_3x4(self):
        frame = np.zeros((vision.HEIGHT, vision.WIDTH, 3), dtype=np.uint8)
        # Draw white unselected decks on all 6 outer A/D squares (camera has NOT zoomed out yet!)
        u_quads = vision.board_quads(3, False)
        for r in range(3):
            for c in (0, 3):
                cv2.fillConvexPoly(frame, np.array(u_quads[r * 4 + c], dtype=np.int32), (240, 240, 240))
        self.assertGreaterEqual(vision.unselected_outer_decks(frame, 3), 4)
        self.assertFalse(vision.selected_layout_visible(frame, 3))

        # After camera zooms out, unselected outer strips are dark ocean water and selected rafts sit at SELECTED_LEFT.
        frame[:, :] = (210, 145, 50)
        for q in vision.board_quads(3, True):
            _, _, right, left = q
            x, y = ((a + b) // 2 for a, b in zip(left, right))
            frame[y + 5:y + 16, x - 52:x + 52] = (230, 110, 40)   # blue raft rim
            frame[y - 20:y - 8, x - 52:x + 52] = (238, 206, 95)   # bright cyan highlight deck
        self.assertEqual(vision.unselected_outer_decks(frame, 3), 0)
        self.assertTrue(vision.selected_layout_visible(frame, 3))

        # 4x4 highlighted raft borders pulse through sky-blue BGR=(240, 173, 100) (R in [90, 116]);
        # raft_rim() and selected_layout_visible(frame, 4) must not drop out during that pulse phase.
        frame4 = np.full((vision.HEIGHT, vision.WIDTH, 3), (210, 145, 50), dtype=np.uint8)
        for q in vision.board_quads(4, True):
            _, _, right, left = q
            x, y = ((a + b) // 2 for a, b in zip(left, right))
            frame4[y + 5:y + 16, x - 52:x + 52] = (240, 105, 51)
            frame4[y - 20:y - 8, x - 52:x + 52] = (240, 173, 100)
        self.assertEqual(vision.unselected_outer_decks(frame4, 4), 0)
        self.assertTrue(vision.selected_layout_visible(frame4, 4))

    def test_selected_point_uses_geometric_center_with_maximum_margin(self):
        for rows in (3, 4):
            for sq in range(rows * 4):
                tl, tr, br, bl = vision.board_quads(rows, True)[sq]
                px, py = vision.point(sq, selected=True, rows=rows)
                self.assertEqual(px, round((tl[0] + tr[0] + br[0] + bl[0]) / 4))
                self.assertEqual(py, round((tl[1] + tr[1] + br[1] + bl[1]) / 4))

    def test_missed_target_click_detects_unchanged_pos_and_retries_cleanly(self):
        solver = import_module('solver')
        prior = solver.Position((0, 1, 0, 0,  0, 0, 4, 0,  0, -3, -1, 0), (2, 4), (2, 3))
        drop = solver.Move(-solver.WHALE, 7)  # Drop Whale -> D2 (the exact recorded failure!)
        after = prior.next(drop)
        reply = after.next(solver.Move(10, 11))
        next_move = solver.Move(7, 11)
        game = SimpleNamespace(seconds=0., target_clicks=0, clicks=[])
        clock = SimpleNamespace(monotonic=lambda: game.seconds,
                                sleep=lambda s: setattr(game, 'seconds', game.seconds + s))

        def click(x, y):
            game.clicks.append((x, y))
            game.target_clicks += 1

        def capture():
            # Attempt 1 target click "misses" -> board stays strictly at `prior`!
            if game.target_clicks == 1:
                return 'still_prior'
            # Attempt 2 target click succeeds -> opponent replies cleanly!
            if game.target_clicks == 2:
                return 'opponent_reply'
            return 'result_ok'

        def fake_next(frame, _pos, _move, **_kw):
            if frame == 'still_prior':
                raise vision.ReserveMismatch('預期狀態為空')
            return reply

        game.click = click
        game.capture = capture
        notify = Mock()
        with (patch.object(pilot, 'time', clock),
              patch.object(pilot, 'classify_screen', side_effect=lambda s: 'result_ok' if s == 'result_ok' else 'board'),
              patch.object(pilot, 'is_ready', side_effect=lambda s: s in ('still_prior', 'opponent_reply')),
              patch.object(pilot, 'hand_inventory', return_value=(prior.blue, prior.orange)),
              patch.object(pilot, 'match_position', return_value=prior),
              patch.object(pilot, 'next_player_position', side_effect=fake_next),
              patch.object(pilot, 'read_position', return_value=prior),
              patch.object(pilot, 'select_move') as sel_mock,
              patch.object(pilot, 'choose', side_effect=[drop, drop, next_move])):
            self.assertEqual(pilot.play_match(game, 'initial', prior, notify), 'result_ok')
        # First drop retried automatically (total 3 target clicks: missed drop, retried drop, next_move)
        self.assertEqual(game.target_clicks, 3)
        self.assertEqual(sel_mock.call_count, 3)

    def test_select_move_waits_for_selection_settle_and_tolerates_highlight_pulse(self):
        solver = import_module('solver')
        pos = solver.Position((0, 1, 0, 0,  0, 0, 4, 0,  0, -3, -1, 0), (2, 4), (2, 3))
        move = solver.Move(-solver.WHALE, 7)
        # Sequence after source click:
        #   zooming -> ready (first hit) -> flicker (camera still easing, resets timer!) ->
        #   ready -> active_pulse_white (cyan pulse dips white, still settled) -> active_pulse_white (returns!)
        frames = iter(['pre', 'pre', 'pre', 'zooming', 'ready', 'flicker', 'ready', 'pulse_white', 'pulse_white'])
        game = SimpleNamespace(seconds=0., clicks=[])
        clock = SimpleNamespace(monotonic=lambda: game.seconds,
                                sleep=lambda s: setattr(game, 'seconds', game.seconds + s))
        game.capture = lambda: next(frames)
        game.click = lambda x, y: game.clicks.append((x, y))
        with (patch.object(pilot, 'time', clock),
              patch.object(pilot, 'source_point', return_value=(155, 815)),
              patch.object(pilot, 'selection_ready', side_effect=lambda f, *_: f == 'ready'),
              patch.object(pilot, 'selection_active', side_effect=lambda f, *_: f in ('ready', 'pulse_white'))):
            pilot.select_move(game, pos, move, lambda _f: pos)
        self.assertEqual(game.clicks, [(155, 815)])
        # Must have consumed through the final pulse_white frame after reset + >=0.12s settle.
        with self.assertRaises(StopIteration):
            next(frames)
