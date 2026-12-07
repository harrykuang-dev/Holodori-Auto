"""Read a solo match, choose moves, and verify each click against the next frame."""
from __future__ import annotations

import threading
import time
from collections import deque
from functools import partial

import numpy as np

from board_model import fuse_probabilities
from solver import (BLUE, KING, NAMES, Position, lookup_offline_book, moves, recommend,
                    reset_native_search_cache, square, terminal)
from stages import (CHALLENGE_ENTRIES, CLICK, MENU_STATES, REFILL_STATES, RESULT_STATES,
                    classify_screen, replay_card_ready)
from vision import (ReplyTrackingMismatch, VisionError, hand_inventory, hand_read, highlighted, is_ready,
                    match_position, observe_position, point, read_position, selected_layout_visible,
                    selected_piece, source_arrow)


POST_MATCH_OVERLAYS = {"reward", "event_next"}
FUSED_MIN_SAMPLES = 4
FUSED_MIN_SPAN = 0.30
REPLY_STABLE_SECONDS = 0.50
PRECLICK_STABLE_SECONDS = 0.15
SELECTION_SETTLE_SECONDS = 0.12
REPLAY_STAGE_STABLE_SECONDS = 2.0
UNSUBMITTED_GRACE_SECONDS = 0.80
UNSUBMITTED_CONFIRM_SECONDS = 0.90
MAX_SUBMIT_RETRIES = 2
_MOVE_NOT_SUBMITTED = object()


class StopPlay(RuntimeError):
    pass


class PreClickCheckFailed(StopPlay):
    pass


class NoFreshBoardSample(VisionError):
    pass


class WaitingForOpponent(VisionError):
    """Board still matches our own post-move state while opponent animation/turn plays out."""
    pass


class BoardWindow:
    def __init__(self, rows, confirmed=None):
        self.rows = rows
        self.samples = deque(maxlen=8)
        self.confirmed = confirmed

    @staticmethod
    def agreed(votes, *, min_votes=3, min_span=.35):
        for value, times in votes.items():
            if (len(times) >= min_votes and times[-1] - times[0] >= min_span
                    and all(len(other_times) < 2 for other, other_times in votes.items() if other != value)):
                return value
        return None

    def square(self, index):
        if all(sample.empty[index] for sample in self.samples):
            return 0
        votes = {}
        for sample in self.samples:
            piece = sample.pieces[index]
            if piece is not None:
                votes.setdefault(piece, []).append(sample.timestamp)
        agreed = self.agreed(votes)
        if agreed is not None:
            return agreed
        if self.confirmed:
            known = self.confirmed.board[index]
            if known and all(len(times) < 2 for piece, times in votes.items() if piece != known):
                return known
        return None

    def _probabilistic_board(self):
        prob_samples = [sample for sample in self.samples if sample.probs is not None]
        if len(prob_samples) < FUSED_MIN_SAMPLES:
            return None
        span = prob_samples[-1].timestamp - prob_samples[0].timestamp
        if span < FUSED_MIN_SPAN:
            return None
        board, _ = fuse_probabilities([sample.probs for sample in prob_samples[-6:]])
        if None in board or board.count(KING) != 1 or board.count(-KING) != 1:
            return None
        hands = {}
        for sample in prob_samples[-6:]:
            hands.setdefault((sample.blue, sample.orange), []).append(sample.timestamp)
        agreed_hands = self.agreed(hands, min_votes=FUSED_MIN_SAMPLES - 1, min_span=FUSED_MIN_SPAN)
        if agreed_hands is None:
            return None
        return Position(board, *agreed_hands)

    def __call__(self, frame, *, timestamp=None):
        if timestamp is not None and self.samples and timestamp <= self.samples[-1].timestamp:
            raise NoFreshBoardSample("等待新的棋盤畫面")
        try:
            if not is_ready(frame):
                raise VisionError("等待我方回合")
            sample = observe_position(frame, rows=self.rows,
                                      timestamp=time.monotonic() if timestamp is None else timestamp)
        except VisionError:
            self.samples.clear()
            self.confirmed = None
            raise
        self.samples.append(sample)

        # Fast probabilistic log-probability fusion when full model probabilities are present.
        if all(item.probs is not None for item in self.samples):
            if len(self.samples) < FUSED_MIN_SAMPLES:
                raise VisionError("正在重新讀取棋盤")
            fused = self._probabilistic_board()
            if fused is not None:
                self.confirmed = fused
                return self.confirmed
            if len(self.samples) < self.samples.maxlen:
                raise VisionError("正在重新讀取棋盤")
            raise VisionError("尚未確認重新讀取的棋盤")

        # Discrete vote fallback (preserves unit-test contracts when probs is None).
        if len(self.samples) < self.samples.maxlen:
            raise VisionError("正在重新讀取棋盤")
        board = tuple(self.square(index) for index in range(self.rows * 4))
        if None in board or board.count(KING) != 1 or board.count(-KING) != 1:
            raise VisionError("尚未確認重新讀取的棋盤")
        hands = {}
        for sample in self.samples:
            hands.setdefault((sample.blue, sample.orange), []).append(sample.timestamp)
        agreed_hands = self.agreed(hands)
        if agreed_hands is None:
            raise VisionError("尚未確認候補棋子")
        self.confirmed = Position(board, *agreed_hands)
        return self.confirmed


