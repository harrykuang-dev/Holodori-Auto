import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

import auto_bot as bot
from flip_tracker import (
    FlipDebugLogger,
    FlipTracker,
    HIGH_LOW_SEARCH_ZONE,
)
from poker_core import JOKER_ID, card_id
from recognizer import CardRecognizer, RecognizedCard


def _make_card_frame(
    cards,
    recognizer,
    *,
    border_specks=None,
    card_bg=(245, 245, 245),
):
    frame = np.full((1080, 1920, 3), (38, 28, 52), dtype=np.uint8)
    border_specks = border_specks or {}
    for index, (rect, rank, suit) in enumerate(cards):
        x, y, w, h = rect
        frame[y : y + h, x : x + w] = card_bg
        cv2.rectangle(frame, (x, y), (x + w - 1, y + h - 1), (195, 195, 195), 2)
        color = (45, 45, 225) if suit in ('H', 'D') else (25, 25, 25)
        rank_tpl = recognizer.rank_templates[rank][0]
        rx0, ry0 = x + int(0.01 * w), y + int(0.015 * h)
        rx1, ry1 = x + int(0.22 * w), y + int(0.11 * h)
        rw, rh = rx1 - rx0, ry1 - ry0
        side = max(1, min(rw - 12, rh - 6))
        resized_rank = cv2.resize(rank_tpl, (side, side), interpolation=cv2.INTER_NEAREST)
        margin_x = (rw - side) // 2
        margin_y = (rh - side) // 2
        rank_patch = frame[ry0 + margin_y : ry0 + margin_y + side,
                           rx0 + margin_x : rx0 + margin_x + side]
        rank_patch[resized_rank > 0] = color
        if index in border_specks:
            sx, sy, sw, sh = border_specks[index]
            frame[ry0 + sy : ry0 + sy + sh, rx0 + sx : rx0 + sx + sw] = (110, 110, 110)
        suit_tpl = recognizer.suit_templates[suit][0]
        sx0, sy0 = x + int(0.01 * w), y + int(0.10 * h)
        sx1, sy1 = x + int(0.20 * w), y + int(0.23 * h)
        sw_box, sh_box = sx1 - sx0, sy1 - sy0
        sm_x = max(4, sw_box // 5)
        sm_y = max(4, sh_box // 6)
        resized_suit = cv2.resize(
            suit_tpl,
            (max(1, sw_box - 2 * sm_x), max(1, sh_box - 2 * sm_y)),
            interpolation=cv2.INTER_NEAREST,
        )
        suit_patch = frame[sy0 + sm_y : sy0 + sm_y + resized_suit.shape[0],
                           sx0 + sm_x : sx0 + sm_x + resized_suit.shape[1]]
        suit_patch[resized_suit > 0] = color
    return frame


def _recognized(rank, suit='H', *, rank_score=0.82, rank_margin=0.18, suit_score=0.90):
    if rank == 'JOKER':
        return RecognizedCard(JOKER_ID, 'JOKER', '', rank_score, 1.0, 1.0)
    return RecognizedCard(card_id(rank, suit), rank, suit, rank_score, suit_score, rank_margin)


class _StubRecognizer:
    def __init__(self, card_lookup, face_lookup=None):
        self.card_lookup = card_lookup
        self.face_lookup = {} if face_lookup is None else face_lookup

    def _card_face_score(self, screen, rect):
        key = int(screen[0, 0, 0])
        return float(self.face_lookup.get((key, rect), 0.92))

    def recognize(self, screen):
        return [], []

    def recognize_card(self, screen, rect):
        key = int(screen[0, 0, 0])
        if (key, rect) in self.card_lookup:
            return self.card_lookup[(key, rect)]
        return self.card_lookup[key]


def _tagged_frame(tag):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[0, 0, 0] = tag
    return frame


def _run_loop(
    main_steps,
    flip_batches,
    *,
    mode='legacy',
    daily_coins=0,
    stage=0,
    initial_deck=None,
    initial_upcoming=None,
):
    main_iter = iter(main_steps)
    flip_batches_iter = iter(flip_batches)
    active_flips = [iter(())]
    state_by_tag = {}
    reward_by_tag = {}
    success_by_tag = {}
    rects_by_tag = {}
    card_lookup = {}
    face_lookup = {}
    next_tag = [1]

    def register_frame(state, *, reward=0, success=False, rects=(), cards=None, faces=None):
        tag = next_tag[0]
        next_tag[0] += 1
        state_by_tag[tag] = state
        reward_by_tag[tag] = reward
        success_by_tag[tag] = success
        rects_by_tag[tag] = list(rects)
        if isinstance(cards, dict):
            for rect, card in cards.items():
                card_lookup[(tag, rect)] = card
        elif cards is not None:
            card_lookup[tag] = cards
        if isinstance(faces, dict):
            for rect, score in faces.items():
                face_lookup[(tag, rect)] = score
        return _tagged_frame(tag)

    clock = [10.0]
    clicks = []
    saves = []
    counter_ref = [None]
    current_step_info = ['UNKNOWN']

    def capture(*, fresh=False):
        if fresh:
            try:
                item = next(active_flips[0])
            except StopIteration:
                clock[0] += 0.05
                return None, 0, 0
            if item is None:
                clock[0] += 0.05
                return None, 0, 0
            if item.get('stop_bot'):
                bot.bot_running = False
                return None, 0, 0
            ts = item.get('timestamp', clock[0] + 0.04)
            clock[0] = max(clock[0], ts)
            bot._capture_timestamp = ts
            frame = register_frame(
                item.get('state', 'HIGH_LOW'),
                reward=item.get('reward', 0),
                success=item.get('success', False),
                rects=item.get('rects', ()),
                cards=item.get('cards'),
                faces=item.get('faces'),
            )
            return frame, 0, 0

        try:
            step = next(main_iter)
        except StopIteration:
            bot.bot_running = False
            return None, 0, 0
        clock[0] += step.get('dt', 0.3)
        bot._capture_timestamp = clock[0]
        current_step_info[0] = step['state']
        frame = register_frame(
            step['state'],
            reward=step.get('reward', 0),
            success=step.get('success', False),
            rects=step.get('rects', ()),
            cards=step.get('cards'),
            faces=step.get('faces'),
        )
        return frame, 0, 0

    def click(img, tpl, *args, **kwargs):
        name = Path(tpl).name
        tag = int(img[0, 0, 0])
        clicks.append((state_by_tag[tag], reward_by_tag[tag], name))
        if name in ('tpl_high.png', 'tpl_low.png'):
            try:
                active_flips[0] = iter(next(flip_batches_iter))
            except StopIteration:
                active_flips[0] = iter(())
        return True

    counter_cls = bot.HighLowCounter

    def make_counter():
        counter = counter_cls()
        if initial_deck is not None:
            counter.deck = dict(initial_deck)
        counter_ref[0] = counter
        return counter

    recognizer = _StubRecognizer(card_lookup, face_lookup)
    stdout = io.StringIO()
    with patch.object(bot, 'find_game_window', return_value=None), \
         patch.object(bot, 'capture_game_window', side_effect=capture), \
         patch.object(bot, 'detect_game_state', side_effect=lambda img: state_by_tag[int(img[0, 0, 0])]), \
         patch.object(bot, 'is_success_prompt', side_effect=lambda img: success_by_tag[int(img[0, 0, 0])]), \
         patch.object(bot, 'find_all_card_rects', side_effect=lambda img, _z: list(rects_by_tag[int(img[0, 0, 0])])), \
         patch.object(bot, 'CardRecognizer', return_value=recognizer), \
         patch.object(bot, 'HighLowCounter', side_effect=make_counter), \
         patch.object(bot, 'read_screen_number', side_effect=lambda img, _z: reward_by_tag[int(img[0, 0, 0])]), \
         patch.object(bot, 'read_result_number', side_effect=lambda img, _z: reward_by_tag[int(img[0, 0, 0])]), \
         patch.object(bot, 'find_and_click_icon', side_effect=click), \
         patch.object(bot, 'load_daily_state', return_value=dict(
             coins=daily_coins,
             fails=0,
             wins=0,
             wins_complete=True,
             phased_stage=stage,
             phased_adaptive=False,
             profit_baseline=0,
         )), \
         patch.object(bot, 'save_daily_data', side_effect=lambda *a, **kw: saves.append((a, kw))), \
         patch.object(bot.time, 'sleep', side_effect=lambda s: None), \
         patch.object(bot.time, 'monotonic', side_effect=lambda: clock[0]), \
         contextlib.redirect_stdout(stdout):
        bot.bot_running = True
        bot.upcoming_card_val = initial_upcoming
        bot._capture_timestamp = None
        try:
            bot.auto_play_loop(mode)
        finally:
            bot.bot_running = False
    return clicks, saves, stdout.getvalue(), counter_ref[0]


class FlipRecognitionVisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.recognizer = CardRecognizer(bot.TEMPLATE_DIR)

    def test_zoomed_flipped_card_at_y345_is_not_clipped_by_search_zone(self):
        ref_rect = (55, 365, 274, 390)
        zoomed_rect = (353, 345, 302, 430)
        frame = _make_card_frame([(ref_rect, 'Q', 'S'), (zoomed_rect, '8', 'H')], self.recognizer)
        rects = sorted(bot.find_all_card_rects(frame, bot.HIGH_LOW_SEARCH_ZONE), key=lambda r: r[0])
        self.assertEqual(len(rects), 2)
        newest = rects[-1]
        self.assertLessEqual(newest[1], 347)
        card = self.recognizer.recognize_card(frame, newest)
        self.assertEqual(card.rank, '8')
        self.assertGreaterEqual(card.rank_score, 0.70)

    def test_border_speck_on_top_or_left_edge_does_not_corrupt_rank(self):
        cases = (
            ('8', 'H', (0, 6, 3, 2)),
            ('2', 'D', (0, 7, 3, 2)),
            ('9', 'H', (6, 0, 2, 3)),
            ('5', 'C', (5, 0, 2, 3)),
        )
        for rank, suit, speck in cases:
            with self.subTest(rank=rank, speck=speck):
                rect = (353, 345, 302, 430)
                frame = _make_card_frame([(rect, rank, suit)], self.recognizer, border_specks={0: speck})
                card = self.recognizer.recognize_card(frame, rect)
                self.assertEqual(card.rank, rank)
                self.assertGreaterEqual(card.rank_score, 0.70)


class FlipReadingBehaviorTests(unittest.TestCase):
    REF_RECT = (55, 365, 274, 390)
    NEW_ZOOM = (353, 345, 302, 430)
    NEW_SETTLED = (377, 362, 278, 396)

    def _hand47_deck(self):
        deck = {v: 4 for v in range(2, 15)}
        for removed in (4, 6, 8, 9, 10, 12, 13):
            deck[removed] -= 1
        return deck

    def test_hand47_repro_early_4_then_two_clear_8s_adopts_8_and_cashes_out_at_1400(self):
        main_steps = [
            dict(state='HIGH_LOW', rects=[self.REF_RECT], cards=_recognized('Q', 'S')),
            dict(state='ASK_CHALLENGE', reward=2800, success=True),
            dict(state='ASK_CHALLENGE', reward=2800, success=True),
        ]
        flip_batches = [[
            dict(
                timestamp=10.50,
                state='HIGH_LOW',
                rects=[self.REF_RECT, self.NEW_ZOOM],
                cards={self.NEW_ZOOM: _recognized('4', 'H', rank_score=0.418, rank_margin=0.009)},
            ),
            dict(
                timestamp=10.70,
                state='HIGH_LOW',
                rects=[self.REF_RECT, self.NEW_ZOOM],
                cards={self.NEW_ZOOM: _recognized('8', 'H', rank_score=0.806, rank_margin=0.107)},
            ),
            dict(
                timestamp=10.90,
                state='HIGH_LOW',
                rects=[self.REF_RECT, self.NEW_SETTLED],
                cards={self.NEW_SETTLED: _recognized('8', 'H', rank_score=0.812, rank_margin=0.190)},
            ),
        ]]
        clicks, _, output, _ = _run_loop(main_steps, flip_batches, initial_deck=self._hand47_deck())
        ask_clicks = [tpl for st, _r, tpl in clicks if st == 'ASK_CHALLENGE']
        self.assertEqual(ask_clicks, ['tpl_cross.png'])
        self.assertIn('翻牌读值', output)
        self.assertNotIn('预判', output)

    def test_normal_two_clear_high_rate_frames_adopt_and_challenge(self):
        main_steps = [
            dict(state='HIGH_LOW', rects=[self.REF_RECT], cards=_recognized('K', 'S')),
            dict(state='ASK_CHALLENGE', reward=1600, success=True),
            dict(state='ASK_CHALLENGE', reward=1600, success=True),
        ]
        flip_batches = [[
            dict(
                timestamp=10.50,
                state='HIGH_LOW',
                rects=[self.REF_RECT, self.NEW_ZOOM],
                cards={self.NEW_ZOOM: _recognized('2', 'D', rank_score=0.84, rank_margin=0.22)},
            ),
            dict(
                timestamp=10.70,
                state='HIGH_LOW',
                rects=[self.REF_RECT, self.NEW_SETTLED],
                cards={self.NEW_SETTLED: _recognized('2', 'D', rank_score=0.86, rank_margin=0.25)},
            ),
        ]]
        clicks, _, _, _ = _run_loop(main_steps, flip_batches)
        ask_clicks = [tpl for st, _r, tpl in clicks if st == 'ASK_CHALLENGE']
        self.assertEqual(ask_clicks, ['tpl_check.png'])

    def test_invalid_flip_evidence_never_fakes_confirmed_read_and_cashes_out(self):
        scenarios = {
            'single_blurry_4': [
                dict(
                    timestamp=10.50,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_ZOOM],
                    cards={self.NEW_ZOOM: _recognized('4', 'H', rank_score=0.45, rank_margin=0.02)},
                ),
                dict(timestamp=10.70, state='ASK_CHALLENGE', rects=[]),
            ],
            'card_back': [
                dict(
                    timestamp=10.50,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_ZOOM],
                    cards={self.NEW_ZOOM: _recognized('2', 'H', rank_score=0.85, rank_margin=0.20)},
                    faces={self.NEW_ZOOM: 0.12},
                ),
                dict(
                    timestamp=10.70,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_SETTLED],
                    cards={self.NEW_SETTLED: _recognized('2', 'H', rank_score=0.85, rank_margin=0.20)},
                    faces={self.NEW_SETTLED: 0.15},
                ),
            ],
            'old_card_only': [
                dict(
                    timestamp=10.50,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT],
                    cards={self.REF_RECT: _recognized('2', 'H', rank_score=0.90, rank_margin=0.30)},
                ),
                dict(
                    timestamp=10.70,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT],
                    cards={self.REF_RECT: _recognized('2', 'H', rank_score=0.90, rank_margin=0.30)},
                ),
            ],
            'duplicate_timestamp': [
                dict(
                    timestamp=10.50,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_ZOOM],
                    cards={self.NEW_ZOOM: _recognized('2', 'H', rank_score=0.88, rank_margin=0.25)},
                ),
                dict(
                    timestamp=10.50,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_SETTLED],
                    cards={self.NEW_SETTLED: _recognized('2', 'H', rank_score=0.88, rank_margin=0.25)},
                ),
            ],
            'narrow_sliver': [
                dict(
                    timestamp=10.50,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, (380, 365, 115, 390)],
                    cards={(380, 365, 115, 390): _recognized('2', 'H', rank_score=0.88, rank_margin=0.25)},
                ),
                dict(
                    timestamp=10.70,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, (380, 365, 115, 390)],
                    cards={(380, 365, 115, 390): _recognized('2', 'H', rank_score=0.88, rank_margin=0.25)},
                ),
            ],
            'conflicting_frames': [
                dict(
                    timestamp=10.50,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_ZOOM],
                    cards={self.NEW_ZOOM: _recognized('2', 'H', rank_score=0.86, rank_margin=0.24)},
                ),
                dict(
                    timestamp=10.70,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_SETTLED],
                    cards={self.NEW_SETTLED: _recognized('A', 'S', rank_score=0.86, rank_margin=0.24)},
                ),
            ],
        }
        for name, batch in scenarios.items():
            with self.subTest(scenario=name):
                main_steps = [
                    dict(state='HIGH_LOW', rects=[self.REF_RECT], cards=_recognized('Q', 'S')),
                    dict(state='ASK_CHALLENGE', reward=2800, success=True),
                    dict(state='ASK_CHALLENGE', reward=2800, success=True),
                ]
                clicks, _, _, _ = _run_loop(main_steps, [batch])
                ask_clicks = [tpl for st, _r, tpl in clicks if st == 'ASK_CHALLENGE']
                self.assertEqual(ask_clicks, ['tpl_cross.png'])

    def test_first_round_challenge_preserved_without_flip_data(self):
        main_steps = [
            dict(state='ASK_CHALLENGE', reward=800, success=False),
            dict(state='ASK_CHALLENGE', reward=800, success=False),
        ]
        clicks, _, _, _ = _run_loop(main_steps, [])
        ask_clicks = [tpl for st, _r, tpl in clicks if st == 'ASK_CHALLENGE']
        self.assertEqual(ask_clicks, ['tpl_check.png'])

    def test_win_rate_threshold_59_9_cashes_out_60_0_and_above_challenges(self):
        cases = (
            ('59.9%', {2: 401, 8: 1, 14: 599}, 'tpl_cross.png'),
            ('60.0%', {2: 400, 8: 1, 14: 600}, 'tpl_check.png'),
            ('60.1%', {2: 399, 8: 1, 14: 601}, 'tpl_check.png'),
        )
        for label, deck, expected_click in cases:
            with self.subTest(rate=label):
                main_steps = [
                    dict(state='HIGH_LOW', rects=[self.REF_RECT], cards=_recognized('Q', 'S')),
                    dict(state='ASK_CHALLENGE', reward=1600, success=True),
                    dict(state='ASK_CHALLENGE', reward=1600, success=True),
                ]
                flip_batches = [[
                    dict(
                        timestamp=10.50,
                        state='HIGH_LOW',
                        rects=[self.REF_RECT, self.NEW_ZOOM],
                        cards={self.NEW_ZOOM: _recognized('8', 'H', rank_score=0.84, rank_margin=0.22)},
                    ),
                    dict(
                        timestamp=10.70,
                        state='HIGH_LOW',
                        rects=[self.REF_RECT, self.NEW_SETTLED],
                        cards={self.NEW_SETTLED: _recognized('8', 'H', rank_score=0.86, rank_margin=0.25)},
                    ),
                ]]
                clicks, _, _, _ = _run_loop(main_steps, flip_batches, initial_deck=deck)
                ask_clicks = [tpl for st, _r, tpl in clicks if st == 'ASK_CHALLENGE']
                self.assertEqual(ask_clicks, [expected_click])

    def test_daily_limit_special_rules_preserved_under_unknown_flip_without_faking_rate(self):
        cases = (
            ('pad_before_19800', 19000, 1400, 'tpl_cross.png'),
            ('cross_19800_under_10k', 19500, 1400, 'tpl_check.png'),
            ('cross_19800_at_10k', 19500, 25600, 'tpl_cross.png'),
            ('sprint_under_10k', 19800, 12800, 'tpl_check.png'),
            ('sprint_at_10k', 19800, 25600, 'tpl_cross.png'),
        )
        for label, coins, next_reward, expected in cases:
            with self.subTest(case=label):
                main_steps = [
                    dict(state='HIGH_LOW', rects=[self.REF_RECT], cards=_recognized('Q', 'S')),
                    dict(state='ASK_CHALLENGE', reward=next_reward, success=True),
                    dict(state='ASK_CHALLENGE', reward=next_reward, success=True),
                ]
                clicks, _, output, _ = _run_loop(main_steps, [[]], daily_coins=coins)
                ask_clicks = [tpl for st, _r, tpl in clicks if st == 'ASK_CHALLENGE']
                self.assertEqual(ask_clicks, [expected])
                self.assertNotIn('100.00%', output)
                self.assertNotIn('默认直接挑战', output)

    def test_cross_hand_cleanup_clears_stale_flip_across_all_boundary_states(self):
        for boundary in ('HOLD_CARDS', 'FAIL', 'RESULT', 'TAP_TO_PROCEED'):
            with self.subTest(boundary=boundary):
                main_steps = [
                    dict(state='HIGH_LOW', rects=[self.REF_RECT], cards=_recognized('K', 'S')),
                    dict(state=boundary, reward=400),
                    dict(state='ASK_CHALLENGE', reward=1600, success=True),
                    dict(state='ASK_CHALLENGE', reward=1600, success=True),
                ]
                flip_batches = [[
                    dict(
                        timestamp=10.50,
                        state='HIGH_LOW',
                        rects=[self.REF_RECT, self.NEW_ZOOM],
                        cards={self.NEW_ZOOM: _recognized('2', 'D', rank_score=0.86, rank_margin=0.25)},
                    ),
                    dict(
                        timestamp=10.70,
                        state='HIGH_LOW',
                        rects=[self.REF_RECT, self.NEW_SETTLED],
                        cards={self.NEW_SETTLED: _recognized('2', 'D', rank_score=0.86, rank_margin=0.25)},
                    ),
                ]]
                clicks, _, _, _ = _run_loop(main_steps, flip_batches)
                ask_clicks = [tpl for st, _r, tpl in clicks if st == 'ASK_CHALLENGE']
                self.assertEqual(ask_clicks, ['tpl_cross.png'])

    def test_cancel_mid_flip_stops_without_extra_clicks(self):
        main_steps = [
            dict(state='HIGH_LOW', rects=[self.REF_RECT], cards=_recognized('Q', 'S')),
            dict(state='ASK_CHALLENGE', reward=1600, success=True),
        ]
        flip_batches = [[
            dict(stop_bot=True),
        ]]
        clicks, _, _, _ = _run_loop(main_steps, flip_batches)
        self.assertEqual([tpl for _s, _r, tpl in clicks], ['tpl_low.png'])

    def test_tie_and_consecutive_round_deduct_each_card_once_without_double_click(self):
        next_ref = (98, 365, 274, 390)
        main_steps = [
            dict(state='HIGH_LOW', rects=[self.REF_RECT], cards=_recognized('Q', 'S')),
            dict(state='HIGH_LOW', rects=[next_ref], cards=_recognized('Q', 'H')),
            dict(state='ASK_CHALLENGE', reward=1600, success=True),
            dict(state='ASK_CHALLENGE', reward=1600, success=True),
        ]
        flip_batches = [
            [
                dict(
                    timestamp=10.50,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_ZOOM],
                    cards={self.NEW_ZOOM: _recognized('Q', 'H', rank_score=0.84, rank_margin=0.20)},
                ),
                dict(
                    timestamp=10.70,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_SETTLED],
                    cards={self.NEW_SETTLED: _recognized('Q', 'H', rank_score=0.85, rank_margin=0.22)},
                ),
            ],
            [
                dict(
                    timestamp=11.50,
                    state='HIGH_LOW',
                    rects=[next_ref, (400, 345, 302, 430)],
                    cards={(400, 345, 302, 430): _recognized('3', 'C', rank_score=0.85, rank_margin=0.22)},
                ),
                dict(
                    timestamp=11.70,
                    state='HIGH_LOW',
                    rects=[next_ref, (424, 362, 278, 396)],
                    cards={(424, 362, 278, 396): _recognized('3', 'C', rank_score=0.86, rank_margin=0.24)},
                ),
            ],
        ]
        clicks, _, _, counter = _run_loop(main_steps, flip_batches)
        hl_clicks = [tpl for st, _r, tpl in clicks if st == 'HIGH_LOW']
        ask_clicks = [tpl for st, _r, tpl in clicks if st == 'ASK_CHALLENGE']
        self.assertEqual(hl_clicks, ['tpl_low.png', 'tpl_low.png'])
        self.assertEqual(ask_clicks, ['tpl_check.png'])
        self.assertEqual(counter.deck[12], 2)
        self.assertEqual(counter.deck[3], 4)

    def test_phased_strategy_skips_flip_tracking_and_is_invariant_across_flips(self):
        sequences = {}
        for label, batch in (
            ('correct_2', [
                dict(
                    timestamp=10.50,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_ZOOM],
                    cards={self.NEW_ZOOM: _recognized('2', 'H', rank_score=0.88, rank_margin=0.26)},
                ),
                dict(
                    timestamp=10.70,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_SETTLED],
                    cards={self.NEW_SETTLED: _recognized('2', 'H', rank_score=0.88, rank_margin=0.26)},
                ),
            ]),
            ('wrong_8', [
                dict(
                    timestamp=10.50,
                    state='HIGH_LOW',
                    rects=[self.REF_RECT, self.NEW_ZOOM],
                    cards={self.NEW_ZOOM: _recognized('8', 'H', rank_score=0.88, rank_margin=0.26)},
                ),
            ]),
            ('unknown', []),
        ):
            main_steps = [
                dict(state='ASK_CHALLENGE', reward=6000, success=False),
                dict(state='ASK_CHALLENGE', reward=6000, success=False),
                dict(state='HIGH_LOW', rects=[self.REF_RECT], cards=_recognized('K', 'S')),
                dict(state='ASK_CHALLENGE', reward=80, success=True),
            ]
            clicks, _, output, _ = _run_loop(main_steps, [batch], mode='phased', stage=1)
            sequences[label] = clicks
            self.assertIsNone(bot.upcoming_card_val)
            self.assertNotIn('预判', output)
            self.assertNotIn('翻牌读值', output)
        self.assertEqual(sequences['correct_2'], sequences['wrong_8'])
        self.assertEqual(sequences['correct_2'], sequences['unknown'])
        self.assertEqual([tpl for st, _r, tpl in sequences['correct_2'] if st == 'ASK_CHALLENGE'],
                         ['tpl_check.png', 'tpl_cross.png'])

    def test_high_low_waits_for_unstacked_pair_before_clicking_and_tracking(self):
        unstacked_left = (99, 365, 274, 390)
        unstacked_right = (427, 365, 275, 390)
        settled_ref = (142, 365, 275, 390)
        flipped_zoom = (446, 346, 302, 429)
        flipped_settled = (474, 365, 275, 391)
        main_steps = [
            dict(
                state='HIGH_LOW',
                rects=[unstacked_left, unstacked_right],
                cards={unstacked_right: _recognized('Q', 'C')},
            ),
            dict(
                state='HIGH_LOW',
                rects=[settled_ref],
                cards={settled_ref: _recognized('Q', 'C')},
            ),
            dict(state='ASK_CHALLENGE', reward=3200, success=True),
            dict(state='ASK_CHALLENGE', reward=3200, success=True),
        ]
        flip_batches = [[
            dict(
                timestamp=10.80,
                state='HIGH_LOW',
                rects=[settled_ref, flipped_zoom],
                cards={flipped_zoom: _recognized('2', 'D', rank_score=0.86, rank_margin=0.25)},
            ),
            dict(
                timestamp=10.84,
                state='HIGH_LOW',
                rects=[settled_ref, flipped_settled],
                cards={flipped_settled: _recognized('2', 'D', rank_score=0.86, rank_margin=0.25)},
            ),
        ]]
        clicks, _, _, _ = _run_loop(main_steps, flip_batches)
        hl_clicks = [tpl for st, _r, tpl in clicks if st == 'HIGH_LOW']
        ask_clicks = [tpl for st, _r, tpl in clicks if st == 'ASK_CHALLENGE']
        self.assertEqual(hl_clicks, ['tpl_low.png'])
        self.assertEqual(ask_clicks, ['tpl_check.png'])


