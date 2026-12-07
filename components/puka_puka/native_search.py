"""3×4 and 4×4 Raft Chess native search using packed bitboards, 2-bucket TT, PVS, and Numba."""
from __future__ import annotations

from collections import Counter
import ctypes
import hashlib
import os
from pathlib import Path
import shutil
import sys
import threading
import time


def _configure_numba_cache() -> None:
    if os.environ.get("NUMBA_CACHE_DIR"):
        return
    try:
        src_path = Path(__file__).resolve()
        digest = hashlib.sha256(src_path.read_bytes()).hexdigest()[:12]
        py_tag = f"py{sys.version_info.major}{sys.version_info.minor}"
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.cwd())))
        cache_root = base / "Holodori-Auto" / "puka_puka" / "numba_cache"
        target = cache_root / f"{py_tag}-{digest}"
        target.mkdir(parents=True, exist_ok=True)
        os.environ["NUMBA_CACHE_DIR"] = str(target)
        siblings = sorted(
            (p for p in cache_root.iterdir() if p.is_dir() and p != target),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in siblings[1:]:
            shutil.rmtree(stale, ignore_errors=True)
    except OSError:
        pass


_configure_numba_cache()

from llvmlite import ir as _llvm_ir
from numba import njit, objmode, types as _nb_types
from numba.extending import intrinsic as _nb_intrinsic
import numpy as np

from solver import KING_ADVANCE, MATERIAL, MATE, Move, destinations


UNRANKED = MATE + 1
MAX_ACTIONS = 16 * (8 + 5)
ACTION_MASK = 511
MAX_DEPTH = 127  # The transposition table reserves seven bits for the horizon.
MATE_THRESHOLD = MATE - MAX_DEPTH - 2
TT_BUCKETS = 1 << 19  # 524,288 buckets × 2 slots = 1,048,576 entries (~22 MB)
TT_SLOTS = TT_BUCKETS * 2

PIECE_VALUES = np.array(MATERIAL, dtype=np.int64)
KING_VALUES = np.array(KING_ADVANCE, dtype=np.int64)
POPCOUNT16 = np.array([bin(i).count("1") for i in range(65536)], dtype=np.int8)

# Indexed by [row_idx (0=3x4, 1=4x4), side (0=Blue, 1=Orange), kind (1..5), square (0..15)]
STEPS = np.full((2, 2, 6, 16, 8), -1, dtype=np.int8)
ATTACKS = np.zeros((2, 2, 6, 16), dtype=np.uint32)
for _row_idx, _rows in enumerate((3, 4)):
    _n_sq = _rows * 4
    for _side, _sign in enumerate((1, -1)):
        for _kind in range(1, 6):
            for _square in range(_n_sq):
                _targets = destinations(_square, _kind, _sign, _rows)
                STEPS[_row_idx, _side, _kind, _square, :len(_targets)] = _targets
                ATTACKS[_row_idx, _side, _kind, _square] = sum(1 << t for t in _targets)


_REAL_MONOTONIC = time.monotonic
_HAS_WIN32_CLOCK = False
_CLOCK_ADDR = np.uint64(0)
if sys.platform == "win32":
    try:
        _get_tick_count64 = ctypes.windll.kernel32.GetTickCount64
        _get_tick_count64.restype = ctypes.c_uint64
        _get_tick_count64.argtypes = []
        _CLOCK_ADDR = np.uint64(ctypes.cast(_get_tick_count64, ctypes.c_void_p).value)
        _HAS_WIN32_CLOCK = bool(_CLOCK_ADDR)
    except Exception:
        _get_tick_count64 = None
else:
    _get_tick_count64 = None


@_nb_intrinsic
def _call_u64_fn(typingctx, addr):
    sig = _nb_types.uint64(_nb_types.uint64)

    def codegen(context, builder, signature, args):
        fn_ty = _llvm_ir.FunctionType(_llvm_ir.IntType(64), ())
        fn_ptr = builder.inttoptr(args[0], fn_ty.as_pointer())
        return builder.call(fn_ptr, ())

    return sig, codegen


@njit(inline="always", cache=True)
def _now_ms(clock_addr):
    return _call_u64_fn(clock_addr)


@njit(inline="always", cache=True)
def _piece_at(board, square):
    return np.int64((board >> np.uint64(4 * square)) & np.uint64(15))


@njit(inline="always", cache=True)
def _hand_shift(side, kind):
    return 1 + 15 * side + 3 * (kind - 1)


def encode(position):
    """Encode a canonical 3×4 or 4×4 Position as board, meta (turn+hands+rows), and king squares."""
    n = len(position.board)
    if n not in (12, 16) or position.turn not in (1, -1):
        raise ValueError("Expected a 3x4 or 4x4 Raft position with a valid turn")
    row_idx = 1 if n == 16 else 0
    board = 0
    kings = [16, 16]
    for square, piece in enumerate(position.board):
        kind = abs(piece)
        if kind > 5:
            raise ValueError("Invalid Raft piece")
        side = int(piece < 0)
        if kind:
            board |= (kind | (side << 3)) << (4 * square)
        if kind == 1:
            if kings[side] < 16:
                raise ValueError("Duplicate Raft king")
            kings[side] = square
    meta = int(position.turn < 0) | (row_idx << 31)
    for side, hand in enumerate((position.blue, position.orange)):
        if tuple(sorted(hand)) != tuple(hand):
            raise ValueError("Expected a sorted Raft hand")
        for kind, count in Counter(hand).items():
            if not 1 <= kind <= 5 or count > 7:
                raise ValueError("Invalid Raft hand")
            meta |= count << (1 + 15 * side + 3 * (kind - 1))
    return np.uint64(board), np.int64(meta), kings[0], kings[1]


def _decode(action):
    source = int(action) >> 4
    return Move(source if source < 16 else 16 - source, int(action) & 15)


@njit(cache=True)
def _available(board, meta, row_idx, actions):
    active = meta & 1
    owned = active << 3
    num_squares = 12 + (row_idx << 2)
    count = 0
    for source in range(num_squares):
        piece = _piece_at(board, source)
        if not piece or (piece & 8) != owned:
            continue
        kind = piece & 7
        for i in range(8):
            target = STEPS[row_idx, active, kind, source, i]
            if target < 0:
                break
            destination = _piece_at(board, target)
            if not destination or (destination & 8) != owned:
                actions[count] = (source << 4) | target
                count += 1
    for kind in range(1, 6):
        if (meta >> _hand_shift(active, kind)) & 7:
            drop_src = (16 + kind) << 4
            for target in range(num_squares):
                if not _piece_at(board, target):
                    actions[count] = drop_src | target
                    count += 1
    return count


@njit(cache=True)
def _ordered(board, meta, row_idx, enemy_king, actions, preferred, killer0, killer1, hist_heur):
    count = _available(board, meta, row_idx, actions)
    active = meta & 1
    goal = 3 * (1 - active)
    enemy_king_bit = np.uint32(1 << enemy_king) if enemy_king < 16 else np.uint32(0)
    for index in range(count):
        action = actions[index]
        source = action >> 4
        target = action & 15
        captured = _piece_at(board, target) & 7
        if source < 16:
            kind = _piece_at(board, source) & 7
            is_drop = False
        else:
            kind = source - 16
            is_drop = True
        reaches_goal = (target & 3) == goal
        is_promo = (not is_drop) and kind == 4 and reaches_goal
        moved_kind = 5 if is_promo else kind
        gives_check = (ATTACKS[row_idx, active, moved_kind, target] & enemy_king_bit) != 0

        if action == preferred:
            priority = 1_000_000
        elif captured == 1:
            priority = 900_000
        elif kind == 1 and reaches_goal:
            priority = 800_000
        elif captured != 0:
            priority = 550_000 + PIECE_VALUES[captured] * 16 - PIECE_VALUES[kind] + (50_000 if gives_check else 0)
        elif is_promo:
            priority = 500_000 + (50_000 if gives_check else 0)
        elif gives_check:
            priority = 400_000
        elif action == killer0:
            priority = 320_000
        elif action == killer1:
            priority = 300_000
        else:
            col = target & 3
            advance = 3 - col if active else col
            priority = np.int64(hist_heur[active, action]) + advance * 4 + (8 if not is_drop else 0)

        destination = index
        while destination and (actions[destination - 1] >> 9) < priority:
            actions[destination] = actions[destination - 1]
            destination -= 1
        actions[destination] = (priority << 9) | action
    return count


@njit(inline="always", cache=True)
def _child(board, meta, blue_king, orange_king, action):
    side = meta & 1
    source, target = action >> 4, action & 15
    captured = _piece_at(board, target)
    if source >= 16:
        kind = source - 16
        piece = (side << 3) | kind
        meta -= 1 << _hand_shift(side, kind)
    else:
        piece = _piece_at(board, source)
        kind = piece & 7
        board &= ~(np.uint64(15) << np.uint64(4 * source))
        captured_kind = captured & 7
        if captured_kind == 1:
            if side:
                blue_king = 16
            else:
                orange_king = 16
        elif captured_kind:
            meta += 1 << _hand_shift(side, min(captured_kind, 4))
        if kind == 4 and (target & 3) == 3 * (1 - side):
            piece += 1
    if kind == 1:
        if side:
            orange_king = target
        else:
            blue_king = target
    shift = np.uint64(4 * target)
    board = (board & ~(np.uint64(15) << shift)) | (np.uint64(piece) << shift)
    return board, meta ^ 1, blue_king, orange_king


@njit(inline="always", cache=True)
def _terminal(meta, blue_king, orange_king):
    side = meta & 1
    own, enemy = (orange_king, blue_king) if side else (blue_king, orange_king)
    if own == 16:
        return -1
    if enemy == 16 or (own & 3) == 3 * (1 - side):
        return 1
    return 0


@njit(cache=True)
def _evaluate(board, meta, row_idx, blue_king, orange_king):
    active = meta & 1
    num_squares = 12 + (row_idx << 2)
    occ_blue = np.uint32(0)
    occ_orange = np.uint32(0)
    for square in range(num_squares):
        piece = _piece_at(board, square)
        if piece:
            if piece & 8:
                occ_orange |= np.uint32(1 << square)
            else:
                occ_blue |= np.uint32(1 << square)

    score = 0
    threatened = False
    blue_king_bit = np.uint32(1 << blue_king)
    orange_king_bit = np.uint32(1 << orange_king)
    not_blue = (~occ_blue) & np.uint32(0xFFFF)
    not_orange = (~occ_orange) & np.uint32(0xFFFF)
    for square in range(num_squares):
        piece = _piece_at(board, square)
        if not piece:
            continue
        side = piece >> 3
        kind = piece & 7
        atk = ATTACKS[row_idx, side, kind, square]
        enemy_bit = blue_king_bit if side else orange_king_bit
        if atk & enemy_bit:
            if side == active:
                return MATE
            threatened = True

        col = square & 3
        advance = 3 - col if side else col
        if kind == 1:
            value = KING_VALUES[advance]
        else:
            valid_mask = atk & (not_orange if side else not_blue)
            mobility = np.int64(POPCOUNT16[valid_mask])
            value = PIECE_VALUES[kind] + 9 * mobility + 12 * advance
        score += -value if side else value

    for kind in range(1, 6):
        blue = (meta >> _hand_shift(0, kind)) & 7
        orange = (meta >> _hand_shift(1, kind)) & 7
        score += PIECE_VALUES[kind] * (blue - orange)
    return (-score if active else score) - (75 if threatened else 0)


@njit(inline="always", cache=True)
def _mix(value):
    value = (value ^ (value >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    value = (value ^ (value >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return value ^ (value >> np.uint64(31))


@njit(inline="always", cache=True)
def _position_hash(board, meta):
    return _mix(board ^ (np.uint64(meta) * np.uint64(0x9E3779B97F4A7C15)))


@njit(inline="always", cache=True)
def _history_slot(board, meta, hashed, history):
    boards, metas, counts = history
    mask = len(counts) - 1
    index = np.int64(hashed & np.uint64(mask))
    while counts[index] and (boards[index] != board or metas[index] != meta):
        index = (index + 1) & mask
    return index


@njit
def _expired_py(deadline):
    with objmode(now="float64"):
        now = time.monotonic()
    return now >= deadline


@njit(cache=True)
def _visit(root_board, root_meta, row_idx, root_blue, root_orange, root_rem, root_ply, root_alpha, root_beta,
           history, path, table, tt_gen, scratch, killers, hist_heur,
           clock, deadline_ms, abort_flag, clock_addr, stack):
    """Iterative explicit-stack PVS search (cache-safe under Numba on Windows x64)."""
    (s_board, s_meta, s_bking, s_oking, s_rem, s_ply, s_alpha, s_beta,
     s_orig_alpha, s_best, s_best_action, s_legal, s_idx, s_attempt,
     s_count, s_slot0, s_stage) = stack
    path_boards, path_metas = path
    tt_keys, tt_metas, tt_words, tt_gens = table
    bucket_mask = (len(tt_words) >> 1) - 1

    sp = 0
    s_board[0] = root_board
    s_meta[0] = root_meta
    s_bking[0] = root_blue
    s_oking[0] = root_orange
    s_rem[0] = root_rem
    s_ply[0] = root_ply
    s_alpha[0] = root_alpha
    s_beta[0] = root_beta
    s_stage[0] = 0

    ret_val = np.int64(0)
    returning = False

    while True:
        if returning:
            sp -= 1
            if sp < 0:
                return ret_val
            if ret_val == UNRANKED:
                return UNRANKED

            idx = s_idx[sp]
            attempt = s_attempt[sp]
            alpha = s_alpha[sp]
            beta = s_beta[sp]
            ply = s_ply[sp]
            board = s_board[sp]
            meta = s_meta[sp]
            score = -ret_val

            if idx > 0 and attempt == 0 and alpha < score < beta:
                s_attempt[sp] = 1
                action = scratch[ply, idx] & ACTION_MASK
                child, child_meta, child_blue, child_orange = _child(
                    board, meta, s_bking[sp], s_oking[sp], action
                )
                nxt = sp + 1
                s_board[nxt] = child
                s_meta[nxt] = child_meta
                s_bking[nxt] = child_blue
                s_oking[nxt] = child_orange
                s_rem[nxt] = s_rem[sp] - 1
                s_ply[nxt] = ply + 1
                s_alpha[nxt] = -beta
                s_beta[nxt] = -alpha
                s_stage[nxt] = 0
                sp = nxt
                returning = False
                continue

            action = scratch[ply, idx] & ACTION_MASK
            best = s_best[sp]
            best_action = s_best_action[sp]
            if score > best:
                best = score
                best_action = action
                s_best[sp] = best
                s_best_action[sp] = best_action

            cutoff = False
            if best >= beta:
                target = action & 15
                if (_piece_at(board, target) & 7) == 0:
                    if killers[ply, 0] != action:
                        killers[ply, 1] = killers[ply, 0]
                        killers[ply, 0] = action
                    active = meta & 1
                    rem = s_rem[sp]
                    bonus = rem * rem
                    new_val = hist_heur[active, action] + bonus
                    if new_val > 200_000:
                        for a in range(512):
                            hist_heur[active, a] >>= 1
                        new_val = hist_heur[active, action] + bonus
                    hist_heur[active, action] = new_val
                cutoff = True
            elif best > alpha:
                alpha = best
                s_alpha[sp] = alpha

            next_idx = idx + 1
            if (not cutoff) and next_idx < s_legal[sp]:
                s_idx[sp] = next_idx
                s_attempt[sp] = 0
                next_action = scratch[ply, next_idx] & ACTION_MASK
                child, child_meta, child_blue, child_orange = _child(
                    board, meta, s_bking[sp], s_oking[sp], next_action
                )
                nxt = sp + 1
                s_board[nxt] = child
                s_meta[nxt] = child_meta
                s_bking[nxt] = child_blue
                s_oking[nxt] = child_orange
                s_rem[nxt] = s_rem[sp] - 1
                s_ply[nxt] = ply + 1
                s_alpha[nxt] = -alpha - 1
                s_beta[nxt] = -alpha
                s_stage[nxt] = 0
                sp = nxt
                returning = False
                continue

            # Store into 2-bucket TT when clean (not repetition-tainted and not an exact-0 draw score).
            if s_count[sp] == 0 and best != 0 and best_action >= 0:
                rem = s_rem[sp]
                bound = 0 if best <= s_orig_alpha[sp] else 2 if best >= beta else 1
                stored = best
                if best >= MATE - 128:
                    stored += ply
                elif best <= -MATE + 128:
                    stored -= ply
                word = (best_action + 1) | (rem << 9) | (bound << 16) | ((stored + MATE) << 18)
                slot0 = s_slot0[sp]
                slot1 = slot0 + 1
                meta_u32 = np.uint32(meta & 0xFFFFFFFF)
                if tt_gens[slot0] == tt_gen and tt_keys[slot0] == board and tt_metas[slot0] == meta_u32:
                    if rem >= ((tt_words[slot0] >> 9) & 127) or bound == 1:
                        tt_words[slot0] = word
                elif tt_gens[slot1] == tt_gen and tt_keys[slot1] == board and tt_metas[slot1] == meta_u32:
                    if rem >= ((tt_words[slot1] >> 9) & 127) or bound == 1:
                        tt_words[slot1] = word
                elif tt_gens[slot0] != tt_gen or rem >= ((tt_words[slot0] >> 9) & 127):
                    if tt_gens[slot0] == tt_gen:
                        tt_keys[slot1] = tt_keys[slot0]
                        tt_metas[slot1] = tt_metas[slot0]
                        tt_words[slot1] = tt_words[slot0]
                        tt_gens[slot1] = tt_gen
                    tt_keys[slot0] = board
                    tt_metas[slot0] = meta_u32
                    tt_words[slot0] = word
                    tt_gens[slot0] = tt_gen
                else:
                    tt_keys[slot1] = board
                    tt_metas[slot1] = meta_u32
                    tt_words[slot1] = word
                    tt_gens[slot1] = tt_gen

            ret_val = best
            returning = True
            continue

        board = s_board[sp]
        meta = s_meta[sp]
        blue_king = s_bking[sp]
        orange_king = s_oking[sp]
        remaining = s_rem[sp]
        ply = s_ply[sp]
        alpha = s_alpha[sp]
        beta = s_beta[sp]

        clock[0] += 1
        if (clock[0] & 4095) == 0:
            if abort_flag[0] != 0 or _now_ms(clock_addr) >= deadline_ms:
                return UNRANKED

        outcome = _terminal(meta, blue_king, orange_king)
        if outcome:
            ret_val = outcome * (MATE - ply)
            returning = True
            continue

        hashed = _position_hash(board, meta)
        count = history[2][_history_slot(board, meta, hashed, history)]
        if count >= 2:
            ret_val = 0
            returning = True
            continue
        rep_draw = False
        for previous in range(ply - 1, -1, -1):
            if path_boards[previous] == board and path_metas[previous] == meta:
                count += 1
                if count >= 2:
                    rep_draw = True
                    break
        if rep_draw:
            ret_val = 0
            returning = True
            continue

        if remaining == 0:
            score = _evaluate(board, meta, row_idx, blue_king, orange_king)
            ret_val = MATE - ply - 1 if score == MATE else score
            returning = True
            continue

        lo_mate = -MATE + ply
        hi_mate = MATE - ply - 1
        if alpha < lo_mate:
            alpha = lo_mate
            if alpha >= beta:
                ret_val = alpha
                returning = True
                continue
        if beta > hi_mate:
            beta = hi_mate
            if alpha >= beta:
                ret_val = beta
                returning = True
                continue

        slot0 = np.int64(hashed & np.uint64(bucket_mask)) << 1
        slot1 = slot0 + 1
        meta_u32 = np.uint32(meta & 0xFFFFFFFF)
        preferred = -1
        hit_word = np.int64(0)
        if tt_gens[slot0] == tt_gen and tt_keys[slot0] == board and tt_metas[slot0] == meta_u32:
            hit_word = tt_words[slot0]
        elif tt_gens[slot1] == tt_gen and tt_keys[slot1] == board and tt_metas[slot1] == meta_u32:
            hit_word = tt_words[slot1]

        if hit_word:
            preferred = (hit_word & ACTION_MASK) - 1
            if count == 0:
                stored_depth = (hit_word >> 9) & 127
                cached = (hit_word >> 18) - MATE
                if cached != 0:
                    is_mate_bound = abs(cached) >= MATE_THRESHOLD
                    if stored_depth >= remaining or (is_mate_bound and stored_depth >= (MATE - abs(cached))):
                        if cached >= MATE - 128:
                            cached -= ply
                        elif cached <= -MATE + 128:
                            cached += ply
                        bound = (hit_word >> 16) & 3
                        if bound == 1 or (bound == 2 and cached >= beta) or (bound == 0 and cached <= alpha):
                            ret_val = cached
                            returning = True
                            continue

        active = meta & 1
        enemy_king = blue_king if active else orange_king
        actions = scratch[ply]
        legal = _ordered(board, meta, row_idx, enemy_king, actions, preferred,
                         killers[ply, 0], killers[ply, 1], hist_heur)
        if not legal:
            ret_val = 0
            returning = True
            continue

        path_boards[ply] = board
        path_metas[ply] = meta
        s_alpha[sp] = alpha
        s_beta[sp] = beta
        s_orig_alpha[sp] = alpha
        s_best[sp] = -MATE
        s_best_action[sp] = -1
        s_legal[sp] = legal
        s_idx[sp] = 0
        s_attempt[sp] = 0
        s_count[sp] = count
        s_slot0[sp] = slot0
        s_stage[sp] = 1

        action0 = actions[0] & ACTION_MASK
        child, child_meta, child_blue, child_orange = _child(board, meta, blue_king, orange_king, action0)
        nxt = sp + 1
        s_board[nxt] = child
        s_meta[nxt] = child_meta
        s_bking[nxt] = child_blue
        s_oking[nxt] = child_orange
        s_rem[nxt] = remaining - 1
        s_ply[nxt] = ply + 1
        s_alpha[nxt] = -beta
        s_beta[nxt] = -alpha
        s_stage[nxt] = 0
        sp = nxt
        returning = False


@njit(nogil=True, cache=True)
def _iterations(board, meta, row_idx, blue, orange,
                history_boards, history_metas, history_counts,
                start_ms, deadline_ms, soft_ms,
                max_depth, table, tt_gen, abort_flag, clock_addr):
    stack_cap = max_depth + 4
    visit_stack = (
        np.empty(stack_cap, np.uint64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int64),
        np.empty(stack_cap, np.int8),
    )
    chosen = np.empty(MAX_ACTIONS, np.int64)
    clock = np.zeros(1, np.int64)
    outcome = _terminal(meta, blue, orange)
    if outcome:
        return 0, outcome * MATE, chosen[:0], clock[0]

    capacity = 1
    while capacity <= 2 * len(history_counts):
        capacity *= 2
    history = (np.empty(capacity, np.uint64), np.empty(capacity, np.int64),
               np.zeros(capacity, np.int64))
    root_hash = _position_hash(board, meta)
    for index in range(len(history_counts)):
        previous, previous_meta = history_boards[index], history_metas[index]
        count = history_counts[index]
        hashed = _position_hash(previous, previous_meta)
        slot = _history_slot(previous, previous_meta, hashed, history)
        history[0][slot] = previous
        history[1][slot] = previous_meta
        history[2][slot] = count
    if history[2][_history_slot(board, meta, root_hash, history)] >= 2:
        return 0, 0, chosen[:0], clock[0]

    path = (np.empty(max_depth + 2, np.uint64), np.empty(max_depth + 2, np.int64))
    path[0][0], path[1][0] = board, meta
    scratch = np.empty((max_depth + 2, MAX_ACTIONS), np.int64)
    killers = np.full((max_depth + 2, 2), -1, dtype=np.int32)
    hist_heur = np.zeros((2, 512), dtype=np.int32)

    tt_keys, tt_metas, tt_words, tt_gens = table
    bucket_mask = (len(tt_words) >> 1) - 1
    r_slot0 = np.int64(root_hash & np.uint64(bucket_mask)) << 1
    r_slot1 = r_slot0 + 1
    meta_u32 = np.uint32(meta & 0xFFFFFFFF)
    root_preferred = -1
    if tt_gens[r_slot0] == tt_gen and tt_keys[r_slot0] == board and tt_metas[r_slot0] == meta_u32:
        root_preferred = (tt_words[r_slot0] & ACTION_MASK) - 1
    elif tt_gens[r_slot1] == tt_gen and tt_keys[r_slot1] == board and tt_metas[r_slot1] == meta_u32:
        root_preferred = (tt_words[r_slot1] & ACTION_MASK) - 1

    active = meta & 1
    enemy_king = blue if active else orange
    actions = scratch[0]
    legal = _ordered(board, meta, row_idx, enemy_king, actions, root_preferred, -1, -1, hist_heur)
    scores = np.empty(legal, np.int64)

    completed_depth = 0
    best = UNRANKED
    num_chosen = 0
    prev_best_action = -1
    stable_iters = 0

    for depth in range(1, max_depth + 1):
        if not legal or abort_flag[0] != 0 or _now_ms(clock_addr) >= deadline_ms:
            break
        iter_start_ms = _now_ms(clock_addr)
        alpha = -MATE
        result = 0
        found_win_score = -MATE
        found_win_action = -1

        for index in range(legal):
            action = actions[index] & ACTION_MASK
            child, child_meta, child_blue, child_orange = _child(board, meta, blue, orange, action)
            # Single _visit call site with Aspiration (index==0) + equality-preserving PVS (index>0).
            use_aspiration = (depth >= 4 and index == 0 and best != UNRANKED and abs(best) < MATE_THRESHOLD)
            if depth == 1:
                c_alpha, c_beta = -MATE, MATE
            elif use_aspiration:
                lo, hi = best - 65, best + 65
                c_alpha, c_beta = -hi, -lo
            elif index == 0:
                c_alpha, c_beta = -MATE, MATE
            else:
                c_alpha = -alpha - 1
                c_beta = -alpha + 1
                if c_alpha < -MATE:
                    c_alpha = -MATE
                if c_beta > MATE:
                    c_beta = MATE

            result = UNRANKED
            for attempt in range(2):
                result = _visit(child, child_meta, row_idx, child_blue, child_orange, depth - 1, 1,
                                c_alpha, c_beta, history, path, table, tt_gen, scratch, killers, hist_heur,
                                clock, deadline_ms, abort_flag, clock_addr, visit_stack)
                if result == UNRANKED or attempt == 1 or depth == 1:
                    break
                s_try = -result
                if use_aspiration:
                    if not (s_try <= lo or s_try >= hi):
                        break
                    c_alpha, c_beta = -MATE, MATE
                elif index == 0:
                    break
                else:
                    if s_try <= alpha:
                        break
                    c_alpha, c_beta = -MATE, -alpha

            if result == UNRANKED:
                break
            score = -result
            scores[index] = score
            if score >= MATE_THRESHOLD:
                if abort_flag[0] != 0 or _now_ms(clock_addr) >= deadline_ms:
                    result = UNRANKED
                    break
                if score > found_win_score:
                    found_win_score = score
                    found_win_action = action
                if found_win_score >= MATE - depth:
                    chosen[0] = found_win_action
                    return depth, found_win_score, chosen[:1], clock[0]
            if score > alpha:
                alpha = score

        if result == UNRANKED or abort_flag[0] != 0 or _now_ms(clock_addr) >= deadline_ms:
            if found_win_action >= 0 and abort_flag[0] == 0 and _now_ms(clock_addr) < deadline_ms:
                chosen[0] = found_win_action
                return depth, found_win_score, chosen[:1], clock[0]
            break

        if found_win_action >= 0:
            chosen[0] = found_win_action
            return depth, found_win_score, chosen[:1], clock[0]

        completed_depth = depth
        best = alpha
        num_chosen = 0
        for index in range(legal):
            if scores[index] == best:
                chosen[num_chosen] = actions[index] & ACTION_MASK
                num_chosen += 1
        if best <= -MATE_THRESHOLD:
            break

        for index in range(1, legal):
            sc, act = scores[index], actions[index]
            dest = index
            while dest and scores[dest - 1] < sc:
                scores[dest] = scores[dest - 1]
                actions[dest] = actions[dest - 1]
                dest -= 1
            scores[dest] = sc
            actions[dest] = act

        top_action = actions[0] & ACTION_MASK
        if top_action == prev_best_action and num_chosen == 1:
            stable_iters += 1
        else:
            prev_best_action = top_action
            stable_iters = 1

        if soft_ms > 0:
            now_ms = _now_ms(clock_addr)
            elapsed_ms = now_ms - start_ms
            iter_ms = now_ms - iter_start_ms
            rem_ms = deadline_ms - now_ms if deadline_ms > now_ms else np.uint64(0)
            if depth >= 12 and stable_iters >= 3 and elapsed_ms >= soft_ms:
                break
            if depth >= 10 and stable_iters >= 3 and best >= 250 and elapsed_ms * 10 >= soft_ms * 7:
                break
            if depth >= 14 and stable_iters >= 2 and elapsed_ms * 2 >= soft_ms * 3:
                break
            if depth >= 10 and stable_iters >= 2 and elapsed_ms >= soft_ms and iter_ms * 3 > rem_ms:
                break

    return completed_depth, best, chosen[:num_chosen], clock[0]


@njit
def _visit_pyclock(board, meta, row_idx, blue_king, orange_king, remaining, ply, alpha, beta,
                   history, path, table, tt_gen, scratch, killers, hist_heur,
                   clock, deadline_py, abort_flag):
    clock[0] += 1
    if (clock[0] & 127) == 0 and (abort_flag[0] != 0 or _expired_py(deadline_py)):
        return UNRANKED
    outcome = _terminal(meta, blue_king, orange_king)
    if outcome:
        return outcome * (MATE - ply)
    path_boards, path_metas = path
    hashed = _position_hash(board, meta)
    count = history[2][_history_slot(board, meta, hashed, history)]
    if count >= 2:
        return 0
    for previous in range(ply - 1, -1, -1):
        if path_boards[previous] == board and path_metas[previous] == meta:
            count += 1
            if count >= 2:
                return 0
    if remaining == 0:
        score = _evaluate(board, meta, row_idx, blue_king, orange_king)
        return MATE - ply - 1 if score == MATE else score
    active = meta & 1
    enemy_king = blue_king if active else orange_king
    actions = scratch[ply]
    legal = _ordered(board, meta, row_idx, enemy_king, actions, -1, killers[ply, 0], killers[ply, 1], hist_heur)
    if not legal:
        return 0
    path_boards[ply], path_metas[ply] = board, meta
    best = -MATE
    for idx in range(legal):
        action = actions[idx] & ACTION_MASK
        child, child_meta, child_blue, child_orange = _child(board, meta, blue_king, orange_king, action)
        result = _visit_pyclock(child, child_meta, row_idx, child_blue, child_orange, remaining - 1, ply + 1,
                                -beta, -alpha, history, path, table, tt_gen, scratch, killers, hist_heur,
                                clock, deadline_py, abort_flag)
        if result == UNRANKED:
            return UNRANKED
        score = -result
        if score > best:
            best = score
        if best >= beta:
            break
        if best > alpha:
            alpha = best
    return best


@njit(nogil=True)
def _iterations_pyclock(board, meta, row_idx, blue, orange,
                        history_boards, history_metas, history_counts,
                        deadline_py, max_depth, table, tt_gen, abort_flag):
    chosen = np.empty(MAX_ACTIONS, np.int64)
    clock = np.zeros(1, np.int64)
    outcome = _terminal(meta, blue, orange)
    if outcome:
        return 0, outcome * MATE, chosen[:0], clock[0]
    capacity = 1
    while capacity <= 2 * len(history_counts):
        capacity *= 2
    history = (np.empty(capacity, np.uint64), np.empty(capacity, np.int64), np.zeros(capacity, np.int64))
    for index in range(len(history_counts)):
        p, pm, c = history_boards[index], history_metas[index], history_counts[index]
        slot = _history_slot(p, pm, _position_hash(p, pm), history)
        history[0][slot], history[1][slot], history[2][slot] = p, pm, c
    if history[2][_history_slot(board, meta, _position_hash(board, meta), history)] >= 2:
        return 0, 0, chosen[:0], clock[0]
    path = (np.empty(max_depth + 2, np.uint64), np.empty(max_depth + 2, np.int64))
    path[0][0], path[1][0] = board, meta
    scratch = np.empty((max_depth + 2, MAX_ACTIONS), np.int64)
    killers = np.full((max_depth + 2, 2), -1, dtype=np.int32)
    hist_heur = np.zeros((2, 512), dtype=np.int32)
    active = meta & 1
    actions = scratch[0]
    legal = _ordered(board, meta, row_idx, blue if active else orange, actions, -1, -1, -1, hist_heur)
    scores = np.empty(legal, np.int64)
    completed_depth, best, num_chosen = 0, UNRANKED, 0
    for depth in range(1, max_depth + 1):
        if not legal or abort_flag[0] != 0 or _expired_py(deadline_py):
            break
        alpha = -MATE
        result = 0
        for index in range(legal):
            action = actions[index] & ACTION_MASK
            child, child_meta, child_blue, child_orange = _child(board, meta, blue, orange, action)
            result = _visit_pyclock(child, child_meta, row_idx, child_blue, child_orange, depth - 1, 1,
                                    -MATE, -alpha + 1, history, path, table, tt_gen, scratch, killers, hist_heur,
                                    clock, deadline_py, abort_flag)
            if result == UNRANKED:
                break
            scores[index] = -result
            if scores[index] >= MATE_THRESHOLD:
                if abort_flag[0] != 0 or _expired_py(deadline_py):
                    result = UNRANKED
                    break
                chosen[0] = action
                return depth, scores[index], chosen[:1], clock[0]
            if scores[index] > alpha:
                alpha = scores[index]
        if result == UNRANKED or abort_flag[0] != 0 or _expired_py(deadline_py):
            break
        completed_depth, best, num_chosen = depth, alpha, 0
        for index in range(legal):
            if scores[index] == best:
                chosen[num_chosen] = actions[index] & ACTION_MASK
                num_chosen += 1
        if best <= -MATE_THRESHOLD:
            break
    return completed_depth, best, chosen[:num_chosen], clock[0]


def _new_table(slots):
    return (
        np.zeros(slots, dtype=np.uint64),
        np.zeros(slots, dtype=np.uint32),
        np.zeros(slots, dtype=np.int64),
        np.zeros(slots, dtype=np.uint16),
    )


class _TTPool:
    """Thread-safe persistent transposition table reused across turns of a match."""

    def __init__(self, slots=TT_SLOTS):
        self.slots = slots
        self._lock = threading.Lock()
        self._table = None
        self._gen = 1

    def acquire(self, *, reset: bool):
        with self._lock:
            if self._table is None:
                self._table = _new_table(self.slots)
            if reset:
                self._gen += 1
                if self._gen >= 65535:
                    self._table[3].fill(0)
                    self._gen = 1
            return self._table, np.uint16(self._gen)

    def reset(self):
        with self._lock:
            if self._table is not None:
                self._gen += 1
                if self._gen >= 65535:
                    self._table[3].fill(0)
                    self._gen = 1


_DEFAULT_TT = _TTPool(TT_SLOTS)
_SEARCH_LOCK = threading.Lock()
_WARMED = False


def reset_transposition_table():
    """O(1) generation bump to logically clear the shared transposition table."""
    _DEFAULT_TT.reset()


def warmup():
    """Compile or load the cached zero-GIL native entry point used by production searches."""
    global _WARMED
    if _WARMED:
        return
    small_tt = _new_table(128)
    abort = np.zeros(1, dtype=np.int8)
    empty_u64 = np.empty(0, dtype=np.uint64)
    empty_i64 = np.empty(0, dtype=np.int64)
    board = np.uint64(1 | (9 << (4 * 15)))
    if _HAS_WIN32_CLOCK:
        now_ms = np.uint64(_get_tick_count64())
        _iterations(board, np.int64(1 << 31), 1, 0, 15,
                    empty_u64, empty_i64, empty_i64,
                    now_ms, now_ms + np.uint64(120_000), np.uint64(0),
                    2, small_tt, np.uint16(1), abort, _CLOCK_ADDR)
    else:
        _iterations_pyclock(board, np.int64(1 << 31), 1, 0, 15,
                            empty_u64, empty_i64, empty_i64,
                            time.monotonic() + 120.0, 2, small_tt, np.uint16(1), abort)
    _WARMED = True


def search_detailed(position, history=(), *, deadline, max_depth=MAX_DEPTH,
                    soft_seconds=0.0, abort_flag=None, reset_tt=None, table=None):
    """Run native iterative-deepening search and return (outcome, plies_or_depth, moves, nodes, raw_score)."""
    board, meta, blue, orange = encode(position)
    row_idx = 1 if len(position.board) == 16 else 0
    previous = Counter(history)
    boards = np.empty(len(previous), dtype=np.uint64)
    metas = np.empty(len(previous), dtype=np.int64)
    counts = np.empty(len(previous), dtype=np.int64)
    for index, (prior, count) in enumerate(previous.items()):
        boards[index], metas[index], _, _ = encode(prior)
        counts[index] = min(2, count)

    use_fast_clock = _HAS_WIN32_CLOCK and (time.monotonic is _REAL_MONOTONIC)
    abort = np.zeros(1, dtype=np.int8) if abort_flag is None else abort_flag

    if use_fast_clock:
        now_py = _REAL_MONOTONIC()
        rem_ms = max(0.0, (deadline - now_py) * 1000.0)
        start_ms = np.uint64(_get_tick_count64())
        deadline_ms = start_ms + np.uint64(int(rem_ms))
        soft_ms = np.uint64(int(max(0.0, soft_seconds) * 1000.0))

    should_reset = (not use_fast_clock) or (len(previous) == 0 if reset_tt is None else bool(reset_tt))

    def _run(tt_data, tt_gen):
        if use_fast_clock:
            return _iterations(
                board, meta, row_idx, blue, orange, boards, metas, counts,
                start_ms, deadline_ms, soft_ms, int(max_depth), tt_data, np.uint16(tt_gen), abort, _CLOCK_ADDR,
            )
        return _iterations_pyclock(
            board, meta, row_idx, blue, orange, boards, metas, counts,
            float(deadline), int(max_depth), tt_data, np.uint16(tt_gen), abort,
        )

    if table is not None:
        tt_data, tt_gen = table
        depth, score, choices, nodes = _run(tt_data, tt_gen)
    else:
        with _SEARCH_LOCK:
            tt_data, tt_gen = _DEFAULT_TT.acquire(reset=should_reset)
            depth, score, choices, nodes = _run(tt_data, tt_gen)

    moves = [_decode(action) for action in choices]
    if score == UNRANKED:
        return None, None, moves, int(nodes), int(score)
    if not depth and score == 0:
        return 0, 0, moves, int(nodes), 0
    if abs(score) >= MATE_THRESHOLD:
        return (1 if score > 0 else -1), MATE - abs(score), moves, int(nodes), int(score)
    return None, int(depth), moves, int(nodes), int(score)


def search(position, history, *, deadline, max_depth=MAX_DEPTH, soft_seconds=0.0, abort_flag=None, reset_tt=None):
    """Return (outcome, proof plies or searched depth, moves) by the deadline."""
    outcome, depth, moves, _nodes, _score = search_detailed(
        position, history, deadline=deadline, max_depth=max_depth,
        soft_seconds=soft_seconds, abort_flag=abort_flag, reset_tt=reset_tt,
    )
    return outcome, depth, moves
