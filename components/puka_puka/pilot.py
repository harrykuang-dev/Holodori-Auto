"""Read a solo match, choose moves, and verify each click against the next frame."""

import time
from collections import deque
from functools import partial

from solver import BLUE, KING, NAMES, Position, moves, recommend, square, terminal
from stages import CHALLENGE_ENTRIES, CLICK, MENU_STATES, REFILL_STATES, RESULT_STATES, classify_screen
from vision import (ReplyTrackingMismatch, VisionError, hand_inventory, hand_read, highlighted, is_ready,
                    match_position, observe_position, point, read_position, selected_layout_visible,
                    selected_piece, source_arrow)


POST_MATCH_OVERLAYS = {"reward", "event_next"}


class StopPlay(RuntimeError):
    pass


class PreClickCheckFailed(StopPlay):
    pass


class NoFreshBoardSample(VisionError):
    pass


class BoardWindow:
    def __init__(self, rows, confirmed=None):
        self.rows = rows
        self.samples = deque(maxlen=8)
        self.confirmed = confirmed

    @staticmethod
    def agreed(votes):
        for value, times in votes.items():
            if (len(times) >= 3 and times[-1] - times[0] >= .35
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


def next_player_position(frame, pos, move):
    if not is_ready(frame):
        raise VisionError("等待我方回合")
    after = pos.next(move)
    hands = hand_inventory(frame)
    replies = (after.next(reply) for reply in moves(after))
    candidates = [reply for reply in replies if terminal(reply) is None]
    # The game can show the blue legend before the opponent's move is visible.
    candidates.append(after)
    observed = match_position(frame, candidates, previous=after, hands=hands)
    if observed == after:
        raise VisionError("等待對方完成落子")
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


def select_move(game, pos, move, read_current):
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
            frame, _ = wait_for(game, unchanged, 4, stable_for=.3)
        except StopPlay as error:
            if attempt == 0:
                raise PreClickCheckFailed(str(error)) from error
            raise
        game.click(*source_point(frame, pos, move))
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            try:
                selected = game.capture()
            except VisionError:
                pass
            else:
                if selection_ready(selected, pos, move):
                    return
            time.sleep(.10)
    raise StopPlay(f"无法确认 {move.label()} 的选中标记和合法落点")


def choose(pos, history, notify):
    seconds = 15.0 if pos.rows == 4 else 4.0
    result, depth, choices, _ = recommend(pos, history, seconds=seconds, online=True)
    move = choices[0]
    notify("move", move.label(), result, depth)
    return move


def wait_for(game, read, seconds, *, stable_for=0):
    start = time.monotonic()
    last = None
    first_seen = start
    error = "画面尚未就绪"
    while time.monotonic() - start < seconds:
        try:
            frame = game.capture()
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
    raise StopPlay(error)


def wait_menu(game, allowed, seconds=30, *, stable_for=0):
    def read(frame):
        state = classify_screen(frame)
        if state in allowed:
            return state
        raise VisionError("未能確認下一個遊戲畫面。")

    return wait_for(game, read, seconds, stable_for=stable_for)[1]


def prepare(game, notify, *, auto_refill=False):
    entries = {"hub", "stage_start"} | CHALLENGE_ENTRIES
    allowed = ({"tutorial", "board", "team_auto", "team_start"}
               | entries | POST_MATCH_OVERLAYS | RESULT_STATES)
    retry_entry = None
    refilled = False
    notify("waiting_entry")

    def read_board_or_result(frame):
        scene = classify_screen(frame)
        if scene == "board":
            return read_position(frame)
        if scene in RESULT_STATES:
            return scene
        return None

    while True:
        state = wait_menu(game, allowed | REFILL_STATES, 50, stable_for=.55)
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
                state = wait_menu(game, REFILL_STATES | RESULT_STATES | {retry_entry, "board"}, stable_for=.55)
        if state in REFILL_STATES:
            try:
                state = wait_menu(game, {"refill"} | RESULT_STATES, 4, stable_for=.45)
            except StopPlay as error:
                raise StopPlay('無法確認一瓶道具的補充選項。') from error
            if state in RESULT_STATES:
                return state
            notify("refilling")
            game.click(*CLICK["refill"])
            refilled = True
            if retry_entry:
                allowed.add(retry_entry)
            state = wait_menu(game, allowed, stable_for=.55)
        if state in RESULT_STATES:
            return state
        if state == "board":
            frame, ready = wait_for(game, read_board_or_result, 8, stable_for=.4)
            if isinstance(ready, str) and ready in RESULT_STATES:
                return ready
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


def settle(game, state, notify):
    notify("waiting_result")
    # The stage carousel can appear briefly before the reward overlay opens.
    pending = RESULT_STATES | POST_MATCH_OVERLAYS | {"tutorial"}
    while state not in MENU_STATES:
        game.click(*CLICK[state])
        pending.discard(state)
        if state == "result_ok" or state in POST_MATCH_OVERLAYS:
            pending.discard("result")
        state = wait_menu(game, MENU_STATES | pending, stable_for=1.2)


def play_match(game, frame, pos, notify):
    history = []
    read_current = partial(read_position, rows=pos.rows)
    endings = RESULT_STATES | CHALLENGE_ENTRIES | POST_MATCH_OVERLAYS | {"tutorial"}
    while True:
        if terminal(pos) is not None or not any(moves(pos)):
            return wait_menu(game, endings, 32, stable_for=.7)
        move = choose(pos, history, notify)
        try:
            select_move(game, pos, move, read_current)
        except PreClickCheckFailed:
            notify("waiting_board")
            recovery = BoardWindow(pos.rows)

            def read_recovery(new_frame):
                scene = classify_screen(new_frame)
                if scene in endings:
                    return scene
                return recovery(new_frame, timestamp=getattr(game, "frame_timestamp", None))

            frame, recovered = wait_for(game, read_recovery, 8)
            if isinstance(recovered, str):
                return recovered
            if recovered != pos:
                history.clear()
            pos = recovered
            if terminal(pos) is not None or not any(moves(pos)):
                return wait_menu(game, endings, 32, stable_for=.7)
            move = choose(pos, history, notify)
            select_move(game, pos, move, BoardWindow(pos.rows, confirmed=pos))
        game.click(*point(move.target, selected=True, rows=pos.rows))
        after = pos.next(move)
        history.extend((pos, after))
        mismatch_since = None
        reply_window = None

        def read_reply(new_frame, previous=pos, submitted=move):
            return next_player_position(new_frame, previous, submitted)

        def read_next(new_frame):
            nonlocal mismatch_since, reply_window
            scene = classify_screen(new_frame)
            if scene != "board":
                mismatch_since = reply_window = None
            if scene in endings:
                return scene
            # Do not accept the old board or end-of-turn animation as the opponent's response.
            if after.turn not in after.board:
                return None
            if reply_window is None:
                try:
                    return read_reply(new_frame)
                except VisionError as error:
                    if scene != "board":
                        raise
                    now = time.monotonic()
                    if mismatch_since is None and isinstance(error, ReplyTrackingMismatch):
                        mismatch_since = now
                    if mismatch_since is None or now - mismatch_since < 4:
                        raise
                    reply_window = BoardWindow(pos.rows)
                    notify("waiting_board")
            recovered = reply_window(new_frame, timestamp=getattr(game, "frame_timestamp", None))
            if recovered.board in (pos.board, after.board):
                reply_window.confirmed = None
                raise VisionError("等待對方完成落子")
            return recovered

        # The result splash can flash before the stage's tutorial overlay opens.
        frame, reply = wait_for(game, read_next, 32, stable_for=.7)
        if isinstance(reply, str):
            return reply
        pos = reply
        if reply_window is None:
            read_current = read_reply
            changes = [f"{square(i)}={NAMES[abs(p)] or '空'}" for i, p in enumerate(pos.board)
                       if p != after.board[i]]
            notify("reply", move.label(), "，".join(changes))
        else:
            history.clear()
            read_current = BoardWindow(pos.rows, confirmed=pos)
        if history.count(pos) >= 2:
            try:
                return wait_menu(game, endings, 2.5, stable_for=.55)
            except StopPlay:
                # The game may still allow a move after a non-consecutive repetition.
                pass


def run(game, rounds, notify, *, auto_refill=False):
    for number in range(1, rounds + 1):
        entry = prepare(game, notify, auto_refill=auto_refill)
        if isinstance(entry, str):
            result = entry
        else:
            frame, pos = entry
            result = play_match(game, frame, pos, notify)
        notify("completed", number, rounds)
        settle(game, result, notify)
