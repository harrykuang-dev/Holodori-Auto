"""4×4 Raft Chess search using a packed board and Numba alpha-beta."""

from collections import Counter
import time

from numba import njit, objmode
import numpy as np

from solver import KING_ADVANCE, MATERIAL, MATE, Move, destinations


UNRANKED = MATE + 1
MAX_ACTIONS = 16 * (8 + 5)
ACTION_MASK = 511
MAX_DEPTH = 127  # The transposition table reserves seven bits for the horizon.
MATE_THRESHOLD = MATE - MAX_DEPTH - 2
TT_SIZE = 1 << 19

PIECE_VALUES = np.array(MATERIAL, dtype=np.int64)
KING_VALUES = np.array(KING_ADVANCE, dtype=np.int64)
STEPS = np.full((2, 6, 16, 8), -1, dtype=np.int8)
ATTACKS = np.zeros((2, 6, 16), dtype=np.uint32)
for side, sign in enumerate((1, -1)):
    for kind in range(1, 6):
        for square in range(16):
            targets = destinations(square, kind, sign, 4)
            STEPS[side, kind, square, :len(targets)] = targets
            ATTACKS[side, kind, square] = sum(1 << target for target in targets)


@njit(inline="always")
def _piece_at(board, square):
    return np.int64((board >> (4 * square)) & np.uint64(15))


@njit(inline="always")
def _hand_shift(side, kind):
    return 1 + 15 * side + 3 * (kind - 1)


def encode(position):
    """Encode a canonical four-row Position as board, reserves/turn and king squares."""
    if len(position.board) != 16 or position.turn not in (1, -1):
        raise ValueError("Expected a 4x4 Raft position with a valid turn")
    board = 0
    kings = [16, 16]
    for square, piece in enumerate(position.board):
        kind = abs(piece)
        if kind > 5:
            raise ValueError("Invalid Raft piece")
        side = int(piece < 0)
        board |= (kind | (side << 3)) << (4 * square)
        if kind == 1:
            if kings[side] < 16:
                raise ValueError("Duplicate Raft king")
            kings[side] = square
    meta = int(position.turn < 0)
    for side, hand in enumerate((position.blue, position.orange)):
        if tuple(sorted(hand)) != tuple(hand):
            raise ValueError("Expected a sorted Raft hand")
        for kind, count in Counter(hand).items():
            if not 1 <= kind <= 5 or count > 7:
                raise ValueError("Invalid Raft hand")
            meta |= count << (1 + 15 * side + 3 * (kind - 1))
    return np.uint64(board), np.int64(meta), *kings


def _decode(action):
    source = int(action) >> 4
    return Move(source if source < 16 else 16 - source, int(action) & 15)


@njit
def _available(board, meta, actions):
    active = meta & 1
    owned = active << 3
    count = 0
    for source in range(16):
        piece = _piece_at(board, source)
        if not piece or piece & 8 != owned:
            continue
        for target in STEPS[active, piece & 7, source]:
            if target < 0:
                break
            destination = _piece_at(board, target)
            if not destination or destination & 8 != owned:
                actions[count] = (source << 4) | target
                count += 1
    for kind in range(1, 6):
        if (meta >> _hand_shift(active, kind)) & 7:
            for target in range(16):
                if not _piece_at(board, target):
                    actions[count] = ((16 + kind) << 4) | target
                    count += 1
    return count


@njit
def _ordered(board, meta, actions, preferred):
    count = _available(board, meta, actions)
    goal = 3 * (1 - (meta & 1))
    for index in range(count):
        action = actions[index]
        source, target = action >> 4, action & 15
        captured = _piece_at(board, target) & 7
        kind = (_piece_at(board, source) & 7) if source < 16 else source - 16
        reaches_goal = (target & 3) == goal
        priority = (16 * (action == preferred) + 8 * (captured == 1)
                    + 4 * (kind == 1 and reaches_goal) + 2 * (captured != 0)
                    + (kind == 4 and source < 16 and reaches_goal))
        destination = index
        while destination and (actions[destination - 1] >> 9) < priority:
            actions[destination] = actions[destination - 1]
            destination -= 1
        actions[destination] = (priority << 9) | action
    return count


@njit(inline="always")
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
        board &= ~(np.uint64(15) << (4 * source))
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
    shift = 4 * target
    board = (board & ~(np.uint64(15) << shift)) | (np.uint64(piece) << shift)
    return board, meta ^ 1, blue_king, orange_king


@njit(inline="always")
def _terminal(meta, blue_king, orange_king):
    side = meta & 1
    own, enemy = (orange_king, blue_king) if side else (blue_king, orange_king)
    if own == 16:
        return -1
    if enemy == 16 or (own & 3) == 3 * (1 - side):
        return 1
    return 0


