"""Read the Raft Chess board via grid-context ONNX and verify language-independent controls."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np

from board_model import (
    DEFAULT_MIN_MARGIN,
    DEFAULT_MIN_PROB,
    HAT_BOXES,
    decode_probabilities,
    predict_probabilities,
    summarize_probabilities,
)
from solver import BLUE, DOLPHIN, GOLD, KING, ORANGE, TURTLE, WHALE, Move, Position, full_inventory, square


WIDTH, HEIGHT = 1626, 915
QUADS_LEFT = (
    ((344, 280), (520, 280), (495, 383), (309, 383)),
    ((593, 280), (772, 280), (770, 383), (580, 383)),
    ((298, 414), (494, 414), (461, 540), (252, 540)),
    ((575, 414), (768, 414), (762, 540), (556, 540)),
    ((237, 577), (452, 577), (424, 733), (185, 733)),
    ((549, 577), (764, 577), (758, 733), (525, 733)),
)
FOUR_ROW_LEFT = (
    ((378, 255), (540, 255), (516, 322), (349, 322)),
    ((608, 257), (778, 257), (776, 322), (592, 322)),
    ((324, 343), (509, 343), (481, 425), (280, 425)),
    ((591, 344), (775, 344), (771, 425), (567, 425)),
    ((268, 450), (476, 450), (436, 552), (215, 552)),
    ((566, 450), (769, 450), (761, 552), (534, 552)),
    ((198, 584), (433, 584), (384, 718), (125, 718)),
    ((523, 585), (766, 585), (749, 719), (493, 719)),
)
SELECTED_LEFT = (
    ((460, 266), (594, 266), (585, 373), (448, 373)),
    ((652, 266), (785, 266), (783, 373), (646, 373)),
    ((440, 402), (582, 402), (568, 519), (426, 519)),
    ((641, 402), (782, 402), (778, 519), (636, 519)),
    ((419, 553), (569, 553), (555, 685), (401, 685)),
    ((630, 553), (782, 553), (778, 685), (624, 685)),
)
FOUR_ROW_SELECTED_LEFT = (
    ((470, 165), (603, 165), (597, 265), (456, 265)),
    ((652, 165), (787, 165), (784, 265), (646, 265)),
    ((452, 292), (591, 292), (581, 404), (436, 404)),
    ((645, 291), (789, 291), (786, 403), (639, 403)),
    ((427, 435), (581, 435), (573, 561), (414, 561)),
    ((634, 434), (787, 434), (786, 561), (627, 561)),
    ((405, 593), (564, 593), (554, 733), (386, 733)),
    ((626, 593), (786, 593), (787, 734), (614, 734)),
)
DEST = np.float32(((0, 0), (99, 0), (99, 99), (0, 99)))
HAT_ROWS = {3: (100, 242, 404), 4: (84, 172, 270, 392)}
ARROW_ROWS = {3: (108, 263, 434), 4: (52, 175, 325, 512)}
MOVE_DIAGRAMS = {
    KING: (1, 1, 1, 1, 1, 1, 1, 1),
    WHALE: (1, 0, 1, 0, 0, 1, 0, 1),
    DOLPHIN: (0, 1, 0, 1, 1, 0, 1, 0),
    TURTLE: (0, 0, 0, 0, 1, 0, 0, 0),
    GOLD: (0, 1, 1, 1, 1, 0, 1, 1),
}

# Log-likelihood candidate scoring thresholds for match_position.
MATCH_LL_GAP = 2.0
MATCH_CHANGED_MIN_PROB = 0.40
MATCH_DEPLOY_KIND_MIN_PROB = 0.35
MATCH_CONTRADICT_PROB = 0.25
MATCH_UNCHANGED_FLOOR_PROB = 0.03


class VisionError(ValueError):
    pass


class ReplyTrackingMismatch(VisionError):
    pass


class ReserveMismatch(ReplyTrackingMismatch):
    pass


def quads(left):
    for i in range(0, len(left), 2):
        a, b = left[i:i + 2]
        pair = a, b
        yield from pair
        for quad in reversed(pair):
            yield tuple((WIDTH - quad[j][0], quad[j][1]) for j in (1, 0, 3, 2))


@lru_cache(maxsize=4)
def board_quads(rows, selected):
    if rows == 4:
        return tuple(quads(FOUR_ROW_SELECTED_LEFT if selected else FOUR_ROW_LEFT))
    if rows != 3:
        raise VisionError("尚未確認這個棋盤的浮台位置")
    left = SELECTED_LEFT if selected else QUADS_LEFT
    return tuple(tuple((x, y - 30) for x, y in quad) for quad in quads(left))


@lru_cache(maxsize=4)
def transforms(selected, rows=3):
    return tuple(cv2.getPerspectiveTransform(np.float32(quad), DEST)
                 for quad in board_quads(rows, selected))


def tile(frame, index, selected=False, *, rows=3):
    return cv2.warpPerspective(frame, transforms(selected, rows)[index], (100, 100))


def point(index, selected=False, *, rows=3):
    tl, tr, br, bl = board_quads(rows, selected)[index]
    if selected:
        # True geometric center maximizes margin to all four raft edges (50-70px) after camera zoom-out.
        return (round((tl[0] + tr[0] + br[0] + bl[0]) / 4),
                round((tl[1] + tr[1] + br[1] + bl[1]) / 4))
    return (round((tl[0] + tr[0] + 2 * br[0] + 2 * bl[0]) / 6),
            round((tl[1] + tr[1] + 2 * br[1] + 2 * bl[1]) / 6))


def canonical(frame):
    h, w = frame.shape[:2]
    if not 1.76 <= w / h <= 1.80:
        raise VisionError(f"目前需要 16:9 游戏客户区，实际为 {w}×{h}")
    if (w, h) == (WIDTH, HEIGHT):
        return frame
    return cv2.resize(frame, (WIDTH, HEIGHT), interpolation=cv2.INTER_LINEAR)


def split_frame(frame):
    """Accept a client capture or the recorded 1626×945 window including its frame."""
    if frame.shape[:2] == (945, 1626):
        frame = frame[30:]
    return canonical(frame)


def bgr(area):
    return np.moveaxis(area.astype(np.int16), -1, 0)


def _cyan_highlight_mask(blue, green, red):
    """Bright uniform cyan target-tile highlight; rejects darker/bluer ocean water."""
    return (blue > 200) & (green > 175) & (blue - green > 8) & (blue - green < 55) & (green - red > 45)


def raft_rim(frame, quad):
    _, _, right, left = quad
    x, y = ((a + b) // 2 for a, b in zip(left, right))
    b, g, r = bgr(frame[y + 5:y + 16, x - 52:x + 52])
    rim = (b > 183) & (b - r > 100) & (b - g > 70)
    b, g, r = bgr(frame[y - 20:y - 8, x - 52:x + 52])
    deck = ((b > 163) & (g > 133) & (r > 116)
            | (b > 180) & (g > 105) & (r <= 116)
            | _cyan_highlight_mask(b, g, r)
            | (r > 185) & (g > 65) & (g < 160) & (b < 100))
    return rim.mean() > .22 and deck.mean() > .40


def board_rows(frame):
    matches = {}
    for rows in HAT_BOXES:
        rims = [raft_rim(frame, quad) for quad in board_quads(rows, False)]
        matches[rows] = tuple(sum(rims[i:i + 4]) for i in range(0, len(rims), 4))
    # The bottom rows overlap in the two projections, so use higher rows to tell them apart.
    back, middle, front = matches[3]
    three = front >= 2 and (middle >= 2 or (back >= 3 and middle >= 1 and front >= 3))
    four = sum(hit >= 2 for hit in matches[4][:3]) >= 2 and matches[4][3] >= 2
    if three == four:
        raise VisionError("尚未確認棋盤的浮台排數")
    return 3 if three else 4


def unselected_outer_decks(frame, rows):
    """Count outer A/D raft decks still sitting in the unselected camera position (0 once zoomed out)."""
    u_quads = board_quads(rows, False)
    s_quads = board_quads(rows, True)
    hits = 0
    for r in range(rows):
        u_tl, _, _, u_bl = u_quads[r * 4]
        s_tl, _, _, s_bl = s_quads[r * 4]
        x0 = max(u_tl[0], u_bl[0]) + 10
        x1 = min(s_tl[0], s_bl[0]) - 18
        ym = (u_tl[1] + u_bl[1]) // 2
        if x1 > x0 + 15:
            b, g, r_ch = bgr(frame[ym - 20:ym + 20, x0:x1])
            deck = ((b > 175) & (g > 175) & (r_ch > 165)) | ((r_ch > 180) & (b < 110))
            if deck.mean() > .35:
                hits += 1
        _, u_tr, u_br, _ = u_quads[r * 4 + 3]
        _, s_tr, s_br, _ = s_quads[r * 4 + 3]
        x0 = max(s_tr[0], s_br[0]) + 18
        x1 = min(u_tr[0], u_br[0]) - 10
        ym = (u_tr[1] + u_br[1]) // 2
        if x1 > x0 + 15:
            b, g, r_ch = bgr(frame[ym - 20:ym + 20, x0:x1])
            deck = ((b > 175) & (g > 175) & (r_ch > 165)) | ((r_ch > 180) & (b < 110))
            if deck.mean() > .35:
                hits += 1
    return hits


def selected_layout_visible(frame, rows):
    # Ensure the camera has actually zoomed out from the unselected outer A/D raft positions.
    if unselected_outer_decks(frame, rows) > 1:
        return False
    rims = [raft_rim(frame, quad) for quad in board_quads(rows, True)]
    row_counts = [sum(rims[i:i + 4]) for i in range(0, len(rims), 4)]
    if rows == 4:
        return all(count >= 2 for count in row_counts)
    return sum(count >= 2 for count in row_counts) >= 2 and sum(row_counts) >= 6


def back_row_obscured(frame):
    # The danger banner covers back-row hats while leaving the turn legend visible.
    for left, right in ((510, 675), (1000, 1135)):
        b, g, r = bgr(frame[88:116, left:right])
        band = ((b >= 96) & (b <= 143) & (g >= 43) & (g <= 94)
                & (b - g >= 40) & (abs(r - g) < 12))
        if band.mean() <= .32:
            return False
    return True


def observe_board_probabilities(frame, *, rows=None, require_ready=False):
    """Run grid-context ONNX recognition and return (probs, detected_rows, latency_ms)."""
    if not isinstance(frame, np.ndarray) or frame.shape != (HEIGHT, WIDTH, 3):
        raise VisionError("未收到有效的棋盤畫面")
    if back_row_obscured(frame):
        raise VisionError("等待提示移開後排棋帽")
    if require_ready and not is_ready(frame):
        raise VisionError("尚未確認藍方回合與單人棋盤。")
    if rows is None:
        detected_rows = board_rows(frame) if is_ready(frame) else 3
    else:
        if rows not in HAT_BOXES:
            raise VisionError("尚未確認這個棋盤的浮台位置")
        if require_ready:
            detected_rows = board_rows(frame)
            if detected_rows != rows:
                raise VisionError("棋盤排數已變化")
        else:
            detected_rows = rows
    prediction = predict_probabilities(frame, detected_rows, point_fn=point, tile_fn=tile)
    if prediction is None:
        raise VisionError("無法使用棋盤辨識模型")
    return prediction.probabilities, detected_rows, prediction.latency_ms


def observe_board(frame, *, rows=None, min_prob=DEFAULT_MIN_PROB, min_margin=DEFAULT_MIN_MARGIN):
    """Return decoded piece code per square, or None for uncertain squares."""
    probs, _, _ = observe_board_probabilities(frame, rows=rows, require_ready=False)
    return decode_probabilities(probs, min_prob=min_prob, min_margin=min_margin)


def read_board(frame, *, rows=None, min_prob=DEFAULT_MIN_PROB, min_margin=DEFAULT_MIN_MARGIN):
    probs, _, _ = observe_board_probabilities(frame, rows=rows, require_ready=False)
    return _decode_strict_board(probs, min_prob=min_prob, min_margin=min_margin)


def _decode_strict_board(probs, *, min_prob=DEFAULT_MIN_PROB, min_margin=DEFAULT_MIN_MARGIN):
    decoded = decode_probabilities(probs, min_prob=min_prob, min_margin=min_margin)
    for index, piece in enumerate(decoded):
        if piece is None:
            raise VisionError(f"尚未確認 {square(index)} 的棋帽")
    if decoded.count(KING) != 1 or decoded.count(-KING) != 1:
        raise VisionError("棋盤上應有雙方各一枚隊長")
    return decoded


def _candidate_score(probs: np.ndarray, previous: Position, candidate: Position):
    """Score one legal candidate position against (N, 11) model probabilities.

    Returns (log_likelihood, strong_contradictions, valid_changed_tiles) or None if rejected.
    """
    clipped = np.clip(probs, 1e-4, 1.0)
    argmax_pieces = probs.argmax(axis=1) - 5
    ll = 0.0
    contradictions = 0
    changed_indices = []
    for index, (old, piece) in enumerate(zip(previous.board, candidate.board)):
        prob = float(clipped[index, piece + 5])
        ll += float(np.log(prob))
        if piece != old:
            changed_indices.append(index)
        elif int(argmax_pieces[index]) != piece and prob < MATCH_CONTRADICT_PROB:
            if prob < MATCH_UNCHANGED_FLOOR_PROB:
                return None
            contradictions += 1
            if contradictions > 1:
                return None

    # Every changed square must have real visual support so we never hallucinate a move.
    if changed_indices:
        is_single_deploy = (
            len(changed_indices) == 1
            and not previous.board[changed_indices[0]]
            and abs(candidate.board[changed_indices[0]]) in previous.hand(previous.turn)
            and previous.next(Move(-abs(candidate.board[changed_indices[0]]), changed_indices[0])) == candidate
        )
        for index in changed_indices:
            piece = candidate.board[index]
            prob = float(clipped[index, piece + 5])
            if prob >= MATCH_CHANGED_MIN_PROB:
                continue
            if is_single_deploy and piece != 0:
                kind = abs(piece)
                kind_prob = float(probs[index, kind + 5] + probs[index, -kind + 5])
                if kind_prob >= MATCH_DEPLOY_KIND_MIN_PROB:
                    continue
            return None

    return ll, contradictions


def match_position(frame, candidates, *, previous, hands, report=None):
    """Select the unique legal successor position supported by model probabilities."""
    candidates = {pos for pos in candidates if (pos.blue, pos.orange) == hands}
    if not candidates:
        raise ReserveMismatch("預期狀態為空")
    probs, _, latency_ms = observe_board_probabilities(frame, rows=previous.rows, require_ready=False)

    scored = []
    for candidate in candidates:
        result = _candidate_score(probs, previous, candidate)
        if result is not None:
            ll, contradictions = result
            scored.append((ll, contradictions, candidate))

    scored.sort(key=lambda item: item[0], reverse=True)
    if report is not None:
        report.update(
            latency_ms=round(latency_ms, 2),
            summary=summarize_probabilities(probs, square_fn=square),
            candidates_total=len(candidates),
            candidates_valid=len(scored),
            top_candidates=[
                {"ll": round(ll, 3), "contradictions": c, "board": list(pos.board)}
                for ll, c, pos in scored[:3]
            ],
        )

    if not scored:
        raise ReplyTrackingMismatch("暫時無法從棋帽確認唯一的合法局面")

    best_ll, best_contradictions, best = scored[0]
    second_ll = scored[1][0] if len(scored) >= 2 else float("-inf")
    ll_gap = best_ll - second_ll
    required_gap = 3.0 if best_contradictions > 0 else MATCH_LL_GAP
    if report is not None:
        report["ll_gap"] = round(ll_gap, 3) if np.isfinite(ll_gap) else None

    if ll_gap < required_gap:
        raise ReplyTrackingMismatch("暫時無法從棋帽確認唯一的合法局面")
    return best


def highlighted(frame, target, *, rows=3):
    blue, green, red = bgr(tile(frame, target, True, rows=rows)[19:82, 18:83])
    return _cyan_highlight_mask(blue, green, red).mean() > .21


def source_arrow(frame, origin, *, rows=3):
    x, _ = point(origin, selected=True, rows=rows)
    y = ARROW_ROWS[rows][origin // 4]
    area = frame[y - 34:y + 35, x - 54:x + 55]
    blue, green, red = bgr(area)
    interior = ((blue > 200) & (green > 130) & (green < 221) & (red < 52)).astype(np.uint8)
    contours, _ = cv2.findContours(interior, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        cx, cy, w, h = cv2.boundingRect(contour)
        if not (31 <= w <= 67 and 13 <= h <= 36 and 225 <= cv2.contourArea(contour) <= 950):
            continue
        # The blue arrow tapers downward. Also require its white outline.
        upper = interior[cy + 2:cy + h // 3, cx:cx + w].sum()
        lower = interior[cy + h * 2 // 3:cy + h, cx:cx + w].sum()
        outline = area[max(0, cy - 6):cy, cx:cx + w]
        if upper > lower and outline.size and (outline.min(axis=2) > 224).mean() > .16:
            return True
    return False


def selected_piece(frame, piece):
    # The left information panel displays the move pattern of the selected hat.
    marks = []
    for i, j in ((0, 0), (1, 0), (2, 0), (0, 1), (2, 1), (0, 2), (1, 2), (2, 2)):
        x, y = 101 + 36 * i, 196 + 36 * j
        b, g, r = bgr(frame[y - 5:y + 6, x - 5:x + 6])
        marks.append(int(((b > 175) & (g > 75) & (g < 180) & (r < 65)).mean() > .55))
    valid = [MOVE_DIAGRAMS[piece]]
    if piece in (TURTLE, GOLD):
        clockwise = (5, 3, 0, 6, 1, 7, 4, 2)
        valid.append(tuple(MOVE_DIAGRAMS[piece][i] for i in clockwise))
        valid.append(tuple(MOVE_DIAGRAMS[piece][i] for i in reversed(clockwise)))
    return tuple(marks) in valid


def legend(frame):
    return all(frame[112:319, left:right].min(axis=2).mean() > 190
               for left, right in ((37, 52), (218, 234)))


def is_ready(frame):
    # The move diagram switches from blue to orange on the opponent's turn.
    b, g, r = bgr(frame[113:136, 193:216])
    blue_legend = ((b > 172) & (g > 85) & (g < 175) & (r < 68)).mean() > .23
    b, g, r = bgr(frame[56:82, 1245:1275])
    clock = ((b > 155) & (g > 100) & (g < 204) & (r < 100)).mean() > .38
    solo_undo = clock and (frame[53:87, 1442:1469].min(axis=2) > 164).mean() > .65
    return blue_legend and solo_undo and legend(frame)


def hand_read(frame, side):
    """Classify the row of captured-piece icons by hat hue, in display order."""
    first = 210 if side == BLUE else 1465
    spacing = 127
    centers = [first + spacing * slot * side for slot in range(6)]
    left, right = min(centers) - 65, max(centers) + 66
    hsv = cv2.cvtColor(frame[806:855, left:right], cv2.COLOR_BGR2HSV)
    h, s, v = np.moveaxis(hsv, -1, 0)
    masks = {TURTLE: (h >= 40) & (h <= 78), DOLPHIN: (h >= 140) & (h <= 178),
             WHALE: (h >= 106) & (h <= 128)}
    pieces = [None] * len(centers)
    for piece, mask in masks.items():
        valid = (mask & (s > 90) & (v > 105)).astype(np.uint8)
        _, _, stats, _ = cv2.connectedComponentsWithStats(valid)
        for x, y, w, ch, area in stats[1:]:
            if not (35 <= w <= 108 and ch >= 30 and area >= 450 and y + ch >= 36):
                continue
            center = int(x + w // 2 + left)
            slot = round(side * (center - first) / spacing)
            if not (0 <= slot < len(centers) and abs(center - centers[slot]) <= 25):
                continue
            if pieces[slot] is None or area > pieces[slot][0]:
                pieces[slot] = (area, center, piece)

    row = []
    for entry in pieces:
        if entry is None:
            break
        _, center, piece = entry
        row.append((center, 847, piece))
    return row


def hand_inventory(frame):
    return tuple(tuple(sorted(piece for _, _, piece in hand_read(frame, side)))
                 for side in (BLUE, ORANGE))


@dataclass(frozen=True)
class PositionSample:
    timestamp: float
    pieces: tuple[int | None, ...]
    empty: tuple[bool, ...]
    blue: tuple[int, ...]
    orange: tuple[int, ...]
    probs: np.ndarray | None = None
    latency_ms: float = 0.0


def observe_position(frame, *, rows, timestamp):
    probs, _, latency_ms = observe_board_probabilities(frame, rows=rows, require_ready=True)
    decoded = decode_probabilities(probs)
    pieces = tuple(piece if piece else None for piece in decoded)
    empty = tuple(piece == 0 for piece in decoded)
    return PositionSample(timestamp, pieces, empty, *hand_inventory(frame), probs=probs, latency_ms=latency_ms)


def read_position(frame, *, rows=None, report=None):
    if not is_ready(frame):
        raise VisionError("尚未確認藍方回合與單人棋盤。")
    probs, detected_rows, latency_ms = observe_board_probabilities(frame, rows=rows, require_ready=True)
    hands = hand_inventory(frame)
    if report is not None:
        report.update(
            rows=detected_rows,
            hands=(hands[0], hands[1]),
            latency_ms=round(latency_ms, 2),
            summary=summarize_probabilities(probs, square_fn=square),
        )
    board = _decode_strict_board(probs)
    pos = Position(board, *hands)
    if report is not None:
        report["board"] = list(board)
        report["full_inventory"] = bool(full_inventory(pos))
    return pos


def inspect_frame(frame, *, rows=None) -> dict:
    """Non-throwing board inspection for live testing, overlays, and offline replay tools."""
    from stages import classify_screen

    result = {
        "valid_shape": isinstance(frame, np.ndarray) and frame.shape == (HEIGHT, WIDTH, 3),
        "scene": None,
        "ready": False,
        "banner": False,
        "rows": rows,
        "hands": [[], []],
        "decoded": None,
        "board": None,
        "position": None,
        "full_inventory": None,
        "latency_ms": None,
        "summary": None,
        "probs": None,
        "error": None,
    }
    if not result["valid_shape"]:
        result["error"] = "未收到有效的棋盤畫面"
        return result

    result["scene"] = classify_screen(frame)
    result["ready"] = bool(is_ready(frame))
    result["banner"] = bool(back_row_obscured(frame))
    hands = hand_inventory(frame)
    result["hands"] = [list(hands[0]), list(hands[1])]

    detected_rows = rows
    if detected_rows is None:
        try:
            detected_rows = board_rows(frame)
        except VisionError as error:
            result["error"] = str(error)
            return result
    result["rows"] = detected_rows

    if result["banner"]:
        result["error"] = "等待提示移開後排棋帽"
        return result

    prediction = predict_probabilities(frame, detected_rows, point_fn=point, tile_fn=tile)
    if prediction is None:
        result["error"] = "無法使用棋盤辨識模型"
        return result

    probs = prediction.probabilities
    decoded = decode_probabilities(probs)
    result["probs"] = probs
    result["latency_ms"] = round(prediction.latency_ms, 2)
    result["decoded"] = list(decoded)
    result["summary"] = summarize_probabilities(probs, square_fn=square)

    try:
        board = _decode_strict_board(probs)
    except VisionError as error:
        result["error"] = str(error)
    else:
        pos = Position(board, hands[0], hands[1])
        result["board"] = list(board)
        result["position"] = pos
        result["full_inventory"] = bool(full_inventory(pos))
    return result