def next_player_position(frame, pos, move, *, recorder=None):
    if not is_ready(frame):
        raise VisionError("等待我方回合")
    after = pos.next(move)
    hands = hand_inventory(frame)
    replies = (after.next(reply) for reply in moves(after))
    candidates = [reply for reply in replies if terminal(reply) is None]
    # The game can show the blue legend before the opponent's move is visible.
    candidates.append(after)
    report = {} if recorder is not None else None
    if report is not None:
        observed = match_position(frame, candidates, previous=after, hands=hands, report=report)
    else:
        observed = match_position(frame, candidates, previous=after, hands=hands)
    if observed == after:
        raise WaitingForOpponent("等待對方完成落子")
    if recorder is not None and report is not None:
        recorder.event(
            "reply_matched",
            rows=observed.rows,
            move=move.label(),
            ll_gap=report.get("ll_gap"),
            latency_ms=report.get("latency_ms"),
            min_prob=(report.get("summary") or {}).get("min_prob"),
            worst_square=(report.get("summary") or {}).get("worst_square"),
        )
        recorder.maybe_capture_low_confidence("reply_match", frame, report, rows=observed.rows, move_label=move.label())
    return observed


def source_point(frame, pos, move):
    if move.source >= 0:
        return point(move.source, rows=pos.rows)
    capture_icons = hand_read(frame, BLUE)
    candidates = [(x, y) for x, y, p in capture_icons if p == -move.source]
    if hand_inventory(frame) != (pos.blue, pos.orange) or not candidates:
        raise StopPlay("无法确认部署用的候补图标")
    return candidates[0]


def selection_ready(frame, pos, move):
    piece = abs(pos.board[move.source]) if move.source >= 0 else -move.source
    return (not is_ready(frame) and selected_piece(frame, piece)
            and selected_layout_visible(frame, pos.rows)
            and (move.source < 0 or source_arrow(frame, move.source, rows=pos.rows))
            and highlighted(frame, move.target, rows=pos.rows))


def selection_active(frame, pos, move):
    """True while the selected vertical board layout stays active (tolerates cyan highlight pulse)."""
    piece = abs(pos.board[move.source]) if move.source >= 0 else -move.source
    return (not is_ready(frame) and selected_piece(frame, piece)
            and selected_layout_visible(frame, pos.rows))


def _matches_unchanged_position(frame, pos: Position) -> bool:
    """True if frame cleanly shows the exact pre-move Position (same board and reserves)."""
    if not is_ready(frame):
        return False
    try:
        hands = hand_inventory(frame)
        if hands != (pos.blue, pos.orange):
            return False
        return match_position(frame, [pos], previous=pos, hands=hands) == pos
    except VisionError:
        return False