@njit
def _evaluate(board, meta, blue_king, orange_king):
    active = meta & 1
    score = 0
    threatened = False
    for square in range(16):
        piece = _piece_at(board, square)
        if not piece:
            continue
        side, kind = piece >> 3, piece & 7
        enemy_king = blue_king if side else orange_king
        if ATTACKS[side, kind, square] & (1 << enemy_king):
            if side == active:
                return MATE
            threatened = True

        col = square & 3
        advance = 3 - col if side else col
        if kind == 1:
            value = KING_VALUES[advance]
        else:
            mobility = 0
            for target in STEPS[side, kind, square]:
                if target < 0:
                    break
                destination = _piece_at(board, target)
                mobility += not destination or destination >> 3 != side
            value = PIECE_VALUES[kind] + 9 * mobility + 12 * advance
        score += -value if side else value

    for kind in range(1, 6):
        blue = (meta >> _hand_shift(0, kind)) & 7
        orange = (meta >> _hand_shift(1, kind)) & 7
        score += PIECE_VALUES[kind] * (blue - orange)
    return (-score if active else score) - 75 * threatened


@njit(inline="always")
def _mix(value):
    value = (value ^ (value >> 30)) * np.uint64(0xBF58476D1CE4E5B9)
    value = (value ^ (value >> 27)) * np.uint64(0x94D049BB133111EB)
    return value ^ (value >> 31)


@njit(inline="always")
def _position_hash(board, meta):
    return _mix(board ^ (np.uint64(meta) * np.uint64(0x9E3779B97F4A7C15)))


@njit(inline="always")
def _position_hash2(board, meta):
    return _mix(board + (np.uint64(meta) * np.uint64(0xD6E8FEB86659FD93)))


@njit(inline="always")
def _history_slot(board, meta, hashed, history):
    boards, metas, counts = history
    mask = len(counts) - 1
    index = np.int64(hashed & np.uint64(mask))
    while counts[index] and (boards[index] != board or metas[index] != meta):
        index = (index + 1) & mask
    return index


@njit
def _expired(deadline):
    with objmode(now="float64"):
        now = time.monotonic()
    return now >= deadline


@njit
def _visit(board, meta, blue_king, orange_king, remaining, ply, alpha, beta,
           history, path, fingerprint, table, scratch, clock, deadline):
    clock[0] += 1
    if (clock[0] & 127) == 0 and _expired(deadline):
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
        score = _evaluate(board, meta, blue_king, orange_king)
        return MATE - ply - 1 if score == MATE else score

    keys, tags, first_history, second_history, words = table
    first_hash, second_hash = fingerprint
    index = np.int64(hashed & np.uint64(len(words) - 1))
    word = words[index]
    preferred = -1
    if word and keys[index] == board and tags[index] == meta:
        preferred = (word & ACTION_MASK) - 1
        # Bounds depend on prior occurrence counts and the exact remaining horizon.
        if ((word >> 9) & 127) == remaining and (
            first_history[index] == first_hash and second_history[index] == second_hash
        ):
            cached = (word >> 18) - MATE
            if cached >= MATE - 128:
                cached -= ply
            elif cached <= -MATE + 128:
                cached += ply
            bound = (word >> 16) & 3
            if bound == 1 or (bound == 0 and cached <= alpha) or (bound == 2 and cached >= beta):
                return cached

    actions = scratch[ply]
    legal = _ordered(board, meta, actions, preferred)
    if not legal:
        return 0
    path_boards[ply], path_metas[ply] = board, meta
    child_fingerprint = (first_hash + hashed, second_hash + _position_hash2(board, meta))
    original_alpha = alpha
    best = -MATE
    best_action = -1
    for index_in_moves in range(legal):
        action = actions[index_in_moves] & ACTION_MASK
        child, child_meta, child_blue, child_orange = _child(board, meta, blue_king, orange_king, action)
        result = _visit(child, child_meta, child_blue, child_orange, remaining - 1, ply + 1,
                        -beta, -alpha, history, path, child_fingerprint, table, scratch,
                        clock, deadline)
        if result == UNRANKED:
            return UNRANKED
        score = -result
        if score > best:
            best, best_action = score, action
        if best >= beta:
            break
        alpha = max(alpha, best)

    bound = 0 if best <= original_alpha else 2 if best >= beta else 1
    stored = best
    if best >= MATE - 128:
        stored += ply
    elif best <= -MATE + 128:
        stored -= ply
    keys[index], tags[index] = board, meta
    first_history[index], second_history[index] = first_hash, second_hash
    words[index] = (best_action + 1) | (remaining << 9) | (bound << 16) | ((stored + MATE) << 18)
    return best


