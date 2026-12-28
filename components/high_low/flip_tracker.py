from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import json
import os
from pathlib import Path
from typing import Any

import cv2

from poker_core import JOKER_ID

HIGH_LOW_SEARCH_ZONE = (42, 300, 1256, 510)
TERMINAL_FLIP_STATES = frozenset((
    'ASK_CHALLENGE',
    'FAIL',
    'RESULT',
    'START_BET',
    'HOLD_CARDS',
    'TAP_TO_PROCEED',
))

MIN_CARD_WIDTH = 200
MAX_CARD_WIDTH = 360
MIN_CARD_HEIGHT = 300
MAX_CARD_HEIGHT = 500
MIN_CARD_RATIO = 0.62
MAX_CARD_RATIO = 0.78
MIN_NEW_CARD_OFFSET_X = 50
MIN_REL_SCALE = 0.80
MAX_REL_SCALE = 1.30
MAX_CENTER_Y_DIFF = 45
MAX_SAME_CARD_CENTER_DX = 60
MAX_SAME_CARD_CENTER_DY = 40
EDGE_CLIP_MARGIN = 2

MIN_FACE_SCORE = 0.70
MIN_RANK_SCORE = 0.60
MIN_RANK_MARGIN = 0.08

DEFAULT_TRACK_TIMEOUT_S = 1.2
DEFAULT_POLL_INTERVAL_S = 0.04
DEFAULT_MAX_POLLS = 35
DEFAULT_MIN_CONFIRMATIONS = 2

_RANK_VALUE_MAP = {
    '2': 2,
    'TWO': 2,
    '3': 3,
    'THREE': 3,
    '4': 4,
    'FOUR': 4,
    '5': 5,
    'FIVE': 5,
    '6': 6,
    'SIX': 6,
    '7': 7,
    'SEVEN': 7,
    '8': 8,
    'EIGHT': 8,
    '9': 9,
    'NINE': 9,
    '10': 10,
    'TEN': 10,
    '11': 11,
    'J': 11,
    'JACK': 11,
    '12': 12,
    'Q': 12,
    'QUEEN': 12,
    '13': 13,
    'K': 13,
    'KING': 13,
    '14': 14,
    'A': 14,
    'ACE': 14,
    '1': 14,
}

_LOW_CONFIDENCE_REASONS = frozenset((
    'low_confidence',
    'joker',
    'low_face_score',
    'clipped_edge',
    'invalid_geometry',
    'size_mismatch',
    'misaligned_y',
    'unparseable_rank',
))


def parse_card_value(card: Any) -> int | None:
    if getattr(card, 'card_id', None) == JOKER_ID:
        return None
    raw = str(getattr(card, 'rank', '')).upper().strip()
    if '.' in raw:
        raw = raw.split('.')[-1]
    return _RANK_VALUE_MAP.get(raw)


def is_valid_card_rect(
    rect: tuple[int, int, int, int],
    search_zone: tuple[int, int, int, int] = HIGH_LOW_SEARCH_ZONE,
) -> tuple[bool, str]:
    x, y, w, h = rect
    sx, sy, sw, sh = search_zone
    if y <= sy + EDGE_CLIP_MARGIN or y + h >= sy + sh - EDGE_CLIP_MARGIN or x + w >= sx + sw - EDGE_CLIP_MARGIN:
        return False, 'clipped_edge'
    if not (MIN_CARD_WIDTH <= w <= MAX_CARD_WIDTH and MIN_CARD_HEIGHT <= h <= MAX_CARD_HEIGHT):
        return False, 'invalid_geometry'
    ratio = w / max(1, h)
    if not (MIN_CARD_RATIO <= ratio <= MAX_CARD_RATIO):
        return False, 'invalid_geometry'
    return True, 'ok'


