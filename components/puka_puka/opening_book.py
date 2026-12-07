"""Offline opening & proven winning-strategy book for 3×4 and 4×4 Raft Chess."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import struct
import threading
import zlib

import numpy as np

from solver import Move, Position, moves, terminal


BOOK_FILENAME = "raft-book.bin"
BOOK_MAGIC = b"RFTB"
BOOK_VERSION = 1
BOOK_WIN_SOURCE = "離線必勝庫"
BOOK_OPENING_SOURCE = "離線開局庫"
_HEADER = struct.Struct("<4sHHI4x")
_PROVEN_FLAG = 0x8000
_DEPTH_MASK = 0x7FFF

_BOOK_LOCK = threading.Lock()
_LOADED_BOOK = None


def book_path() -> Path:
    return Path(__file__).resolve().with_name(BOOK_FILENAME)


def encode_key(position: Position) -> tuple[int, int]:
    """Encode Position as (board_u64, meta_u32) matching native_search.encode()."""
    n = len(position.board)
    if n not in (12, 16) or position.turn not in (1, -1):
        raise ValueError("Expected a 3x4 or 4x4 Raft position with a valid turn")
    row_idx = 1 if n == 16 else 0
    board = 0
    for square, piece in enumerate(position.board):
        kind = abs(piece)
        if kind:
            side = int(piece < 0)
            board |= (kind | (side << 3)) << (4 * square)
    meta = int(position.turn < 0) | (row_idx << 31)
    for side, hand in enumerate((position.blue, position.orange)):
        counts = Counter(hand)
        for kind, count in counts.items():
            meta |= count << (1 + 15 * side + 3 * (kind - 1))
    return board, meta


def encode_action(move: Move) -> int:
    source = move.source if move.source >= 0 else 16 - move.source
    return (source << 4) | move.target


def decode_action(action: int) -> Move:
    source = int(action) >> 4
    return Move(source if source < 16 else 16 - source, int(action) & 15)


def mirror_position(position: Position) -> Position:
    """Vertically flip rows (row r <-> rows - 1 - r); Raft Chess rules are vertically symmetric."""
    rows = position.rows
    flipped = []
    for r in range(rows - 1, -1, -1):
        flipped.extend(position.board[r * 4 : (r + 1) * 4])
    return Position(tuple(flipped), position.blue, position.orange, position.turn)


def mirror_move(move: Move, rows: int) -> Move:
    def flip_sq(sq: int) -> int:
        r, c = divmod(sq, 4)
        return (rows - 1 - r) * 4 + c

    src = flip_sq(move.source) if move.source >= 0 else move.source
    return Move(src, flip_sq(move.target))


def save_book(path: Path, entries: dict[tuple[int, int], tuple[int, bool, int]]) -> int:
    """Write entries {(board_u64, meta_u32): (action_u16, is_proven, plies_or_depth)} to zlib binary."""
    items = sorted(entries.items(), key=lambda kv: (kv[0][1], kv[0][0]))
    n = len(items)
    boards = np.empty(n, dtype="<u8")
    metas = np.empty(n, dtype="<u4")
    actions = np.empty(n, dtype="<u2")
    infos = np.empty(n, dtype="<u2")
    for i, ((board, meta), (action, is_proven, depth)) in enumerate(items):
        boards[i] = board
        metas[i] = meta
        actions[i] = action
        infos[i] = (_PROVEN_FLAG if is_proven else 0) | (min(int(depth), _DEPTH_MASK))
    raw = b"".join((
        _HEADER.pack(BOOK_MAGIC, BOOK_VERSION, 0, n),
        boards.tobytes(),
        metas.tobytes(),
        actions.tobytes(),
        infos.tobytes(),
    ))
    compressed = zlib.compress(raw, level=9)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(compressed)
    return n


class OpeningBook:
    """Compact sorted-array offline book with O(log N) lookup and vertical symmetry support."""

    def __init__(self, boards: np.ndarray, metas: np.ndarray, actions: np.ndarray, infos: np.ndarray):
        self.boards = boards
        self.metas = metas
        self.actions = actions
        self.infos = infos

    @property
    def size(self) -> int:
        return int(len(self.boards))

    @classmethod
    def load(cls, path: Path) -> "OpeningBook":
        raw = zlib.decompress(path.read_bytes())
        if len(raw) < _HEADER.size:
            raise ValueError("Corrupt Raft opening book header")
        magic, version, _flags, count = _HEADER.unpack_from(raw, 0)
        if magic != BOOK_MAGIC or version != BOOK_VERSION:
            raise ValueError(f"Unsupported Raft opening book format: {magic!r} v{version}")
        offset = _HEADER.size
        expected_len = offset + count * (8 + 4 + 2 + 2)
        if len(raw) != expected_len:
            raise ValueError(f"Raft opening book length mismatch: {len(raw)} != {expected_len}")
        boards = np.frombuffer(raw, dtype="<u8", count=count, offset=offset).copy()
        offset += count * 8
        metas = np.frombuffer(raw, dtype="<u4", count=count, offset=offset).copy()
        offset += count * 4
        actions = np.frombuffer(raw, dtype="<u2", count=count, offset=offset).copy()
        offset += count * 2
        infos = np.frombuffer(raw, dtype="<u2", count=count, offset=offset).copy()
        return cls(boards, metas, actions, infos)

    def _raw_lookup(self, board: int, meta: int) -> tuple[int, bool, int] | None:
        if len(self.metas) == 0:
            return None
        meta_val = np.uint32(meta)
        lo = int(np.searchsorted(self.metas, meta_val, side="left"))
        if lo >= len(self.metas) or self.metas[lo] != meta_val:
            return None
        hi = int(np.searchsorted(self.metas, meta_val, side="right"))
        board_val = np.uint64(board)
        rel = int(np.searchsorted(self.boards[lo:hi], board_val, side="left"))
        idx = lo + rel
        if idx >= hi or self.boards[idx] != board_val:
            return None
        action = int(self.actions[idx])
        info = int(self.infos[idx])
        return action, bool(info & _PROVEN_FLAG), int(info & _DEPTH_MASK)

    def lookup(self, position: Position, history=()):
        """Return (outcome, plies_or_depth, [move], source) if position (or its mirror) is in book."""
        if len(position.board) not in (12, 16) or terminal(position) is not None:
            return None
        try:
            board, meta = encode_key(position)
        except ValueError:
            return None

        mirrored = False
        hit = self._raw_lookup(board, meta)
        if hit is None:
            m_pos = mirror_position(position)
            m_board, m_meta = encode_key(m_pos)
            hit = self._raw_lookup(m_board, m_meta)
            if hit is None:
                return None
            mirrored = True

        action, is_proven, depth = hit
        move = decode_action(action)
        if mirrored:
            move = mirror_move(move, position.rows)

        # Verify legality and avoid triggering a 3-fold repetition draw against history.
        if move not in set(moves(position)):
            return None
        child = position.next(move)
        if history and terminal(child) is None:
            reps = Counter(history)
            reps[position] += 1
            if reps[child] >= 2:
                return None

        if is_proven:
            return 1, depth, [move], BOOK_WIN_SOURCE
        return None, depth, [move], BOOK_OPENING_SOURCE


def get_book() -> OpeningBook | None:
    """Load the bundled offline book lazily (cached in-process)."""
    global _LOADED_BOOK
    with _BOOK_LOCK:
        if _LOADED_BOOK is None:
            path = book_path()
            if path.is_file():
                try:
                    _LOADED_BOOK = OpeningBook.load(path)
                except Exception:
                    _LOADED_BOOK = False
            else:
                _LOADED_BOOK = False
        return _LOADED_BOOK if isinstance(_LOADED_BOOK, OpeningBook) else None


def reload_book() -> OpeningBook | None:
    """Force reload of the offline book (useful after rebuilding during development/tests)."""
    global _LOADED_BOOK
    with _BOOK_LOCK:
        _LOADED_BOOK = None
    return get_book()


def lookup(position: Position, history=()):
    book = get_book()
    return book.lookup(position, history) if book is not None else None