@njit(nogil=True)
def _iterations(board, meta, blue, orange, history_boards, history_metas, history_counts,
                deadline, max_depth, table):
    chosen = np.empty(MAX_ACTIONS, np.int64)
    outcome = _terminal(meta, blue, orange)
    if outcome:
        return 0, outcome * MATE, chosen[:0]

    capacity = 1
    while capacity <= 2 * len(history_counts):
        capacity *= 2
    history = (np.empty(capacity, np.uint64), np.empty(capacity, np.int64),
               np.zeros(capacity, np.int64))
    root_hash = _position_hash(board, meta)
    first_hash = root_hash
    second_hash = _position_hash2(board, meta)
    for index in range(len(history_counts)):
        previous, previous_meta = history_boards[index], history_metas[index]
        count = history_counts[index]
        hashed = _position_hash(previous, previous_meta)
        slot = _history_slot(previous, previous_meta, hashed, history)
        history[0][slot], history[1][slot], history[2][slot] = previous, previous_meta, count
        first_hash += np.uint64(count) * hashed
        second_hash += np.uint64(count) * _position_hash2(previous, previous_meta)
    if history[2][_history_slot(board, meta, root_hash, history)] >= 2:
        return 0, 0, chosen[:0]

    path = (np.empty(max_depth + 1, np.uint64), np.empty(max_depth + 1, np.int64))
    path[0][0], path[1][0] = board, meta
    scratch = np.empty((max_depth + 1, MAX_ACTIONS), np.int64)
    actions = scratch[0]
    legal = _ordered(board, meta, actions, -1)
    scores = np.empty(legal, np.int64)
    clock = np.zeros(1, np.int64)
    completed_depth, best, num_chosen = 0, UNRANKED, 0
    for depth in range(1, max_depth + 1):
        if not legal or _expired(deadline):
            break
        alpha = -MATE
        result = 0
        for index in range(legal):
            action = actions[index] & ACTION_MASK
            child, child_meta, child_blue, child_orange = _child(board, meta, blue, orange, action)
            # Keep the equality window open so root ties have exact scores.
            result = _visit(child, child_meta, child_blue, child_orange, depth - 1, 1,
                            -MATE, -alpha + 1, history, path, (first_hash, second_hash),
                            table, scratch, clock, deadline)
            if result == UNRANKED:
                break
            scores[index] = -result
            if scores[index] >= MATE_THRESHOLD:
                if _expired(deadline):
                    result = UNRANKED
                    break
                chosen[0] = action
                return depth, scores[index], chosen[:1]
            alpha = max(alpha, scores[index])
        if result == UNRANKED or _expired(deadline):
            break

        completed_depth, best, num_chosen = depth, alpha, 0
        for index in range(legal):
            if scores[index] == best:
                chosen[num_chosen] = actions[index] & ACTION_MASK
                num_chosen += 1
        if best <= -MATE_THRESHOLD:
            break
        for index in range(1, legal):
            score, action = scores[index], actions[index]
            destination = index
            while destination and scores[destination - 1] < score:
                scores[destination] = scores[destination - 1]
                actions[destination] = actions[destination - 1]
                destination -= 1
            scores[destination], actions[destination] = score, action
    return completed_depth, best, chosen[:num_chosen]


def _new_table(size):
    return (np.empty(size, dtype=np.uint64), np.empty(size, dtype=np.int64),
            np.empty(size, dtype=np.uint64), np.empty(size, dtype=np.uint64),
            np.zeros(size, dtype=np.int64))


def warmup():
    """Compile the same native entry point used by timed searches."""
    board = np.uint64(1 | (9 << (4 * 15)))
    _iterations(board, np.int64(0), 0, 15, np.empty(0, np.uint64),
                np.empty(0, np.int64), np.empty(0, np.int64),
                time.monotonic() + 120, 2, _new_table(64))


def search(position, history, *, deadline):
    """Return (outcome, proof plies or searched depth, moves) by the deadline."""
    state = encode(position)
    previous = Counter(history)
    boards = np.empty(len(previous), dtype=np.uint64)
    metas = np.empty(len(previous), dtype=np.int64)
    counts = np.empty(len(previous), dtype=np.int64)
    for index, (prior, count) in enumerate(previous.items()):
        boards[index], metas[index], _, _ = encode(prior)
        counts[index] = min(2, count)

    depth, score, choices = _iterations(
        *state, boards, metas, counts, deadline, MAX_DEPTH, _new_table(TT_SIZE)
    )
    moves = [_decode(action) for action in choices]
    if score == UNRANKED:
        return None, None, moves
    if not depth and score == 0:
        return 0, 0, moves
    if abs(score) >= MATE_THRESHOLD:
        return (1 if score > 0 else -1), MATE - abs(score), moves
    return None, depth, moves
