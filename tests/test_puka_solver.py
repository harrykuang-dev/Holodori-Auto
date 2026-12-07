"""Check Raft Chess move selection when a proof is unavailable."""

from importlib import import_module
from itertools import chain, repeat
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np


COMPONENT = Path(__file__).resolve().parents[1] / "components" / "puka_puka"
with patch.object(sys, "path", [str(COMPONENT), *sys.path]):
    opening_book = import_module("opening_book")
    solver = import_module("solver")


class RaftSolverTests(unittest.TestCase):
    def setUp(self):
        self.position = solver.from_table_code("S/---/-cl/LC-/---/EGeg")
        self.winning_move = solver.Move(1, 2)

    def test_tablebase_win_takes_priority_over_the_local_estimate(self):
        with (patch.object(solver, "probe", return_value={self.winning_move: (1, 11)}),
              patch.object(solver, "search_moves") as estimate):
            outcome, depth, choices, _ = solver.recommend(self.position, seconds=0, online=True)
        self.assertEqual((outcome, depth, choices), (1, 11, [self.winning_move]))
        estimate.assert_not_called()

    def test_unavailable_tablebase_still_returns_a_legal_move_at_the_deadline(self):
        for error in (TimeoutError(), ValueError()):
            with self.subTest(error=type(error)):
                with patch.object(solver, "probe", side_effect=error):
                    outcome, depth, choices, _ = solver.recommend(self.position, seconds=0, online=True)
                self.assertIsNone(outcome)
                self.assertEqual(depth, 1)
                self.assertTrue(choices)
                self.assertTrue(set(choices) <= set(solver.moves(self.position)))

    def test_when_every_move_loses_search_still_has_a_legal_choice(self):
        # Orange's leader has reached its goal and Blue cannot capture it.
        position = solver.Position((-solver.KING, 0, 0, 0,
                                    0, 0, 0, 0,
                                    0, 0, solver.KING, 0))
        best, distance, choices = solver.search_moves(position, (), 0)
        self.assertEqual((best, distance), (-1, 1))
        self.assertEqual(set(choices), set(solver.moves(position)))

    def test_threefold_reply_is_scored_as_a_draw(self):
        next_position = self.position.next(self.winning_move)
        another = solver.Move(5, 6)
        result = solver.rank_tablebase(self.position, (next_position, next_position),
                                        {self.winning_move: (1, 11), another: (-1, 2)})
        self.assertEqual(result, (0, 0, [self.winning_move]))

    def test_only_the_four_row_board_allows_entering_its_fourth_row(self):
        three_rows = (0, 0, 0, -solver.KING, solver.KING, 0, 0, 0,
                      0, 0, solver.DOLPHIN, 0)
        normal = solver.Position(three_rows)
        challenge = solver.Position(three_rows + (0, 0, 0, 0))
        fourth_row_move = solver.Move(10, 14)

        self.assertNotIn(fourth_row_move, solver.moves(normal))
        self.assertIn(fourth_row_move, solver.moves(challenge))
        self.assertEqual(challenge.next(fourth_row_move).board[14], solver.DOLPHIN)
        self.assertNotIn(fourth_row_move, solver.moves(normal))

    def test_fourth_row_uses_the_same_promotion_and_goal_columns(self):
        board = (0, 0, -solver.KING, 0,
                 0, 0, 0, 0,
                 0, 0, 0, 0,
                 0, 0, solver.TURTLE, 0)
        turtle = solver.Position(board, (solver.TURTLE,))
        self.assertEqual(turtle.next(solver.Move(14, 15)).board[15], solver.GOLD)
        self.assertEqual(turtle.next(solver.Move(-solver.TURTLE, 15)).board[15], solver.TURTLE)

        leader = solver.Position(board[:14] + (solver.KING, 0))
        reached = leader.next(solver.Move(14, 15))
        self.assertIsNone(solver.terminal(reached))
        self.assertEqual(solver.terminal(reached.next(solver.Move(2, 1))), 1)

    def test_four_row_challenge_recommends_a_local_move_with_full_inventory(self):
        board = (0, solver.DOLPHIN, 0, 0,
                 0, solver.WHALE, 0, -solver.KING,
                 solver.KING, -solver.TURTLE, -solver.WHALE, 0,
                 0, solver.TURTLE, solver.DOLPHIN, 0)
        position = solver.Position(board)
        self.assertTrue(solver.full_inventory(position))
        with patch.object(solver, "probe") as probe:
            _, _, choices, _ = solver.recommend(position, seconds=0, online=True)
        probe.assert_not_called()
        self.assertTrue(choices)
        self.assertTrue(set(choices) <= set(solver.moves(position)))
        with self.assertRaises(ValueError):
            solver.table_code(position)


class NativeRaftSolverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(sys, "path", [str(COMPONENT), *sys.path]):
            if not solver.warmup_native_search():
                raise AssertionError("The native 4x4 solver could not start")

    def test_native_search_returns_a_proven_win(self):
        position = solver.Position((0, 0, 0, 0, 0, 1, -1, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        result = solver.recommend(position, seconds=15)
        self.assertEqual(result, (1, 1, [solver.Move(5, 6)], solver.NATIVE_SEARCH_SOURCE))

    def test_native_search_only_offers_the_longest_forced_losses(self):
        position = solver.Position((0, 1, 4, 0, 0, 2, 0, 0, -3, 0, 0, -2, 0, -1, 0, -4), (), (3,))
        outcome, distance, choices, source = solver.recommend(position, seconds=15)
        self.assertEqual((outcome, distance, source), (-1, 3, solver.NATIVE_SEARCH_SOURCE))
        self.assertEqual(set(choices), {solver.Move(src, dest) for src, dest in
                                       ((1, 0), (2, 3), (5, 0), (5, 8), (5, 10))})

    def test_native_timeout_keeps_the_last_complete_layer(self):
        native = import_module("native_search")
        position = solver.Position((1, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, -2, 0, 0, -1, -4),
                                   (3, 4), (3,))
        expected = solver.search_moves(position, (), 0, max_depth=1)
        with patch.object(native.time, "monotonic", side_effect=chain((0., 0., 0.), repeat(16.))):
            result = native.search(position, (), deadline=15)
        self.assertEqual(result, expected)

    def test_bundled_offline_book_covers_all_fixed_4x4_and_3x4_openings(self):
        book = opening_book.get_book()
        self.assertIsNotNone(book)
        self.assertGreater(book.size, 100_000)

        # Proven 4x4 openings #1, #2, #3 must return BOOK_WIN_SOURCE (outcome == 1) and mirror cleanly.
        proven_4x4 = (
            solver.Position((1, 0, -1, 0,  0, 0, 0, 0,  0, 0, 0, 0,  4, 0, 3, 2), (2,), (3, 4)),
            solver.Position((1, 0, 0, 0,  0, 2, 0, 0,  0, 0, 0, -2,  0, 0, -1, -4), (3, 4), (3,)),
            solver.Position((0, 0, -4, 0,  1, -4, 0, 0,  2, 0, -1, 0,  -3, 0, 0, -2), (3,), ()),
        )
        for pos in proven_4x4:
            outcome, plies, choices, source = solver.recommend(pos, seconds=15, online=False)
            self.assertEqual((outcome, source), (1, solver.BOOK_WIN_SOURCE))
            self.assertGreater(plies, 0)
            self.assertEqual(len(choices), 1)
            self.assertIn(choices[0], set(solver.moves(pos)))
            # Vertical mirror lookup produces the exact mirrored winning move.
            m_pos = opening_book.mirror_position(pos)
            m_out, _m_plies, m_choices, m_src = book.lookup(m_pos)
            self.assertEqual((m_out, m_src), (1, solver.BOOK_WIN_SOURCE))
            self.assertEqual(m_choices[0], opening_book.mirror_move(choices[0], 4))

        # Symmetric 4x4 #4 and standard 3x4 #01 hit the offline opening book instantly.
        sym_4x4 = solver.Position((2, 0, 0, -4,  1, 0, 0, -3,  3, 0, 0, -1,  4, 0, 0, -2), (), ())
        out4, d4, ch4, src4 = solver.recommend(sym_4x4, seconds=15, online=False)
        self.assertEqual(src4, solver.BOOK_OPENING_SOURCE)
        self.assertGreaterEqual(d4, 15)
        self.assertIn(ch4[0], set(solver.moves(sym_4x4)))

        std_3x4 = solver.Position((2, 0, 0, -3,  1, 4, -4, -1,  3, 0, 0, -2), (), ())
        out3, d3, ch3, src3 = solver.recommend(std_3x4, seconds=4, online=False)
        self.assertEqual(src3, solver.BOOK_OPENING_SOURCE)
        self.assertIn(ch3[0], set(solver.moves(std_3x4)))

    def test_offline_book_avoids_threefold_repetition_draw(self):
        pos = solver.Position((1, 0, 0, 0,  0, 2, 0, 0,  0, 0, 0, -2,  0, 0, -1, -4), (3, 4), (3,))
        hit = opening_book.lookup(pos)
        self.assertIsNotNone(hit)
        child = pos.next(hit[2][0])
        # If playing the book move would trigger 3-fold repetition against history, lookup declines it.
        self.assertIsNone(opening_book.lookup(pos, history=(child, child)))

    def test_native_search_handles_offbook_3x4_offline_without_network(self):
        # Simple 3x4 forced win not in opening book.
        pos = solver.Position((0, 0, 0, 0,  0, 1, -1, 0,  0, 0, 0, 0))
        with patch.object(solver, "probe") as probe, patch.object(solver, "urlopen") as urlopen:
            outcome, depth, choices, source = solver.recommend(pos, seconds=2.0, online=False)
        probe.assert_not_called()
        urlopen.assert_not_called()
        self.assertEqual((outcome, depth, choices), (1, 1, [solver.Move(5, 6)]))
        self.assertEqual(source, solver.NATIVE_SEARCH_SOURCE)

    def test_native_search_abort_flag_terminates_immediately(self):
        native = import_module("native_search")
        pos = solver.Position((2, 0, 0, -4,  1, 0, 0, -3,  3, 0, 0, -1,  4, 0, 0, -2), (), ())
        abort = np.ones(1, dtype=np.int8)
        t0 = time.monotonic()
        outcome, depth, moves_out = native.search(pos, (), deadline=t0 + 10.0, abort_flag=abort)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertIsNone(outcome)
        self.assertIsNone(depth)
        self.assertEqual(moves_out, [])

    def test_probe_caches_responses_persistently_on_disk(self):
        pos = solver.from_table_code("S/---/-cl/LC-/---/EGeg")
        code = solver.table_code(pos)
        payload = {
            "pos": code,
            "moves": [
                {"to": solver.table_code(pos.next(mv)), "result": "win", "dtm": 7}
                for mv in solver.moves(pos)
            ],
        }

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        with tempfile.TemporaryDirectory(prefix="holodori-tb-cache-") as tmp:
            cache_file = Path(tmp) / "tablebase_cache.json"
            solver.probe.cache_clear()
            with (patch.object(solver, "_tablebase_cache_path", return_value=cache_file),
                  patch.object(solver, "_tablebase_disk_cache", None),
                  patch.object(solver, "urlopen", return_value=FakeResponse()) as mock_open):
                first = solver.probe(pos)
                self.assertEqual(mock_open.call_count, 1)
                self.assertTrue(cache_file.is_file())
                # Clearing memory cache + disk dict must still hit the persisted JSON without network!
                solver.probe.cache_clear()
                solver._tablebase_disk_cache = None
                second = solver.probe(pos)
                self.assertEqual(mock_open.call_count, 1)
                self.assertEqual(first, second)
            solver.probe.cache_clear()
            solver._tablebase_disk_cache = None