def select_move(game, pos, move, read_current, *, recorder=None):
    def unchanged(frame):
        if isinstance(read_current, BoardWindow):
            observed = read_current(frame, timestamp=getattr(game, "frame_timestamp", None))
        else:
            observed = read_current(frame)
        if observed != pos:
            raise VisionError("求解期间棋盘已变化")
        return pos

    for attempt in range(2):
        # Retry a source click only after confirming the same unselected board.
        try:
            frame, _ = wait_for(game, unchanged, 4, stable_for=PRECLICK_STABLE_SECONDS, recorder=recorder,
                                diag_label=f"preclick_{attempt}", diag_rows=getattr(pos, "rows", None))
        except StopPlay as error:
            if attempt == 0:
                raise PreClickCheckFailed(str(error)) from error
            raise
        game.click(*source_point(frame, pos, move))
        deadline = time.monotonic() + 4
        last_selected = None
        ready_since = None
        while time.monotonic() < deadline:
            try:
                selected = game.capture()
                last_selected = selected
                if recorder is not None:
                    recorder.observe_frame(selected, getattr(game, "frame_timestamp", None))
            except VisionError:
                ready_since = None
            else:
                if ready_since is None:
                    if selection_ready(selected, pos, move):
                        ready_since = time.monotonic()
                elif selection_ready(selected, pos, move) or selection_active(selected, pos, move):
                    if time.monotonic() - ready_since >= SELECTION_SETTLE_SECONDS:
                        return
                else:
                    ready_since = None
            time.sleep(.08)
    if recorder is not None:
        recorder.save_snapshot("selection_failed", last_selected, rows=pos.rows,
                               extra={"move": move.label()}, move_label=move.label(), cooldown=0.0)
    raise StopPlay(f"无法确认 {move.label()} 的选中标记和合法落点")


