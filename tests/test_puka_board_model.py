"""Tests for grid-context ONNX board decoding, log-likelihood tracking, and vision diagnostics."""
from __future__ import annotations

from importlib import import_module
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "components" / "puka_puka"
with patch.object(sys, "path", [str(COMPONENT), *sys.path]):
    board_model = import_module("board_model")
    diagnostics = import_module("diagnostics")
    pilot = import_module("pilot")
    solver = import_module("solver")
    vision = import_module("vision")


def sharp_probs(board, *, conf=0.99):
    """Build synthetic (N, 11) probability matrix peaking at each square's piece code."""
    probs = np.full((len(board), 11), (1.0 - conf) / 10.0, dtype=np.float32)
    for i, piece in enumerate(board):
        probs[i, piece + 5] = conf
    return probs


class RaftBoardModelTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((vision.HEIGHT, vision.WIDTH, 3), dtype=np.uint8)
        self.before = solver.Position((0, 0, 2, 5, 3, 0, -4, 0, 1, 2, -1, -3), turn=solver.ORANGE)
        self.expected = self.before.next(solver.Move(6, 5))
        self.alternative = self.before.next(solver.Move(11, 7))

    def test_bundled_onnx_model_warms_up_and_runs_both_board_layouts(self):
        self.assertTrue(board_model.model_path().is_file())
        self.assertTrue(board_model.warmup_board_model())
        self.assertIsNotNone(board_model.model_sha256())
        for rows in (3, 4):
            with self.subTest(rows=rows):
                pred = board_model.predict_probabilities(
                    self.frame, rows, point_fn=vision.point, tile_fn=vision.tile,
                )
                self.assertIsNotNone(pred)
                self.assertEqual(pred.probabilities.shape, (rows * 4, 11))
                self.assertTrue(np.isfinite(pred.probabilities).all())
                np.testing.assert_allclose(pred.probabilities.sum(axis=1), 1.0, atol=1e-4)

    def test_hat_boxes_stay_within_canonical_frame_bounds(self):
        for rows in (3, 4):
            for idx in range(rows * 4):
                x, _ = vision.point(idx, rows=rows)
                x0, y0, x1, y1 = board_model.hat_box(idx, rows, x)
                self.assertGreaterEqual(x0, 0)
                self.assertGreaterEqual(y0, 0)
                self.assertLessEqual(x1, vision.WIDTH)
                self.assertLessEqual(y1, vision.HEIGHT)

    def test_decode_probabilities_enforces_both_confidence_and_margin(self):
        probs = sharp_probs((1, -1, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0), conf=0.98)
        # Clear high confidence + margin
        decoded = board_model.decode_probabilities(probs)
        self.assertEqual(decoded[:4], (1, -1, 0, 2))
        # High enough top1 (0.86) with clear margin (0.76) passes
        probs[2] = 0.004
        probs[2, 5] = 0.86
        probs[2, 8] = 0.10
        self.assertEqual(board_model.decode_probabilities(probs)[2], 0)
        # Narrow margin (0.86 vs 0.35 -> normalized ~0.68 vs 0.28) fails
        probs[2] = 0.004
        probs[2, 5] = 0.68
        probs[2, 8] = 0.28
        self.assertIsNone(board_model.decode_probabilities(probs)[2])
        # Low confidence (0.78) fails even with zero close runner-up
        probs[2] = 0.022
        probs[2, 5] = 0.78
        self.assertIsNone(board_model.decode_probabilities(probs)[2])

    def test_fuse_probabilities_confirms_consistent_moderate_frames_and_rejects_oscillation(self):
        base = sharp_probs((1, 0, 0, 0, 0, 0, 0, -1, 0, 0, 0, 0), conf=0.98)
        # Simulate C2 partially occluded by foreground hat: empty at 0.84 vs +dolphin at 0.10 across 4 frames
        frames = []
        for p_empty in (0.83, 0.86, 0.88, 0.85):
            arr = base.copy()
            arr[6] = 0.007
            arr[6, 5] = p_empty
            arr[6, 8] = 0.93 - p_empty
            frames.append(arr)
        fused_board, fused_probs = board_model.fuse_probabilities(frames)
        self.assertEqual(fused_board[6], 0)
        self.assertGreater(fused_probs[6, 5], 0.85)
        self.assertGreater(fused_probs[6, 5] - fused_probs[6, 8], 0.75)

        # Oscillating frames (mid-move animation) must be rejected as None
        osc = []
        for winner in (5, 8, 5, 8):
            arr = base.copy()
            arr[6] = 0.01
            arr[6, winner] = 0.65
            arr[6, 13 - winner] = 0.26
            osc.append(arr)
        osc_board, _ = board_model.fuse_probabilities(osc)
        self.assertIsNone(osc_board[6])

    def test_board_window_probabilistic_recovery_confirms_in_four_fresh_frames(self):
        board = (1, 4, 0, 0, 0, 0, 4, -3, -2, 2, -1, 0)
        base = sharp_probs(board, conf=0.98)
        base[8] = 0.005
        base[8, -2 + 5] = 0.84
        base[8, 5] = 0.11

        window = pilot.BoardWindow(3)
        sample_probs = [base.copy() for _ in range(4)]

        def fake_observe(_frame, *, rows, timestamp):
            idx = round(timestamp / 0.15)
            p = sample_probs[min(idx, len(sample_probs) - 1)]
            return vision.PositionSample(timestamp, tuple(None for _ in board),
                                         tuple(False for _ in board), (3,), (), probs=p)

        with (patch.object(pilot, "is_ready", return_value=True),
              patch.object(pilot, "observe_position", side_effect=fake_observe)):
            for i in range(3):
                with self.assertRaises(vision.VisionError):
                    window(self.frame, timestamp=i * 0.15)
            recovered = window(self.frame, timestamp=0.45)
        self.assertEqual(recovered, solver.Position(board, (3,), ()))

    def test_match_position_scores_legal_replies_by_log_likelihood(self):
        probs = sharp_probs(self.expected.board, conf=0.98)
        # Destination tile 5 is somewhat occluded (0.72 for -TURTLE vs 0.24 for +TURTLE)
        probs[5] = 0.004
        probs[5, -solver.TURTLE + 5] = 0.72
        probs[5, solver.TURTLE + 5] = 0.24
        candidates = [self.expected, self.alternative, self.before]
        hands = self.expected.blue, self.expected.orange
        report = {}
        with patch.object(vision, "observe_board_probabilities", return_value=(probs, 3, 4.5)):
            matched = vision.match_position(
                self.frame, candidates, previous=self.before, hands=hands, report=report,
            )
        self.assertEqual(matched, self.expected)
        self.assertEqual(report["candidates_valid"], 1)

        # When two candidates pass per-tile floors, ll_gap cleanly selects the much likelier reply
        probs_two = sharp_probs(self.expected.board, conf=0.92)
        probs_two[5, -solver.TURTLE + 5] = 0.68
        probs_two[6, 5] = 0.68
        probs_two[5, 5] = 0.25
        probs_two[6, -solver.TURTLE + 5] = 0.25
        report2 = {}
        with patch.object(vision, "observe_board_probabilities", return_value=(probs_two, 3, 4.5)):
            matched2 = vision.match_position(
                self.frame, [self.expected, self.before], previous=self.before, hands=hands, report=report2,
            )
        self.assertEqual(matched2, self.expected)
        self.assertGreater(report2["ll_gap"], 2.0)

        # Strongly contradicted changed destination must be rejected
        bad = sharp_probs(self.expected.board, conf=0.98)
        bad[5] = 0.004
        bad[5, solver.TURTLE + 5] = 0.90
        bad[5, -solver.TURTLE + 5] = 0.06
        with patch.object(vision, "observe_board_probabilities", return_value=(bad, 3, 4.5)):
            with self.assertRaises(vision.ReplyTrackingMismatch):
                vision.match_position(self.frame, candidates, previous=self.before, hands=hands)

    def test_match_position_handles_reserve_deployment_and_rejects_empty_destination(self):
        kind = solver.WHALE
        previous = solver.Position((0, -1, 0, 0, 3, -kind, 0, 3, 0, 1, 0, 0),
                                   (4, 4), (kind,), solver.ORANGE)
        expected = previous.next(solver.Move(-kind, 8))
        alternative = previous.next(solver.Move(-kind, 10))
        candidates = [previous, expected, alternative]

        probs = sharp_probs(expected.board, conf=0.98)
        # Side ambiguous on deployed whale at square 8, but combined whale probability is high (0.85)
        probs[8] = 0.015
        probs[8, -kind + 5] = 0.45
        probs[8, kind + 5] = 0.40
        with patch.object(vision, "observe_board_probabilities", return_value=(probs, 3, 4.2)):
            self.assertEqual(
                vision.match_position(self.frame, candidates, previous=previous,
                                      hands=(expected.blue, expected.orange)),
                expected,
            )
            with self.assertRaises(vision.ReplyTrackingMismatch):
                vision.match_position(self.frame, candidates, previous=previous,
                                      hands=(previous.blue, previous.orange))
            with self.assertRaises(vision.ReserveMismatch):
                vision.match_position(self.frame, candidates, previous=previous,
                                      hands=((solver.DOLPHIN,), ()))
            # If square 8 looks completely empty, deployment must NOT be accepted
            probs[8] = 0.002
            probs[8, 5] = 0.98
            with self.assertRaises(vision.ReplyTrackingMismatch):
                vision.match_position(self.frame, candidates, previous=previous,
                                      hands=(expected.blue, expected.orange))

    def test_match_position_tolerates_one_occluded_unchanged_square_but_not_two(self):
        previous = solver.from_table_code("G/---/eG-/l-L/CGe/C")
        expected = previous.next(solver.Move(1, 0))
        hands = expected.blue, expected.orange

        probs = sharp_probs(expected.board, conf=0.98)
        # Square 8 is unchanged (-WHALE) but heavily covered by portrait -> looks mostly empty (0.82), piece prob 0.12
        probs[8] = 0.006
        probs[8, 5] = 0.82
        probs[8, expected.board[8] + 5] = 0.12
        with patch.object(vision, "observe_board_probabilities", return_value=(probs, 3, 4.0)):
            self.assertEqual(
                vision.match_position(self.frame, [expected], previous=previous, hands=hands),
                expected,
            )
            # Two strongly contradicted unchanged squares must be rejected
            probs[2] = 0.006
            probs[2, 5] = 0.82
            probs[2, expected.board[2] + 5] = 0.12
            with self.assertRaises(vision.ReplyTrackingMismatch):
                vision.match_position(self.frame, [expected], previous=previous, hands=hands)

    def test_initial_read_accepts_endgame_without_reserves_and_requires_two_kings(self):
        board = (0, 0, solver.DOLPHIN, 0, 0, solver.KING, 0, -solver.KING,
                 0, solver.DOLPHIN, -solver.TURTLE, 0)
        probs = sharp_probs(board, conf=0.99)
        with (patch.object(vision, "is_ready", return_value=True),
              patch.object(vision, "hand_read", return_value=[]),
              patch.object(vision, "observe_board_probabilities", return_value=(probs, 3, 4.0))):
            self.assertEqual(vision.read_position(self.frame), solver.Position(board))

        # Missing opponent king must fail
        bad = sharp_probs((0, 0, 3, 0, 0, 1, 0, 0, 0, 3, -4, 0), conf=0.99)
        with (patch.object(vision, "is_ready", return_value=True),
              patch.object(vision, "hand_read", return_value=[]),
              patch.object(vision, "observe_board_probabilities", return_value=(bad, 3, 4.0))):
            with self.assertRaisesRegex(vision.VisionError, "隊長"):
                vision.read_position(self.frame)

    def test_diagnostics_recorder_creates_overlays_and_verified_zip(self):
        with tempfile.TemporaryDirectory(prefix="holodori-puka-diag-") as tmp:
            rec = diagnostics.RaftDiagnosticsRecorder(base=Path(tmp), label="unit")
            for i in range(3):
                rec.observe_frame(self.frame, timestamp=float(i))
            rec.event("reply_matched", rows=3, latency_ms=4.8, ll_gap=12.4)
            snap = rec.save_snapshot("lowconf_test", self.frame, rows=3,
                                     extra={"note": "C:/Users/alice/secret/path.png"}, cooldown=0.0)
            self.assertIsNotNone(snap)
            self.assertTrue((snap / "frame.jpg").is_file())
            self.assertTrue((snap / "overlay.jpg").is_file())
            self.assertTrue((snap / "details.json").is_file())
            self.assertTrue((snap / "prev-1.jpg").is_file())
            details = json.loads((snap / "details.json").read_text(encoding="utf-8"))
            self.assertNotIn("alice", json.dumps(details))
            archive = rec.finalize(status="completed")
            self.assertTrue(archive.is_file())
            with zipfile.ZipFile(archive) as zf:
                names = set(zf.namelist())
                self.assertIn("summary.json", names)
                self.assertIn("events.jsonl", names)
                self.assertTrue(any(n.endswith("overlay.jpg") for n in names))

    def test_offline_analyzer_processes_screenshot_and_builds_html_report(self):
        from tools import analyze_raft_vision

        with tempfile.TemporaryDirectory(prefix="holodori-puka-analyze-") as tmp:
            tmp_path = Path(tmp)
            img_path = tmp_path / "sample.png"
            cv2.imwrite(str(img_path), self.frame)
            out_dir = tmp_path / "out"
            report = analyze_raft_vision.analyze_path(
                img_path, out_dir, rows=3, save_all_overlays=True,
            )
            self.assertEqual(report["stats"]["ready_frames"], 1)
            self.assertTrue((out_dir / "report.json").is_file())
            self.assertTrue((out_dir / "report.html").is_file())
            self.assertTrue((out_dir / "overlays" / "sample.jpg").is_file())

    def test_overlay_ascii_label_and_reply_event_deduplication(self):
        self.assertEqual(diagnostics.ascii_label("部署鲸鱼 → B2"), "Drop Whale -> B2")
        self.assertEqual(diagnostics.ascii_label("尚未確認 D2 的棋帽"), "unconfirmed_hat(D2)")
        self.assertEqual(diagnostics.ascii_label("等待對方完成落子"), "waiting_opponent_move")
        self.assertNotIn("?", diagnostics.ascii_label("部署绿龟 → C3 | 等待提示移開後排棋帽"))

        with tempfile.TemporaryDirectory(prefix="holodori-puka-dedup-") as tmp:
            rec = diagnostics.RaftDiagnosticsRecorder(base=Path(tmp), label="dedup")
            for i in range(5):
                rec.event("reply_matched", rows=4, move="A1 → B1", latency_ms=5.0 + i, min_prob=0.989)
            # High-confidence rapid duplicates are collapsed to 1 log line, while all 5 latencies stay recorded.
            self.assertEqual(rec.event_count, 1)
            self.assertEqual(len(rec.latencies_ms), 5)
            # Low-confidence event is never dropped.
            rec.event("reply_matched", rows=4, move="A1 → B1", latency_ms=6.0, min_prob=0.72)
            self.assertEqual(rec.event_count, 2)

    def test_live_analyze_writes_zero_files_when_save_files_is_false(self):
        board = (0, 0, 0, 0, 0, solver.KING, -solver.KING, 0, 0, 0, 0, 0)
        pos = solver.Position(board)
        fake_inspection = {
            "scene": "board",
            "rows": 3,
            "ready": True,
            "latency_ms": 4.2,
            "board": board,
            "position": pos,
            "hands": [[], []],
            "full_inventory": False,
            "summary": {"min_prob": 0.99, "min_margin": 0.98, "worst_square": "A1", "worst_index": 0, "tiles": []},
        }

        class FakeWindow:
            def __init__(self, _stop):
                pass
            def capture(self):
                return np.zeros((vision.HEIGHT, vision.WIDTH, 3), dtype=np.uint8)
            def close(self):
                pass

        with tempfile.TemporaryDirectory(prefix="holodori-puka-nowrite-") as tmp:
            diag_root = Path(tmp) / "diagnostics"
            with (patch.object(sys, "path", [str(COMPONENT), *sys.path]),
                  patch.dict(sys.modules, {"win_window": type("M", (), {"GameWindow": FakeWindow})()}),
                  patch.object(diagnostics, "warmup_board_model", return_value=True),
                  patch.object(diagnostics, "warmup_native_search", return_value=True),
                  patch.object(diagnostics.vision, "inspect_frame", return_value=fake_inspection)):
                # Developer mode OFF (save_files=False): zero files and zero directories created.
                res_off = diagnostics.capture_and_inspect_live(base=diag_root, save_files=False)
                self.assertFalse(res_off["saved"])
                self.assertIsNone(res_off["directory"])
                self.assertIsNone(res_off["overlay"])
                self.assertIsNotNone(res_off["recommendation"])
                self.assertEqual(res_off["recommendation"]["move"], "B2 → C2")
                self.assertFalse(diag_root.exists())
                self.assertEqual(list(Path(tmp).rglob("*")), [])

                # Developer mode ON (save_files=True): creates inspect folder with frame, overlay, and details.
                res_on = diagnostics.capture_and_inspect_live(base=diag_root, save_files=True)
                self.assertTrue(res_on["saved"])
                self.assertTrue(res_on["overlay"].is_file())
                self.assertTrue((res_on["directory"] / "frame.jpg").is_file())
                self.assertTrue((res_on["directory"] / "details.json").is_file())


if __name__ == "__main__":
    unittest.main()