class FlipTrackerUnitTests(unittest.TestCase):
    REF_RECT = (55, 365, 274, 390)
    NEW_A = (353, 345, 302, 430)
    NEW_B = (377, 362, 278, 396)

    def test_tracker_distinguishes_oscillating_conflict_timeout_state_change_and_exception(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        seq = iter([
            _recognized('8', 'H', rank_score=0.84, rank_margin=0.18),
            _recognized('4', 'H', rank_score=0.84, rank_margin=0.18),
            _recognized('8', 'H', rank_score=0.84, rank_margin=0.18),
        ])
        rec = SimpleNamespace(_card_face_score=lambda *_: 0.92, recognize_card=lambda *_: next(seq))
        tracker = FlipTracker(self.REF_RECT, search_zone=HIGH_LOW_SEARCH_ZONE, started_at=1.0)
        self.assertIsNone(tracker.observe(frame, 1.1, state='HIGH_LOW', rects=[self.REF_RECT, self.NEW_A], recognizer=rec))
        self.assertIsNone(tracker.observe(frame, 1.2, state='HIGH_LOW', rects=[self.REF_RECT, self.NEW_B], recognizer=rec))
        self.assertIsNone(tracker.observe(frame, 1.3, state='HIGH_LOW', rects=[self.REF_RECT, self.NEW_B], recognizer=rec))
        res = tracker.finalize('timeout', 2.2)
        self.assertEqual(res.status, 'unknown')
        self.assertEqual(res.reason, 'conflict')
        self.assertIsNone(res.value)

        tracker_state = FlipTracker(self.REF_RECT, search_zone=HIGH_LOW_SEARCH_ZONE, started_at=1.0)
        res_state = tracker_state.observe(frame, 1.1, state='ASK_CHALLENGE', rects=[], recognizer=rec)
        self.assertIsNotNone(res_state)
        self.assertEqual(res_state.status, 'unknown')
        self.assertEqual(res_state.reason, 'state_changed')

        def boom(*_args):
            raise RuntimeError('decode failure')

        bad_rec = SimpleNamespace(_card_face_score=lambda *_: 0.92, recognize_card=boom)
        tracker_exc = FlipTracker(self.REF_RECT, search_zone=HIGH_LOW_SEARCH_ZONE, started_at=1.0)
        self.assertIsNone(tracker_exc.observe(frame, 1.1, state='HIGH_LOW', rects=[self.REF_RECT, self.NEW_A], recognizer=bad_rec))
        res_exc = tracker_exc.finalize('timeout', 2.2)
        self.assertEqual(res_exc.status, 'unknown')
        self.assertEqual(res_exc.reason, 'exception')

    def test_debug_logger_is_silent_when_disabled_and_saves_only_card_crops_when_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disabled = FlipDebugLogger(enabled=False, base_dir=root)
            frame = np.full((1080, 1920, 3), 240, dtype=np.uint8)
            self.assertIsNone(disabled.save_card_crop(1, 1, 1, frame, self.NEW_A))
            self.assertEqual(list(root.iterdir()), [])

            enabled = FlipDebugLogger(enabled=True, base_dir=root)
            crop_name = enabled.save_card_crop(47, 1, 2, frame, self.NEW_A)
            self.assertIsNotNone(crop_name)
            crop_img = cv2.imread(str(enabled.session_dir / crop_name))
            self.assertIsNotNone(crop_img)
            self.assertEqual(crop_img.shape[:2], (self.NEW_A[3], self.NEW_A[2]))
            tracker = FlipTracker(self.REF_RECT, search_zone=HIGH_LOW_SEARCH_ZONE, started_at=1.0)
            res = tracker.finalize('timeout', 2.2)
            enabled.log_flip_result(hand_id=47, guess_index=1, result=res, crops=[crop_name])
            records = [
                json.loads(line)
                for line in enabled.events_path.read_text(encoding='utf-8').splitlines()
            ]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]['hand_id'], 47)
            self.assertEqual(records[0]['guess_index'], 1)
            self.assertEqual(records[0]['crops'], [crop_name])

    def test_tracker_reanchors_if_reference_card_slides_left_before_flip(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        pre_slide_ref = (427, 365, 275, 390)
        settled_ref = (142, 365, 275, 390)
        new_zoom = (446, 346, 302, 429)
        new_settled = (474, 365, 275, 391)
        rec = SimpleNamespace(
            _card_face_score=lambda *_: 0.96,
            recognize_card=lambda *_: _recognized('8', 'C', rank_score=0.80, rank_margin=0.13),
        )
        tracker = FlipTracker(pre_slide_ref, search_zone=HIGH_LOW_SEARCH_ZONE, started_at=1.0)
        self.assertIsNone(tracker.observe(frame, 1.04, state='HIGH_LOW', rects=[settled_ref], recognizer=rec))
        self.assertEqual(tracker.ref_rect, settled_ref)
        self.assertIsNone(
            tracker.observe(frame, 1.40, state='HIGH_LOW', rects=[settled_ref, new_zoom], recognizer=rec)
        )
        result = tracker.observe(
            frame, 1.44, state='HIGH_LOW', rects=[settled_ref, new_settled], recognizer=rec
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.status, 'confirmed')
        self.assertEqual(result.rank, '8')
        self.assertEqual(result.confirmed_frames, 2)


if __name__ == '__main__':
    unittest.main()