class _TurnPrefetcher:
    """Speculatively solve an off-book candidate position during the turn-transition banner.

    Safety guarantee:
    - Never skips post-banner confirmation or pre-click verification.
    - Result is consumed ONLY if the post-banner confirmed (Position, history) matches bit-for-bit.
    - If a different position appears or waiting stops, the background search aborts via abort_flag.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._pos = None
        self._history = None
        self._abort = None
        self._done = None
        self._thread = None
        self._result = None

    def maybe_start(self, pos: Position, history: tuple) -> bool:
        if not isinstance(pos, Position) or terminal(pos) is not None:
            return False
        with self._lock:
            if self._pos == pos and self._history == history:
                return False
        # Skip spawning a thread when the offline book already answers in <0.01ms.
        if lookup_offline_book(pos, history) is not None:
            return False
        if not any(moves(pos)):
            return False
        self.cancel()
        abort = np.zeros(1, dtype=np.int8)
        done = threading.Event()
        budget = 15.0 if pos.rows == 4 else 4.0

        def _worker():
            res = None
            try:
                res = recommend(pos, history, seconds=budget, online=False, abort_flag=abort)
            except Exception:
                res = None
            finally:
                with self._lock:
                    if self._abort is abort and abort[0] == 0 and res is not None and res[2]:
                        self._result = res
                done.set()

        thread = threading.Thread(target=_worker, name="puka-prefetch", daemon=True)
        with self._lock:
            self._pos = pos
            self._history = history
            self._abort = abort
            self._done = done
            self._thread = thread
            self._result = None
        thread.start()
        return True

    def consume(self, confirmed_pos: Position, history: tuple):
        with self._lock:
            matches = (self._pos == confirmed_pos and self._history == history and self._done is not None)
            done = self._done
            abort = self._abort
        if not matches:
            self.cancel()
            return None
        done.wait()
        with self._lock:
            res = self._result if (self._abort is abort and abort[0] == 0) else None
            self._pos = None
            self._history = None
            self._abort = None
            self._done = None
            self._thread = None
            self._result = None
        return res

    def cancel(self) -> None:
        with self._lock:
            abort = self._abort
            thread = self._thread
            self._pos = None
            self._history = None
            self._abort = None
            self._done = None
            self._thread = None
            self._result = None
        if abort is not None:
            abort[0] = 1
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.15)


def choose(pos, history, notify, *, recorder=None, prefetched=None):
    seconds = 15.0 if pos.rows == 4 else 4.0
    used_prefetch = prefetched is not None
    if used_prefetch:
        result, depth, choices, source = prefetched
    else:
        result, depth, choices, source = recommend(pos, history, seconds=seconds, online=False)
    move = choices[0]
    if recorder is not None:
        recorder.event("move_chosen", rows=pos.rows, move=move.label(), result=result,
                       depth=depth, source=source, prefetched=used_prefetch)
    notify("move", move.label(), result, depth)
    return move


_DEFAULT_CHOOSE = choose
_DEFAULT_RECOMMEND = recommend


def wait_for(game, read, seconds, *, stable_for=0, recorder=None, diag_label="wait", diag_rows=None):
    start = time.monotonic()
    last = None
    first_seen = start
    error = "画面尚未就绪"
    last_frame = None
    while time.monotonic() - start < seconds:
        try:
            frame = game.capture()
            last_frame = frame
            if recorder is not None:
                recorder.observe_frame(frame, getattr(game, "frame_timestamp", None))
            answer = read(frame)
            now = time.monotonic()
            if answer is not None and answer == last:
                if now - first_seen >= stable_for:
                    return frame, answer
            else:
                first_seen = now
            last = answer
        except NoFreshBoardSample as reason:
            error = str(reason)
        except VisionError as reason:
            last = None
            error = str(reason)
        time.sleep(.14)
    if recorder is not None:
        recorder.save_snapshot(f"timeout_{diag_label}", last_frame, rows=diag_rows,
                               extra={"error": error, "timeout_s": seconds}, cooldown=0.0)
    raise StopPlay(error)


def wait_menu(game, allowed, seconds=30, *, stable_for=0, recorder=None):
    def read(frame):
        state = classify_screen(frame)
        if state in allowed:
            return state
        raise VisionError("未能確認下一個遊戲畫面。")

    return wait_for(game, read, seconds, stable_for=stable_for, recorder=recorder, diag_label="menu")[1]


def prepare(game, notify, *, auto_refill=False, recorder=None):
    entries = {"hub", "stage_start"} | CHALLENGE_ENTRIES
    allowed = ({"tutorial", "board", "team_auto", "team_start"}
               | entries | POST_MATCH_OVERLAYS | RESULT_STATES)
    retry_entry = None
    refilled = False
    notify("waiting_entry")

    def read_board_or_result(frame):
        scene = classify_screen(frame)
        if scene == "board":
            if recorder is not None:
                report = {}
                pos = read_position(frame, report=report)
                recorder.maybe_capture_low_confidence("initial_read", frame, report, rows=pos.rows)
                return pos
            return read_position(frame)
        if scene in RESULT_STATES:
            return scene
        return None

    def wait_entry(valid_states, timeout=50, *, stable_for=.55):
        replay_since = None

        def read(frame):
            nonlocal replay_since
            scene = classify_screen(frame)
            if scene in valid_states:
                replay_since = None
                return scene
            if "stage_start" in valid_states and replay_card_ready(frame):
                now = time.monotonic()
                if replay_since is None:
                    replay_since = now
                elif now - replay_since >= REPLAY_STAGE_STABLE_SECONDS:
                    return "stage_start"
                raise VisionError("等待確認是否重玩已通關關卡。")
            replay_since = None
            raise VisionError("未能確認下一個遊戲畫面。")

        return wait_for(game, read, timeout, stable_for=stable_for, recorder=recorder, diag_label="menu")[1]

    while True:
        state = wait_entry(allowed | REFILL_STATES, 50, stable_for=.55)
        if state in REFILL_STATES or state == "challenge_low_energy":
            if not auto_refill:
                raise StopPlay('能量不足。可手動補充，或開啟「自動補充能量」後再開始。')
            if refilled:
                raise StopPlay('補充後仍然需要能量，已停止本次入場。')
            if state == "challenge_low_energy":
                # The pink card opens the refill dialog when the cost is red.
                retry_entry = "challenge_continue"
                allowed.discard(state)
                game.click(*CLICK[retry_entry])
                state = wait_menu(game, REFILL_STATES | RESULT_STATES | {retry_entry, "board"},
                                  stable_for=.55, recorder=recorder)
        if state in REFILL_STATES:
            try:
                state = wait_menu(game, {"refill"} | RESULT_STATES, 4, stable_for=.45, recorder=recorder)
            except StopPlay as error:
                raise StopPlay('無法確認一瓶道具的補充選項。') from error
            if state in RESULT_STATES:
                return state
            notify("refilling")
            game.click(*CLICK["refill"])
            refilled = True
            if retry_entry:
                allowed.add(retry_entry)
            state = wait_entry(allowed, 30, stable_for=.55)
        if state in RESULT_STATES:
            return state
        if state == "board":
            frame, ready = wait_for(game, read_board_or_result, 8, stable_for=.4,
                                    recorder=recorder, diag_label="initial_board")
            if isinstance(ready, str) and ready in RESULT_STATES:
                return ready
            if recorder is not None:
                recorder.event("match_started", rows=ready.rows, board=list(ready.board),
                               hands=[list(ready.blue), list(ready.orange)])
            return frame, ready
        game.click(*CLICK[state])
        allowed.remove(state)
        if state in ("stage_start", "challenge_continue", "team_auto", "team_start"):
            allowed -= entries
        if state == 'team_start':
            allowed.discard('team_auto')
        if state in ("stage_start", "challenge_continue"):
            retry_entry = state
            notify("waiting_board")


def settle(game, state, notify, *, recorder=None):
    notify("waiting_result")
    # The stage carousel can appear briefly before the reward overlay opens.
    pending = RESULT_STATES | POST_MATCH_OVERLAYS | {"tutorial"}
    while state not in MENU_STATES:
        game.click(*CLICK[state])
        pending.discard(state)
        if state == "result_ok" or state in POST_MATCH_OVERLAYS:
            pending.discard("result")
        state = wait_menu(game, MENU_STATES | pending, stable_for=1.2, recorder=recorder)


def play_match(game, frame, pos, notify, *, recorder=None):
    history = []
    reset_native_search_cache()
    read_current = partial(read_position, rows=pos.rows)
    endings = RESULT_STATES | CHALLENGE_ENTRIES | POST_MATCH_OVERLAYS | {"tutorial"}
    prefetched_result = None
    submit_retries = 0
    while True:
        if terminal(pos) is not None or not any(moves(pos)):
            return wait_menu(game, endings, 32, stable_for=.7, recorder=recorder)
        if prefetched_result is not None and choose is _DEFAULT_CHOOSE:
            move = (choose(pos, history, notify, recorder=recorder, prefetched=prefetched_result)
                    if recorder is not None
                    else choose(pos, history, notify, prefetched=prefetched_result))
        else:
            move = choose(pos, history, notify, recorder=recorder) if recorder is not None else choose(pos, history, notify)
        prefetched_result = None
        try:
            select_move(game, pos, move, read_current, recorder=recorder) if recorder is not None else select_move(game, pos, move, read_current)
        except PreClickCheckFailed:
            notify("waiting_board")
            if recorder is not None:
                recorder.event("preclick_recovery_start", rows=pos.rows, move=move.label())
            recovery = BoardWindow(pos.rows)

            def read_recovery(new_frame):
                scene = classify_screen(new_frame)
                if scene in endings:
                    return scene
                return recovery(new_frame, timestamp=getattr(game, "frame_timestamp", None))

            frame, recovered = wait_for(game, read_recovery, 8, recorder=recorder,
                                        diag_label="preclick_recovery", diag_rows=pos.rows)
            if isinstance(recovered, str):
                return recovered
            if recovered != pos:
                history.clear()
                submit_retries = 0
            pos = recovered
            if recorder is not None:
                recorder.event("preclick_recovery_done", rows=pos.rows, board=list(pos.board))
            if terminal(pos) is not None or not any(moves(pos)):
                return wait_menu(game, endings, 32, stable_for=.7, recorder=recorder)
            move = choose(pos, history, notify, recorder=recorder) if recorder is not None else choose(pos, history, notify)
            if recorder is not None:
                select_move(game, pos, move, BoardWindow(pos.rows, confirmed=pos), recorder=recorder)
            else:
                select_move(game, pos, move, BoardWindow(pos.rows, confirmed=pos))
        game.click(*point(move.target, selected=True, rows=pos.rows))
        submitted_at = time.monotonic()
        after = pos.next(move)
        history.extend((pos, after))
        history_snapshot = tuple(history)
        mismatch_since = None
        unchanged_pos_since = None
        stuck_selected_since = None
        stuck_reclicks = 0
        reply_window = None
        prefetcher = _TurnPrefetcher() if (choose is _DEFAULT_CHOOSE and recommend is _DEFAULT_RECOMMEND) else None

        def read_reply(new_frame, previous=pos, submitted=move):
            if recorder is not None:
                return next_player_position(new_frame, previous, submitted, recorder=recorder)
            return next_player_position(new_frame, previous, submitted)

        def read_next(new_frame):
            nonlocal mismatch_since, unchanged_pos_since, stuck_selected_since, stuck_reclicks, submitted_at, reply_window
            scene = classify_screen(new_frame)
            if scene != "board":
                mismatch_since = reply_window = None
                unchanged_pos_since = None
            if scene in endings:
                if prefetcher is not None:
                    prefetcher.cancel()
                return scene
            # If the target click was dropped and the game remained in selection mode, re-click target cleanly.
            if scene != "board" and isinstance(new_frame, np.ndarray) and selection_ready(new_frame, pos, move):
                now = time.monotonic()
                if stuck_selected_since is None:
                    stuck_selected_since = now
                elif now - stuck_selected_since >= 0.70 and stuck_reclicks < MAX_SUBMIT_RETRIES:
                    stuck_reclicks += 1
                    stuck_selected_since = None
                    submitted_at = now
                    if recorder is not None:
                        recorder.event("target_reclick_while_selected", rows=pos.rows,
                                       move=move.label(), attempt=stuck_reclicks)
                    game.click(*point(move.target, selected=True, rows=pos.rows))
                raise VisionError("等待目標點擊生效")
            stuck_selected_since = None
            # Do not accept the old board or end-of-turn animation as the opponent's response.
            if after.turn not in after.board:
                now = time.monotonic()
                if (scene == "board"
                        and now - submitted_at >= UNSUBMITTED_GRACE_SECONDS
                        and _matches_unchanged_position(new_frame, pos)):
                    if unchanged_pos_since is None:
                        unchanged_pos_since = now
                    elif now - unchanged_pos_since >= UNSUBMITTED_CONFIRM_SECONDS:
                        return _MOVE_NOT_SUBMITTED
                else:
                    unchanged_pos_since = None
                return None
            if reply_window is None:
                try:
                    matched = read_reply(new_frame)
                except WaitingForOpponent:
                    # Board cleanly reflects our own move (e.g. during promotion animation); not a tracking mismatch.
                    mismatch_since = None
                    unchanged_pos_since = None
                    raise
                except VisionError as error:
                    if scene != "board":
                        unchanged_pos_since = None
                        raise
                    now = time.monotonic()
                    if mismatch_since is None and isinstance(error, ReplyTrackingMismatch):
                        mismatch_since = now
                    # Detect missed/cancelled target click: board and reserves stayed strictly at pre-move `pos`.
                    if (isinstance(error, ReplyTrackingMismatch)
                            and now - submitted_at >= UNSUBMITTED_GRACE_SECONDS
                            and _matches_unchanged_position(new_frame, pos)):
                        if unchanged_pos_since is None:
                            unchanged_pos_since = now
                        elif now - unchanged_pos_since >= UNSUBMITTED_CONFIRM_SECONDS:
                            return _MOVE_NOT_SUBMITTED
                        raise
                    unchanged_pos_since = None
                    if mismatch_since is None or now - mismatch_since < 4:
                        raise
                    if prefetcher is not None:
                        prefetcher.cancel()
                    if recorder is not None:
                        recorder.save_snapshot("reply_tracking_fallback", new_frame, rows=pos.rows,
                                               extra={"error": str(error), "move": move.label()},
                                               move_label=move.label(), cooldown=2.0)
                    reply_window = BoardWindow(pos.rows)
                    notify("waiting_board")
                else:
                    unchanged_pos_since = None
                    if prefetcher is not None:
                        prefetcher.maybe_start(matched, history_snapshot)
                    return matched
            recovered = reply_window(new_frame, timestamp=getattr(game, "frame_timestamp", None))
            if recovered == pos:
                return _MOVE_NOT_SUBMITTED
            if recovered.board in (pos.board, after.board):
                reply_window.confirmed = None
                raise VisionError("等待對方完成落子")
            return recovered

        # The result splash can flash before the stage's tutorial overlay opens.
        try:
            frame, reply = wait_for(game, read_next, 32, stable_for=REPLY_STABLE_SECONDS, recorder=recorder,
                                    diag_label="reply", diag_rows=pos.rows)
        except BaseException:
            if prefetcher is not None:
                prefetcher.cancel()
            raise
        if reply is _MOVE_NOT_SUBMITTED:
            if prefetcher is not None:
                prefetcher.cancel()
            del history[-2:]
            submit_retries += 1
            if recorder is not None:
                recorder.save_snapshot("move_not_submitted_retry", frame, rows=pos.rows,
                                       extra={"move": move.label(), "attempt": submit_retries},
                                       move_label=move.label(), cooldown=0.0)
            if submit_retries > MAX_SUBMIT_RETRIES:
                raise StopPlay(f"無法確認 {move.label()} 已成功落子")
            read_current = partial(read_position, rows=pos.rows)
            continue
        submit_retries = 0
        if isinstance(reply, str):
            if prefetcher is not None:
                prefetcher.cancel()
            if recorder is not None:
                recorder.event("match_ended", state=reply)
            return reply
        if prefetcher is not None:
            if reply_window is None:
                prefetched_result = prefetcher.consume(reply, history_snapshot)
            else:
                prefetcher.cancel()
        pos = reply
        if reply_window is None:
            read_current = read_reply
            changes = [f"{square(i)}={NAMES[abs(p)] or '空'}" for i, p in enumerate(pos.board)
                       if p != after.board[i]]
            notify("reply", move.label(), "，".join(changes))
        else:
            if recorder is not None:
                recorder.event("reply_recovery_done", rows=pos.rows, board=list(pos.board))
            history.clear()
            read_current = BoardWindow(pos.rows, confirmed=pos)
        if history.count(pos) >= 2:
            try:
                return wait_menu(game, endings, 2.5, stable_for=.55, recorder=recorder)
            except StopPlay:
                # The game may still allow a move after a non-consecutive repetition.
                pass


def run(game, rounds, notify, *, auto_refill=False, recorder=None):
    for number in range(1, rounds + 1):
        if recorder is not None:
            entry = prepare(game, notify, auto_refill=auto_refill, recorder=recorder)
        else:
            entry = prepare(game, notify, auto_refill=auto_refill)
        if isinstance(entry, str):
            result = entry
        else:
            frame, pos = entry
            if recorder is not None:
                result = play_match(game, frame, pos, notify, recorder=recorder)
            else:
                result = play_match(game, frame, pos, notify)
        notify("completed", number, rounds)
        if recorder is not None:
            settle(game, result, notify, recorder=recorder)
        else:
            settle(game, result, notify)