def has_unstacked_pair(
    rects: list[tuple[int, int, int, int]],
    search_zone: tuple[int, int, int, int] = HIGH_LOW_SEARCH_ZONE,
) -> bool:
    valid = sorted(
        (rect for rect in rects if is_valid_card_rect(rect, search_zone)[0]),
        key=lambda rect: rect[0],
    )
    return len(valid) >= 2 and (valid[-1][0] - valid[-2][0]) > MIN_NEW_CARD_OFFSET_X


def select_reference_card_rect(
    rects: list[tuple[int, int, int, int]],
    search_zone: tuple[int, int, int, int] = HIGH_LOW_SEARCH_ZONE,
) -> tuple[int, int, int, int] | None:
    valid = [rect for rect in rects if is_valid_card_rect(rect, search_zone)[0]]
    if not valid:
        return None
    valid.sort(key=lambda rect: rect[0])
    return valid[-1]


def select_new_card_rect(
    rects: list[tuple[int, int, int, int]],
    ref_rect: tuple[int, int, int, int],
    search_zone: tuple[int, int, int, int] = HIGH_LOW_SEARCH_ZONE,
) -> tuple[tuple[int, int, int, int] | None, str]:
    rx, ry, rw, rh = ref_rect
    right_candidates = sorted(
        (rect for rect in rects if rect[0] > rx + MIN_NEW_CARD_OFFSET_X),
        key=lambda rect: rect[0],
        reverse=True,
    )
    if not right_candidates:
        return None, 'no_new_card'

    ref_cy = ry + rh / 2.0
    fallback_reason = 'invalid_geometry'
    for index, rect in enumerate(right_candidates):
        ok, reason = is_valid_card_rect(rect, search_zone)
        if not ok:
            if index == 0:
                fallback_reason = reason
            continue
        x, y, w, h = rect
        if not (MIN_REL_SCALE * rw <= w <= MAX_REL_SCALE * rw and MIN_REL_SCALE * rh <= h <= MAX_REL_SCALE * rh):
            if index == 0:
                fallback_reason = 'size_mismatch'
            continue
        if abs((y + h / 2.0) - ref_cy) > MAX_CENTER_Y_DIFF:
            if index == 0:
                fallback_reason = 'misaligned_y'
            continue
        return rect, 'ok'
    return None, fallback_reason


