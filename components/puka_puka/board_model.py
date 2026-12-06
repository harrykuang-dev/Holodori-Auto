"""Grid-context ONNX board recognition for 3x4 and 4x4 Raft Chess."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
from pathlib import Path
from threading import Lock
import time

import cv2
import numpy as np


MODEL_FILENAME = "raft-board.onnx"
HAT_H, HAT_W = 64, 128
DECK_SIZE = 64
MAX_TILES = 16
NUM_CLASSES = 11  # Piece codes -5..+5 mapped as index = piece + 5.

# Non-clipping hat crop rows: (y0, y1, half_width) centered at vision.point(i, rows=rows)[0].
HAT_BOXES = {
    3: (
        (38, 148, 122),
        (180, 290, 122),
        (338, 452, 126),
    ),
    4: (
        (30, 126, 108),
        (112, 218, 120),
        (208, 318, 122),
        (320, 438, 128),
    ),
}

DEFAULT_MIN_PROB = 0.85
DEFAULT_MIN_MARGIN = 0.55
FUSED_MIN_PROB = 0.82
FUSED_MIN_MARGIN = 0.50

_session = None
_session_lock = Lock()
_model_sha = None


@dataclass(frozen=True)
class BoardPrediction:
    probabilities: np.ndarray  # shape (rows * 4, 11), float32
    latency_ms: float


def model_path() -> Path:
    return Path(__file__).with_name(MODEL_FILENAME)


def model_sha256() -> str | None:
    global _model_sha
    if _model_sha is not None:
        return _model_sha
    path = model_path()
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    _model_sha = digest.hexdigest()
    return _model_sha


def session():
    """Return the cached ONNX Runtime CPU session, or None if unavailable."""
    global _session
    with _session_lock:
        if _session is not None:
            return _session or None
        path = model_path()
        if not path.is_file():
            logging.getLogger(__name__).error("Missing Raft board model: %s", path)
            _session = False
            return None
        try:
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = 4
            options.inter_op_num_threads = 1
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            _session = ort.InferenceSession(
                str(path),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
        except Exception:
            logging.getLogger(__name__).exception("Raft board model could not be loaded")
            _session = False
            return None
        return _session


def reset_session() -> None:
    """Clear the cached session (for unit tests)."""
    global _session, _model_sha
    with _session_lock:
        _session = None
        _model_sha = None


def warmup_board_model() -> bool:
    """Load and warm up the ONNX board model on synthetic arrays before play."""
    model = session()
    if model is None:
        return False
    hats = np.zeros((1, MAX_TILES, 3, HAT_H, HAT_W), dtype=np.uint8)
    decks = np.zeros((1, MAX_TILES, 3, DECK_SIZE, DECK_SIZE), dtype=np.uint8)
    mask = np.ones((1, MAX_TILES), dtype=np.float32)
    try:
        out, = model.run(["piece_probabilities"], {"hats": hats, "decks": decks, "row_mask": mask})
    except Exception:
        logging.getLogger(__name__).exception("Raft board model warmup failed")
        return False
    return out.shape == (1, MAX_TILES, NUM_CLASSES) and bool(np.isfinite(out).all())


def hat_box(index: int, rows: int, x: int) -> tuple[int, int, int, int]:
    """Return (x0, y0, x1, y1) hat crop bounds in canonical 1626x915 coordinates."""
    y0, y1, dx = HAT_BOXES[rows][index // 4]
    return x - dx, y0, x + dx, y1


def extract_board_inputs(frame: np.ndarray, rows: int, *, point_fn, tile_fn):
    """Build padded (1, 16, ...) uint8 RGB hat/deck tensors and float32 row_mask."""
    hats = np.zeros((1, MAX_TILES, 3, HAT_H, HAT_W), dtype=np.uint8)
    decks = np.zeros((1, MAX_TILES, 3, DECK_SIZE, DECK_SIZE), dtype=np.uint8)
    mask = np.zeros((1, MAX_TILES), dtype=np.float32)
    for index in range(rows * 4):
        x, _ = point_fn(index, rows=rows)
        x0, y0, x1, y1 = hat_box(index, rows, x)
        hat_bgr = cv2.resize(frame[y0:y1, x0:x1], (HAT_W, HAT_H), interpolation=cv2.INTER_AREA)
        deck_bgr = cv2.resize(tile_fn(frame, index, rows=rows), (DECK_SIZE, DECK_SIZE),
                              interpolation=cv2.INTER_AREA)
        hats[0, index] = hat_bgr[:, :, ::-1].transpose(2, 0, 1)
        decks[0, index] = deck_bgr[:, :, ::-1].transpose(2, 0, 1)
        mask[0, index] = 1.0
    return hats, decks, mask


def predict_probabilities(frame: np.ndarray, rows: int, *, point_fn, tile_fn) -> BoardPrediction | None:
    """Run grid-context inference and return (rows*4, 11) piece probabilities + latency ms."""
    model = session()
    if model is None:
        return None
    started = time.perf_counter()
    hats, decks, mask = extract_board_inputs(frame, rows, point_fn=point_fn, tile_fn=tile_fn)
    try:
        probabilities, = model.run(
            ["piece_probabilities"],
            {"hats": hats, "decks": decks, "row_mask": mask},
        )
    except Exception:
        logging.getLogger(__name__).exception("Raft board model could not read the frame")
        return None
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if probabilities.shape != (1, MAX_TILES, NUM_CLASSES) or not np.isfinite(probabilities).all():
        return None
    active = np.ascontiguousarray(probabilities[0, :rows * 4], dtype=np.float32)
    return BoardPrediction(active, elapsed_ms)


def decode_probabilities(
    probs: np.ndarray,
    *,
    min_prob: float = DEFAULT_MIN_PROB,
    min_margin: float = DEFAULT_MIN_MARGIN,
) -> tuple[int | None, ...]:
    """Decode (N, 11) probabilities using both confidence and top1-top2 margin."""
    order = np.argsort(-probs, axis=1)
    top1_idx = order[:, 0]
    top2_idx = order[:, 1]
    rows_idx = np.arange(len(probs))
    top1 = probs[rows_idx, top1_idx]
    top2 = probs[rows_idx, top2_idx]
    margins = top1 - top2
    return tuple(
        int(idx) - 5 if (p >= min_prob and m >= min_margin) else None
        for idx, p, m in zip(top1_idx, top1, margins)
    )


def fuse_probabilities(
    prob_sequence,
    *,
    min_prob: float = FUSED_MIN_PROB,
    min_margin: float = FUSED_MIN_MARGIN,
    min_agreement: float = 0.75,
) -> tuple[tuple[int | None, ...], np.ndarray]:
    """Fuse multi-frame (K, N, 11) probabilities in log-space and verify consistency."""
    stack = np.asarray(prob_sequence, dtype=np.float32)
    if stack.ndim != 3 or stack.shape[0] == 0:
        raise ValueError("Expected non-empty (K, N, 11) probability stack")
    mean_log = np.log(np.clip(stack, 1e-6, 1.0)).mean(axis=0)
    shifted = mean_log - mean_log.max(axis=1, keepdims=True)
    exp_vals = np.exp(shifted)
    fused = (exp_vals / exp_vals.sum(axis=1, keepdims=True)).astype(np.float32)

    frame_top1 = stack.argmax(axis=2)  # (K, N)
    fused_top1 = fused.argmax(axis=1)  # (N,)
    agreement = (frame_top1 == fused_top1[None, :]).mean(axis=0)

    raw = decode_probabilities(fused, min_prob=min_prob, min_margin=min_margin)
    board = tuple(
        piece if (piece is not None and agree >= min_agreement) else None
        for piece, agree in zip(raw, agreement)
    )
    return board, fused


def summarize_probabilities(probs: np.ndarray, *, square_fn) -> dict:
    """Build a compact diagnostic summary of per-tile top-3 classes, probabilities, and margins."""
    order = np.argsort(-probs, axis=1)
    tiles = []
    min_prob = 1.0
    min_margin = 1.0
    worst_index = 0
    for idx in range(len(probs)):
        top = order[idx, :3]
        p1 = float(probs[idx, top[0]])
        p2 = float(probs[idx, top[1]])
        p3 = float(probs[idx, top[2]])
        margin = p1 - p2
        if p1 < min_prob:
            min_prob = p1
            worst_index = idx
        if margin < min_margin:
            min_margin = margin
        tiles.append({
            "index": idx,
            "square": square_fn(idx),
            "piece": int(top[0]) - 5,
            "prob": round(p1, 5),
            "top2_piece": int(top[1]) - 5,
            "top2_prob": round(p2, 5),
            "top3_piece": int(top[2]) - 5,
            "top3_prob": round(p3, 5),
            "margin": round(margin, 5),
        })
    return {
        "min_prob": round(min_prob, 5),
        "min_margin": round(min_margin, 5),
        "worst_index": worst_index,
        "worst_square": square_fn(worst_index) if tiles else "",
        "tiles": tiles,
    }