def _same_card(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    acx = a[0] + a[2] / 2.0
    acy = a[1] + a[3] / 2.0
    bcx = b[0] + b[2] / 2.0
    bcy = b[1] + b[3] / 2.0
    return abs(acx - bcx) <= MAX_SAME_CARD_CENTER_DX and abs(acy - bcy) <= MAX_SAME_CARD_CENTER_DY


@dataclass(frozen=True)
class FlipFrameSample:
    timestamp: float
    state: str
    accepted: bool
    reason: str
    rect: tuple[int, int, int, int] | None = None
    rank: str | None = None
    value: int | None = None
    suit: str = ''
    rank_score: float = 0.0
    rank_margin: float = 0.0
    suit_score: float = 0.0
    face_score: float = 0.0


@dataclass(frozen=True)
class FlipReadResult:
    status: str
    value: int | None
    rank: str | None
    suit: str
    confirmed_frames: int
    reason: str
    elapsed_ms: float
    rect: tuple[int, int, int, int] | None = None
    samples: tuple[FlipFrameSample, ...] = ()


@dataclass(frozen=True)
class ChallengeDecision:
    action: str
    reason: str
    win_rate: float | None
    flip_state: str
    log_lines: tuple[str, ...]


class FlipTracker:
    def __init__(
        self,
        ref_rect: tuple[int, int, int, int],
        *,
        search_zone: tuple[int, int, int, int] = HIGH_LOW_SEARCH_ZONE,
        started_at: float = 0.0,
        min_confirmations: int = DEFAULT_MIN_CONFIRMATIONS,
        min_face_score: float = MIN_FACE_SCORE,
        min_rank_score: float = MIN_RANK_SCORE,
        min_rank_margin: float = MIN_RANK_MARGIN,
    ):
        self.ref_rect = ref_rect
        self.search_zone = search_zone
        self.started_at = float(started_at)
        self.min_confirmations = max(1, int(min_confirmations))
        self.min_face_score = float(min_face_score)
        self.min_rank_score = float(min_rank_score)
        self.min_rank_margin = float(min_rank_margin)
        self.samples: list[FlipFrameSample] = []
        self.last_timestamp: float | None = None
        self.streak_value: int | None = None
        self.streak_rank: str | None = None
        self.streak_suit = ''
        self.streak_rect: tuple[int, int, int, int] | None = None
        self.streak_count = 0
        self.accepted_values: set[int] = set()
        self.result: FlipReadResult | None = None

    def observe(
        self,
        frame: Any,
        timestamp: float,
        *,
        state: str,
        rects: list[tuple[int, int, int, int]],
        recognizer: Any,
    ) -> FlipReadResult | None:
        if self.result is not None:
            return self.result

        ts = float(timestamp)
        if self.last_timestamp is not None and ts <= self.last_timestamp:
            self.samples.append(FlipFrameSample(ts, state, False, 'duplicate_timestamp'))
            return None
        self.last_timestamp = ts

        if state in TERMINAL_FLIP_STATES:
            self.samples.append(FlipFrameSample(ts, state, False, 'state_changed'))
            return self.finalize('state_changed', ts)

        if not self.accepted_values and self.streak_count == 0:
            valid_rects = [rect for rect in rects if is_valid_card_rect(rect, self.search_zone)[0]]
            if len(valid_rects) == 1:
                only = valid_rects[0]
                rx, ry, rw, rh = self.ref_rect
                if (
                    only[0] < rx - MIN_NEW_CARD_OFFSET_X
                    and MIN_REL_SCALE * rw <= only[2] <= MAX_REL_SCALE * rw
                    and MIN_REL_SCALE * rh <= only[3] <= MAX_REL_SCALE * rh
                    and abs((only[1] + only[3] / 2.0) - (ry + rh / 2.0)) <= MAX_CENTER_Y_DIFF
                ):
                    self.ref_rect = only
                    self.samples.append(FlipFrameSample(ts, state, False, 'reanchored_ref', rect=only))
                    return None

        rect, rect_reason = select_new_card_rect(rects, self.ref_rect, self.search_zone)
        if rect is None:
            self.samples.append(FlipFrameSample(ts, state, False, rect_reason))
            return None

        face_fn = getattr(recognizer, '_card_face_score', None)
        face_score = float(face_fn(frame, rect)) if callable(face_fn) else 1.0
        if face_score < self.min_face_score:
            self.samples.append(
                FlipFrameSample(ts, state, False, 'low_face_score', rect=rect, face_score=face_score)
            )
            return None

        try:
            card = recognizer.recognize_card(frame, rect)
        except Exception:
            self.samples.append(
                FlipFrameSample(ts, state, False, 'exception', rect=rect, face_score=face_score)
            )
            return None

        rank_score = float(getattr(card, 'rank_score', 0.0))
        rank_margin = float(getattr(card, 'rank_margin', 0.0))
        suit_score = float(getattr(card, 'suit_score', 0.0))
        suit = str(getattr(card, 'suit', ''))
        rank = str(getattr(card, 'rank', ''))

        if getattr(card, 'card_id', None) == JOKER_ID:
            self.samples.append(
                FlipFrameSample(
                    ts,
                    state,
                    False,
                    'joker',
                    rect=rect,
                    rank='JOKER',
                    rank_score=rank_score,
                    rank_margin=rank_margin,
                    suit_score=suit_score,
                    face_score=face_score,
                )
            )
            return None

        value = parse_card_value(card)
        if value is None:
            self.samples.append(
                FlipFrameSample(
                    ts,
                    state,
                    False,
                    'unparseable_rank',
                    rect=rect,
                    rank=rank,
                    suit=suit,
                    rank_score=rank_score,
                    rank_margin=rank_margin,
                    suit_score=suit_score,
                    face_score=face_score,
                )
            )
            return None

        if rank_score < self.min_rank_score or rank_margin < self.min_rank_margin:
            self.samples.append(
                FlipFrameSample(
                    ts,
                    state,
                    False,
                    'low_confidence',
                    rect=rect,
                    rank=rank,
                    value=value,
                    suit=suit,
                    rank_score=rank_score,
                    rank_margin=rank_margin,
                    suit_score=suit_score,
                    face_score=face_score,
                )
            )
            return None

        self.samples.append(
            FlipFrameSample(
                ts,
                state,
                True,
                'accepted',
                rect=rect,
                rank=rank,
                value=value,
                suit=suit,
                rank_score=rank_score,
                rank_margin=rank_margin,
                suit_score=suit_score,
                face_score=face_score,
            )
        )
        self.accepted_values.add(value)

        if self.streak_value == value and self.streak_rect is not None and _same_card(self.streak_rect, rect):
            self.streak_count += 1
            self.streak_rect = rect
            self.streak_rank = rank
            self.streak_suit = suit
        else:
            self.streak_value = value
            self.streak_rank = rank
            self.streak_suit = suit
            self.streak_rect = rect
            self.streak_count = 1

        if self.streak_count >= self.min_confirmations:
            self.result = FlipReadResult(
                status='confirmed',
                value=value,
                rank=rank,
                suit=suit,
                confirmed_frames=self.streak_count,
                reason='confirmed',
                elapsed_ms=max(0.0, (ts - self.started_at) * 1000.0),
                rect=rect,
                samples=tuple(self.samples),
            )
            return self.result
        return None

    def finalize(self, reason: str, now: float) -> FlipReadResult:
        if self.result is not None:
            return self.result

        if reason in ('cancelled', 'focus_lost', 'exception'):
            final_reason = reason
        elif len(self.accepted_values) >= 2:
            final_reason = 'conflict'
        elif reason == 'state_changed':
            final_reason = 'state_changed'
        elif self.accepted_values:
            final_reason = 'insufficient_frames'
        elif any(sample.reason in _LOW_CONFIDENCE_REASONS for sample in self.samples):
            final_reason = 'low_confidence'
        elif any(sample.reason == 'exception' for sample in self.samples):
            final_reason = 'exception'
        else:
            final_reason = reason

        self.result = FlipReadResult(
            status='unknown',
            value=None,
            rank=None,
            suit='',
            confirmed_frames=self.streak_count,
            reason=final_reason,
            elapsed_ms=max(0.0, (float(now) - self.started_at) * 1000.0),
            rect=None,
            samples=tuple(self.samples),
        )
        return self.result


def evaluate_legacy_challenge(
    daily_coins: int,
    current_cashout: int,
    next_reward: int,
    *,
    is_first_round: bool,
    flip_result: FlipReadResult | None,
    counter: Any,
    target_limit: int = 19800,
    sprint_cashout_goal: int = 10000,
    min_win_rate: float = 0.60,
) -> ChallengeDecision:
    win_rate: float | None = None
    if is_first_round:
        flip_state = 'first_round'
        header = '[风控] 本局首轮未猜牌，沿用首轮挑战判断。'
    elif flip_result is not None and flip_result.status == 'confirmed' and flip_result.value is not None:
        flip_state = 'confirmed'
        _, win_rate = counter.get_best_choice_and_rate(flip_result.value)
        rank_label = flip_result.rank or str(flip_result.value)
        header = f'[风控] 基于翻牌读值 ({rank_label})，下一轮真实胜率为: {win_rate:.2%}'
    else:
        flip_state = 'unknown'
        unknown_reason = flip_result.reason if flip_result is not None else 'missing'
        header = f'[风控] 翻牌读值未知 ({unknown_reason})，不伪造胜率。'

    if daily_coins >= target_limit:
        if current_cashout >= sprint_cashout_goal:
            return ChallengeDecision(
                action='cashout',
                reason='sprint_goal_reached',
                win_rate=win_rate,
                flip_state=flip_state,
                log_lines=(
                    header,
                    f'终极目标达成！在手奖金已达 {current_cashout} (超1w)，安全提现。',
                ),
            )
        return ChallengeDecision(
            action='challenge',
            reason='sprint_chase_10k',
            win_rate=win_rate,
            flip_state=flip_state,
            log_lines=(
                header,
                f'冲刺期继续追击（目标在手1w）！当前在手 {current_cashout}，冲刺 {next_reward}。',
            ),
        )

    if daily_coins + current_cashout <= target_limit and daily_coins + next_reward > target_limit:
        return ChallengeDecision(
            action='cashout',
            reason='limit_padding_cashout',
            win_rate=win_rate,
            flip_state=flip_state,
            log_lines=(
                header,
                f'提现(+{current_cashout})在安全线内，再翻倍(+{next_reward})总额将达 {daily_coins + next_reward} 提前破限，收手垫刀。',
            ),
        )

    if daily_coins + current_cashout > target_limit:
        if current_cashout >= sprint_cashout_goal:
            return ChallengeDecision(
                action='cashout',
                reason='crossing_limit_goal_reached',
                win_rate=win_rate,
                flip_state=flip_state,
                log_lines=(
                    header,
                    f'垫刀途中在手直接达 {current_cashout} (超1w)，直接收手。',
                ),
            )
        return ChallengeDecision(
            action='challenge',
            reason='crossing_limit_chase_10k',
            win_rate=win_rate,
            flip_state=flip_state,
            log_lines=(
                header,
                f'提现此笔(+{current_cashout})总额将达 {daily_coins + current_cashout} 破限且未破万，继续搏翻倍。',
            ),
        )

    if flip_state == 'first_round':
        return ChallengeDecision(
            action='challenge',
            reason='first_round_challenge',
            win_rate=None,
            flip_state=flip_state,
            log_lines=(
                header,
                '首轮利润安全且再翻倍不会超限，继续挑战翻倍。',
            ),
        )

    if flip_state == 'unknown':
        return ChallengeDecision(
            action='cashout',
            reason='unknown_flip_cashout',
            win_rate=None,
            flip_state=flip_state,
            log_lines=(
                header,
                f'普通保守分支因翻牌读值未知，安全提现 {current_cashout}。',
            ),
        )

    assert win_rate is not None
    if win_rate < min_win_rate:
        return ChallengeDecision(
            action='cashout',
            reason='low_win_rate_cashout',
            win_rate=win_rate,
            flip_state=flip_state,
            log_lines=(
                header,
                f'发育局胜率偏低 ({win_rate:.2%})，提现 {current_cashout} 垫刀。',
            ),
        )

    return ChallengeDecision(
        action='challenge',
        reason='high_win_rate_challenge',
        win_rate=win_rate,
        flip_state=flip_state,
        log_lines=(
            header,
            '利润安全且再翻倍不会超限，继续追击翻倍。',
        ),
    )


class FlipDebugLogger:
    def __init__(self, *, enabled: bool | None = None, base_dir: Path | None = None):
        if enabled is None:
            flag = os.environ.get('HOLODORI_HIGH_LOW_DEBUG', '').strip().lower()
            enabled = flag in ('1', 'true', 'yes', 'on')
        self.enabled = bool(enabled)
        self.session_dir: Path | None = None
        self.events_path: Path | None = None
        if self.enabled:
            root = Path(base_dir) if base_dir is not None else self._default_dir()
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
            self.session_dir = root / f'flip-debug-{stamp}'
            self.session_dir.mkdir(parents=True, exist_ok=True)
            self.events_path = self.session_dir / 'events.jsonl'

    @staticmethod
    def _default_dir() -> Path:
        base = Path(os.environ.get('LOCALAPPDATA', str(Path.cwd())))
        return base / 'Holodori-Auto' / 'diagnostics' / 'high_low'

    def _write(self, record: dict[str, Any]) -> None:
        if not self.enabled or self.events_path is None:
            return
        try:
            with self.events_path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + '\n')
        except OSError:
            pass

    def save_card_crop(
        self,
        hand_id: int,
        guess_index: int,
        sample_index: int,
        frame: Any,
        rect: tuple[int, int, int, int] | None,
    ) -> str | None:
        if not self.enabled or self.session_dir is None or rect is None or frame is None:
            return None
        try:
            x, y, w, h = rect
            sh, sw = frame.shape[:2]
            x0 = max(0, x)
            y0 = max(0, y)
            x1 = min(sw, x + w)
            y1 = min(sh, y + h)
            if x1 <= x0 or y1 <= y0:
                return None
            crop = frame[y0:y1, x0:x1]
            name = f'h{hand_id:03d}_g{guess_index:02d}_f{sample_index:02d}.png'
            path = self.session_dir / name
            ok, encoded = cv2.imencode('.png', crop)
            if ok:
                path.write_bytes(encoded.tobytes())
                return name
        except Exception:
            pass
        return None

    def log_guess_click(
        self,
        *,
        hand_id: int,
        guess_index: int,
        shown_rank: str,
        shown_value: int,
        choice: str,
        shown_win_rate: float,
        prev_flip: FlipReadResult | None,
        deck: dict[int, int],
    ) -> None:
        if not self.enabled:
            return
        prev_val = prev_flip.value if prev_flip is not None and prev_flip.status == 'confirmed' else None
        self._write({
            'event': 'guess_click',
            'hand_id': hand_id,
            'guess_index': guess_index,
            'shown_rank': shown_rank,
            'shown_value': shown_value,
            'choice': choice,
            'shown_win_rate': round(shown_win_rate, 6),
            'prev_flip_value': prev_val,
            'formal_vs_flip_mismatch': prev_val is not None and prev_val != shown_value,
            'deck': {str(k): int(v) for k, v in sorted(deck.items())},
        })

    def log_flip_result(
        self,
        *,
        hand_id: int,
        guess_index: int,
        result: FlipReadResult,
        crops: list[str] | None = None,
    ) -> None:
        if not self.enabled:
            return
        self._write({
            'event': 'flip_result',
            'hand_id': hand_id,
            'guess_index': guess_index,
            'status': result.status,
            'value': result.value,
            'rank': result.rank,
            'suit': result.suit,
            'confirmed_frames': result.confirmed_frames,
            'reason': result.reason,
            'elapsed_ms': round(result.elapsed_ms, 2),
            'rect': list(result.rect) if result.rect is not None else None,
            'crops': list(crops or ()),
            'samples': [asdict(sample) for sample in result.samples],
        })

    def log_challenge_decision(
        self,
        *,
        hand_id: int,
        guess_index: int,
        is_first_round: bool,
        daily_coins: int,
        current_cashout: int,
        next_reward: int,
        flip_result: FlipReadResult | None,
        deck: dict[int, int],
        decision: ChallengeDecision,
    ) -> None:
        if not self.enabled:
            return
        self._write({
            'event': 'challenge_decision',
            'hand_id': hand_id,
            'guess_index': guess_index,
            'is_first_round': is_first_round,
            'daily_coins': daily_coins,
            'current_cashout': current_cashout,
            'next_reward': next_reward,
            'flip_status': flip_result.status if flip_result is not None else 'none',
            'flip_value': flip_result.value if flip_result is not None else None,
            'flip_reason': flip_result.reason if flip_result is not None else 'none',
            'deck_remaining': int(sum(deck.values())),
            'win_rate': None if decision.win_rate is None else round(decision.win_rate, 6),
            'action': decision.action,
            'reason': decision.reason,
        })
