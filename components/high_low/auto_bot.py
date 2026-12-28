import win32api
import cv2
import ctypes
from holodori.capture import CaptureUnavailable, ClientCapture
from holodori.windows import (
    bind_mouse_api,
    client_geometry,
    enable_dpi_awareness,
    largest_named_window,
    mouse_button,
    move_cursor,
    point_belongs_to_window,
)
from ctypes import wintypes
import random
import time
import os
import json
import sys
from pathlib import Path
import ddddocr

from recognizer import CardRecognizer, read_template_image
from flip_tracker import (
    DEFAULT_MAX_POLLS,
    DEFAULT_POLL_INTERVAL_S,
    DEFAULT_TRACK_TIMEOUT_S,
    FlipDebugLogger,
    FlipReadResult,
    FlipTracker,
    HIGH_LOW_SEARCH_ZONE,
    TERMINAL_FLIP_STATES,
    evaluate_legacy_challenge,
    has_unstacked_pair,
    parse_card_value,
    select_new_card_rect,
    select_reference_card_rect,
)
from poker_core import calculate_best, JOKER_ID
from settlement import SettlementReader
from reward_vision import read_challenge_number, read_result_number as read_result_digits
from challenge_reward import ChallengeRewardReader
from phased_strategy import PhasedStrategy, infer_phased_stage
from daily_accounting import (normalize_record, parse_daily_state, read_record,
                              write_record, empty_record, record_day,
                              net_profit as calculate_net_profit)
from user_storage import USER_DATA_DIR, prepare_user_data

try:
    if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ocr = ddddocr.DdddOcr(show_ad=False)

bot_running = False
GAME_TITLE = "hololive-Dreams"
TARGET_LIMIT = 19800

APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR)).resolve()
TEMPLATE_DIR = RESOURCE_DIR / "templates"
DATA_FILE = USER_DATA_DIR / "daily_coins.json"

REFERENCE_WIDTH = 1920
REFERENCE_HEIGHT = 1080


def resource_path(*parts):
    return str(RESOURCE_DIR.joinpath(*parts))


enable_dpi_awareness()


_user32 = ctypes.windll.user32
bind_mouse_api(_user32)
_capture_context = None
_capture_source = None
_capture_after = None
_capture_timestamp = None

_user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetClientRect.restype = wintypes.BOOL
_user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_user32.ClientToScreen.restype = wintypes.BOOL
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsIconic.restype = wintypes.BOOL
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL

CARD_WIDTH = 260

REWARD_ZONE = (606, 389, 870, 253)

RESULT_REWARD_ZONE = (990, 290, 600, 150)

upcoming_card_val = None
_GRAY_TEMPLATE_CACHE = {}
_QUARTER_TEMPLATE_CACHE = {}


def get_real_card_value(card):
    if card.card_id == JOKER_ID:
        return 0
    value = parse_card_value(card)
    if value is not None:
        return value
    print(f"[警告] 识别器输出了无法解析的 Rank: '{card.rank}', ID: {card.card_id}")
    return 8


ICON_TEMPLATES = {
    "START_BET": [
        resource_path("templates", "icons", "en", "start_en.png"),
        resource_path("templates", "icons", "ja", "start_ja.png"),
        resource_path("templates", "icons", "zh", "start_zh.png"),
        resource_path("templates", "icons", "tw", "start_tw.png"),
    ],
    "HOLD_CARDS": [resource_path("templates", "icons", "tpl_replace.png")],
    "TAP_TO_PROCEED": [
        resource_path("templates", "icons", "en", "proceed_en.png"),
        resource_path("templates", "icons", "ja", "proceed_ja.png"),
        resource_path("templates", "icons", "zh", "proceed_zh.png"),
        resource_path("templates", "icons", "tw", "proceed_tw.png"),
    ],
    "HIGH_LOW": [resource_path("templates", "icons", "tpl_high.png")],
    "RESULT": [
        resource_path("templates", "icons", "en", "result_en.png"),
        resource_path("templates", "icons", "ja", "result_ja.png"),
        resource_path("templates", "icons", "zh", "result_zh.png"),
        resource_path("templates", "icons", "tw", "result_tw.png"),
    ],
    "FAIL": [
        resource_path("templates", "icons", "en", "fail_en.png"),
        resource_path("templates", "icons", "en", "toobad_en.png"),
        resource_path("templates", "icons", "ja", "fail_ja.png"),
        resource_path("templates", "icons", "ja", "toobad_ja.png"),
        resource_path("templates", "icons", "zh", "fail_zh.png"),
        resource_path("templates", "icons", "zh", "toobad_zh.png"),
        resource_path("templates", "icons", "tw", "fail_tw.png"),
        resource_path("templates", "icons", "tw", "toobad_tw.png"),
    ],
    "ASK_CHALLENGE": [
        resource_path("templates", "icons", "en", "chance_en.png"),
        resource_path("templates", "icons", "en", "success_en.png"),
        resource_path("templates", "icons", "ja", "chance_ja.png"),
        resource_path("templates", "icons", "ja", "success_ja.png"),
        resource_path("templates", "icons", "zh", "chance_zh.png"),
        resource_path("templates", "icons", "zh", "success_zh.png"),
        resource_path("templates", "icons", "tw", "chance_tw.png"),
        resource_path("templates", "icons", "tw", "success_tw.png"),
    ],
    "FULL": [
        resource_path("templates", "icons", "en", "full_en.png"),
        resource_path("templates", "icons", "ja", "full_ja.png"),
        resource_path("templates", "icons", "zh", "full_zh.png"),
        resource_path("templates", "icons", "tw", "full_tw.png"),
    ],
}

TPL_REPLACE = resource_path("templates", "icons", "tpl_replace.png")
TPL_HIGH = resource_path("templates", "icons", "tpl_high.png")
TPL_LOW = resource_path("templates", "icons", "tpl_low.png")
TPL_CHECK = resource_path("templates", "icons", "tpl_check.png")
TPL_CROSS = resource_path("templates", "icons", "tpl_cross.png")


class HighLowCounter:
    def __init__(self):
        self.deck = {i: 4 for i in range(2, 15)}

    def reset(self):
        self.deck = {i: 4 for i in range(2, 15)}

    def remove_cards(self, cards_list):
        for card_val in cards_list:
            if self.deck.get(card_val, 0) > 0:
                self.deck[card_val] -= 1

    def get_best_choice_and_rate(self, current_card):
        high_count = sum(count for val, count in self.deck.items() if val > current_card)
        low_count = sum(count for val, count in self.deck.items() if val < current_card)

        total_valid_cards = high_count + low_count
        if total_valid_cards == 0:
            return "high", 0.5

        high_rate = high_count / total_valid_cards
        low_rate = low_count / total_valid_cards

        if high_rate >= low_rate:
            return "high", high_rate
        else:
            return "low", low_rate


def find_game_window():
    return largest_named_window(GAME_TITLE)


def _get_client_geometry(hwnd):
    return client_geometry(hwnd, user32=_user32)


def _usable_client_geometry(hwnd):
    if not hwnd or not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
        return None
    try:
        rect = _get_client_geometry(hwnd)
    except OSError:
        return None
    if rect[2] < 640 or rect[3] < 360 or _user32.IsIconic(hwnd):
        return None
    return rect


def close_game_capture():
    global _capture_context, _capture_source, _capture_after, _capture_timestamp
    source = _capture_source
    _capture_context = _capture_source = _capture_after = _capture_timestamp = None
    if source is not None:
        source.close()


def capture_game_window(*, fresh=False):
    global _capture_context, _capture_source, _capture_after, _capture_timestamp
    _capture_context = None
    hwnd = find_game_window()
    rect = _usable_client_geometry(hwnd)
    if rect is None or _user32.GetForegroundWindow() != hwnd:
        close_game_capture()
        return None, 0, 0
    if _capture_source is None or _capture_source.hwnd != hwnd:
        close_game_capture()
        _capture_source = ClientCapture(hwnd, target_fps=25)
    after = _capture_timestamp if fresh and _capture_after is None else _capture_after
    try:
        packet = _capture_source.read(after=after, timeout=0 if fresh else .12,
                                      stop_requested=lambda: not bot_running)
    except (CaptureUnavailable, InterruptedError):
        return None, 0, 0
    if packet is None or packet.rect != rect:
        return None, 0, 0

    img = packet.image
    if not img.size or float(img.mean()) < 1.0:
        return None, 0, 0
    normalized = cv2.resize(img, (REFERENCE_WIDTH, REFERENCE_HEIGHT), interpolation=cv2.INTER_CUBIC)
    _capture_after = None
    _capture_timestamp = packet.timestamp
    _capture_context = (hwnd, rect)
    return normalized, rect[0], rect[1]


def _bring_game_to_front(hwnd):
    if _usable_client_geometry(hwnd) is None:
        return False
    if _user32.GetForegroundWindow() != hwnd:
        _user32.SetForegroundWindow(hwnd)
    return _user32.GetForegroundWindow() == hwnd and _usable_client_geometry(hwnd) is not None


def _can_click_capture(hwnd, rect):
    return (bot_running and _user32.GetForegroundWindow() == hwnd
            and _usable_client_geometry(hwnd) == rect)


def safe_click(rel_x, rel_y, win_left, win_top):
    global _capture_after
    if not _capture_context:
        print("[警告] 尚未取得有效游戏窗口，取消点击。")
        return False

    hwnd, rect = _capture_context
    if not _can_click_capture(hwnd, rect) or rect[:2] != (win_left, win_top):
        return False
    client_left, client_top, client_width, client_height = rect

    offset_x = random.randint(-4, 4)
    offset_y = random.randint(-4, 4)

    target_x = client_left + round(rel_x * client_width / REFERENCE_WIDTH) + offset_x
    target_y = client_top + round(rel_y * client_height / REFERENCE_HEIGHT) + offset_y

    if win32api.GetCursorPos() == (0, 0):
        raise RuntimeError("Mouse fail-safe triggered at the upper-left corner")
    move_cursor((target_x, target_y), user32=_user32)
    time.sleep(.1 + random.uniform(0.02, 0.05))
    if win32api.GetCursorPos() != (target_x, target_y) or not _can_click_capture(hwnd, rect):
        return False
    if not point_belongs_to_window(hwnd, (target_x, target_y)):
        return False
    pressed_after = time.monotonic()
    mouse_button(True, user32=_user32)
    _capture_after = pressed_after
    try:
        time.sleep(.1 + random.uniform(0.05, 0.08))
    finally:
        mouse_button(False, user32=_user32)
    time.sleep(.1 + random.uniform(0.05, 0.1))
    return True


def find_and_click_icon(screen_bgr, tpl_path, win_left, win_top, threshold=0.80):
    tpl_path = os.fspath(tpl_path)
    if not os.path.exists(tpl_path):
        print(f"❌ 找不到图标文件: {tpl_path}")
        return False

    screen_gray = cv2.cvtColor(screen_bgr, cv2.COLOR_BGR2GRAY)
    tpl_img = read_template_image(tpl_path, cv2.IMREAD_GRAYSCALE)
    res = cv2.matchTemplate(screen_gray, tpl_img, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)

    if max_val >= threshold:
        h, w = tpl_img.shape
        if safe_click(max_loc[0] + w // 2, max_loc[1] + h // 2, win_left, win_top):
            print(f"👉 成功触发点击: {os.path.basename(tpl_path)} (匹配度: {max_val:.2f} >= {threshold})")
            return True
    return False


def _load_gray_template(tpl_path):
    key = os.fspath(tpl_path)
    if key in _GRAY_TEMPLATE_CACHE:
        return _GRAY_TEMPLATE_CACHE[key]
    if not os.path.exists(key):
        return None
    tpl_img = read_template_image(key, cv2.IMREAD_GRAYSCALE)
    _GRAY_TEMPLATE_CACHE[key] = tpl_img
    return tpl_img


def _load_quarter_template(tpl_path):
    key = os.fspath(tpl_path)
    if key in _QUARTER_TEMPLATE_CACHE:
        return _QUARTER_TEMPLATE_CACHE[key]
    full = _load_gray_template(key)
    if full is None:
        return None
    th, tw = full.shape[:2]
    small = cv2.resize(full, (max(1, tw // 4), max(1, th // 4)), interpolation=cv2.INTER_AREA)
    _QUARTER_TEMPLATE_CACHE[key] = small
    return small


def is_success_prompt(screen_bgr):
    gray = cv2.cvtColor(screen_bgr, cv2.COLOR_BGR2GRAY)
    scores = {'chance': -1.0, 'success': -1.0}
    for path in ICON_TEMPLATES['ASK_CHALLENGE']:
        kind = os.path.basename(path).split('_', 1)[0]
        if kind not in scores:
            continue
        template = _load_gray_template(path)
        if template is not None and template.shape[0] <= gray.shape[0] and template.shape[1] <= gray.shape[1]:
            score = cv2.minMaxLoc(cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED))[1]
            scores[kind] = max(scores[kind], score)
    return scores['success'] >= .85 and scores['success'] >= scores['chance']


def _detect_game_state_impl(screen_bgr):
    screen_gray = cv2.cvtColor(screen_bgr, cv2.COLOR_BGR2GRAY)
    threshold = 0.85

    for state, tpl_paths in ICON_TEMPLATES.items():
        for tpl_path in tpl_paths:
            tpl_img = _load_gray_template(tpl_path)
            if tpl_img is None:
                continue
            if tpl_img.shape[0] > screen_gray.shape[0] or tpl_img.shape[1] > screen_gray.shape[1]:
                continue
            res = cv2.matchTemplate(screen_gray, tpl_img, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, _ = cv2.minMaxLoc(res)
            if max_val >= threshold:
                return state
    return "UNKNOWN"


detect_game_state = _detect_game_state_impl


def detect_flip_terminal_state(screen_bgr):
    if detect_game_state is not _detect_game_state_impl:
        state = detect_game_state(screen_bgr)
        return state if state in TERMINAL_FLIP_STATES else None
    gray = cv2.cvtColor(screen_bgr, cv2.COLOR_BGR2GRAY)
    gh, gw = gray.shape[:2]
    roi = gray[int(gh * 0.11) : int(gh * 0.58), int(gw * 0.14) : int(gw * 0.86)]
    if roi.size == 0:
        return None
    small_roi = cv2.resize(
        roi,
        (max(1, roi.shape[1] // 4), max(1, roi.shape[0] // 4)),
        interpolation=cv2.INTER_AREA,
    )
    for state in ("ASK_CHALLENGE", "FAIL", "RESULT"):
        for tpl_path in ICON_TEMPLATES[state]:
            small_tpl = _load_quarter_template(tpl_path)
            if small_tpl is None:
                continue
            if small_tpl.shape[0] > small_roi.shape[0] or small_tpl.shape[1] > small_roi.shape[1]:
                continue
            score = cv2.minMaxLoc(cv2.matchTemplate(small_roi, small_tpl, cv2.TM_CCOEFF_NORMED))[1]
            if score >= 0.85:
                full_tpl = _load_gray_template(tpl_path)
                if full_tpl is not None and full_tpl.shape[0] <= gray.shape[0] and full_tpl.shape[1] <= gray.shape[1]:
                    exact = cv2.minMaxLoc(cv2.matchTemplate(gray, full_tpl, cv2.TM_CCOEFF_NORMED))[1]
                    if exact >= 0.85:
                        return state
    return None


def _track_flipped_card(ref_rect, card_rec, debug_logger, hand_id, guess_index):
    started = time.monotonic()
    deadline = started + DEFAULT_TRACK_TIMEOUT_S
    tracker = FlipTracker(ref_rect, search_zone=HIGH_LOW_SEARCH_ZONE, started_at=started)
    crops = []
    seen_capture = _capture_source is not None

    for _ in range(DEFAULT_MAX_POLLS):
        if not bot_running:
            return tracker.finalize('cancelled', time.monotonic()), crops
        now = time.monotonic()
        if now >= deadline:
            return tracker.finalize('timeout', now), crops
        time.sleep(DEFAULT_POLL_INTERVAL_S)
        if not bot_running:
            return tracker.finalize('cancelled', time.monotonic()), crops

        had_capture = seen_capture or (_capture_source is not None)
        flip_img, _, _ = capture_game_window(fresh=True)
        if flip_img is None:
            if had_capture and _capture_source is None:
                return tracker.finalize('focus_lost', time.monotonic()), crops
            continue
        seen_capture = seen_capture or (_capture_source is not None)

        frame_ts = _capture_timestamp if _capture_timestamp is not None else time.monotonic()
        try:
            terminal = detect_flip_terminal_state(flip_img)
            frame_state = terminal if terminal is not None else 'HIGH_LOW'
            new_rects = [] if terminal is not None else find_all_card_rects(flip_img, HIGH_LOW_SEARCH_ZONE)
            prev_len = len(tracker.samples)
            result = tracker.observe(
                flip_img,
                frame_ts,
                state=frame_state,
                rects=new_rects,
                recognizer=card_rec,
            )
            if debug_logger.enabled and len(tracker.samples) > prev_len:
                sample = tracker.samples[-1]
                if sample.rect is not None:
                    crop_name = debug_logger.save_card_crop(
                        hand_id,
                        guess_index,
                        len(tracker.samples),
                        flip_img,
                        sample.rect,
                    )
                    if crop_name is not None:
                        crops.append(crop_name)
            if result is not None:
                return result, crops
        except Exception as exc:
            print(f"[翻牌读值] 跟踪帧异常: {exc}")
            return tracker.finalize('exception', time.monotonic()), crops

    return tracker.finalize('timeout', time.monotonic()), crops


def _wait_high_low_transition(ref_rect):
    started = time.monotonic()
    deadline = started + DEFAULT_TRACK_TIMEOUT_S
    seen_capture = _capture_source is not None

    for _ in range(DEFAULT_MAX_POLLS):
        if not bot_running or time.monotonic() >= deadline:
            return
        time.sleep(DEFAULT_POLL_INTERVAL_S)
        if not bot_running:
            return
        had_capture = seen_capture or (_capture_source is not None)
        flip_img, _, _ = capture_game_window(fresh=True)
        if flip_img is None:
            if had_capture and _capture_source is None:
                return
            continue
        seen_capture = seen_capture or (_capture_source is not None)
        try:
            if detect_flip_terminal_state(flip_img) is not None:
                return
            rects = find_all_card_rects(flip_img, HIGH_LOW_SEARCH_ZONE)
            new_rect, _ = select_new_card_rect(rects, ref_rect, HIGH_LOW_SEARCH_ZONE)
            if new_rect is not None:
                return
        except Exception:
            return


def find_all_card_rects(img, search_zone):
    sx, sy, sw, sh = search_zone
    roi = img[sy:sy + sh, sx:sx + sw]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)

    white_mask = cv2.inRange(hsv, (0, 0, 180), (180, 60, 255))

    contours, _ = cv2.findContours(white_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    rects = []
    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        if w > 100 and h > 150:
            rects.append((sx + x, sy + y, w, h))
    return rects


def read_screen_number(img, search_zone):
    return read_challenge_number(img, search_zone, ocr)

def read_result_number(img, search_zone):
    return read_result_digits(img, search_zone, ocr)


def load_daily_state(day=None):
    return parse_daily_state(read_record(Path(DATA_FILE), day))


def load_daily_data(day=None):
    state = load_daily_state(day)
    return state['coins'], state['fails']


def load_daily_stage(day=None):
    return load_daily_state(day)['phased_stage']


def load_daily_wins(day=None):
    state = load_daily_state(day)
    return state['wins'], state['wins_complete']


def load_daily_baseline(day=None):
    return load_daily_state(day)['profit_baseline']


def load_daily_adaptive(day=None):
    return load_daily_state(day)['phased_adaptive']


def ensure_daily_data(day=None):
    path = Path(DATA_FILE)
    if path.exists():
        original = json.loads(path.read_text(encoding='utf-8'))
        current = normalize_record(original, day)
        if current != original:
            write_record(path, current)
        return parse_daily_state(current)
    return parse_daily_state(empty_record(day))


def reset_daily_data(day=None):
    write_record(Path(DATA_FILE), empty_record(day))


def calibrate_daily_data(coins, day=None):
    if type(coins) is not int or coins < 0:
        raise ValueError('Invalid calibrated coin total')
    day = record_day() if day is None else day
    if coins == 0:
        write_record(Path(DATA_FILE), empty_record(day))
        return
    data = empty_record(day)
    data.update(
        coins=coins,
        fails=0,
        wins=0,
        wins_complete=True,
        phased_stage=infer_phased_stage(coins),
        phased_adaptive=True,
        profit_baseline=coins,
    )
    write_record(Path(DATA_FILE), data)


def save_daily_data(coins, fails, stage=None, wins=None, wins_complete=None, *, baseline=None, adaptive=None, day=None):
    day = record_day() if day is None else day
    if any(value is None for value in (stage, wins, wins_complete, baseline, adaptive)):
        previous = load_daily_state(day)
        stage = previous['phased_stage'] if stage is None else stage
        wins = previous['wins'] if wins is None else wins
        wins_complete = previous['wins_complete'] if wins_complete is None else wins_complete
        baseline = previous['profit_baseline'] if baseline is None else baseline
        adaptive = previous['phased_adaptive'] if adaptive is None else adaptive
    data = empty_record(day)
    data.update(
        coins=coins,
        fails=fails,
        phased_stage=stage,
        phased_adaptive=adaptive,
        wins=wins,
        wins_complete=wins_complete,
        profit_baseline=baseline,
    )
    write_record(Path(DATA_FILE), data)


def auto_play_loop(mode='legacy', notify=None):
    global upcoming_card_val
    try:
        return _play_loop(mode, notify)
    finally:
        upcoming_card_val = None
        close_game_capture()


def _play_loop(mode, notify):
    global upcoming_card_val
    if mode not in ('legacy', 'phased'):
        raise ValueError('Unknown strategy mode')
    session_day = record_day()
    state = load_daily_state(session_day)
    daily_coins, daily_fails = state['coins'], state['fails']
    daily_wins, wins_complete = state['wins'], state['wins_complete']
    profit_baseline = 0 if daily_coins == 0 else state['profit_baseline']
    phased_adaptive = False if daily_coins == 0 else state['phased_adaptive']
    phased = PhasedStrategy(state['phased_stage'], adaptive=phased_adaptive) if mode == 'phased' else None
    net_profit = calculate_net_profit(daily_coins, daily_fails, daily_wins, wins_complete, profit_baseline)
    def emit(kind, **values):
        if notify is not None:
            notify(kind, values)
    def emit_stats():
        emit('stats', coins=daily_coins, fails=daily_fails, wins=daily_wins,
             profit=net_profit, complete=wins_complete, day=session_day)
    if daily_coins >= 20000 or (phased is not None and phased.complete):
        emit_stats()
        emit('limit_reached')
        print('[三阶段] 今日目标或上限已完成，停止挂机。')
        return
    counter = HighLowCounter()
    card_rec = CardRecognizer(TEMPLATE_DIR)
    def refresh_record_day():
        nonlocal session_day, daily_coins, daily_fails, daily_wins, wins_complete, net_profit, profit_baseline, phased_adaptive
        current_day = record_day()
        if current_day != session_day:
            session_day = current_day
            daily_coins = daily_fails = daily_wins = net_profit = profit_baseline = 0
            wins_complete = True
            phased_adaptive = False
            if phased is not None:
                phased.stage = 0
                phased.adaptive = False
            save_daily_data(0, 0, 0, 0, True, baseline=0, adaptive=False, day=session_day)
            emit_stats()
            emit('daily_reset')
    emit_stats()
    last_state = None
    print(f"开始自动挂机... 当日累计代币: {daily_coins} | 累计失败: {daily_fails} 次 | 今日净利润: {net_profit}")

    has_tallied = False
    settlement_reader = SettlementReader()
    reward_reader = ChallengeRewardReader()
    expected_cashout = None
    has_recorded_fail = False
    debug_logger = FlipDebugLogger()
    hand_id = 0
    guess_index = 0
    round_guessed = False
    last_flip_result: FlipReadResult | None = None

    def reset_flip_state():
        nonlocal round_guessed, last_flip_result
        global upcoming_card_val
        round_guessed = False
        last_flip_result = None
        upcoming_card_val = None

    def request_cashout(frame, left, top, cash):
        nonlocal expected_cashout
        if find_and_click_icon(frame, TPL_CROSS, left, top):
            expected_cashout = cash
            return True
        return False

    if daily_coins < 20000 and bot_running:
        _bring_game_to_front(find_game_window())
    while daily_coins < 20000 and bot_running:
        refresh_record_day()
        img, win_left, win_top = capture_game_window()
        if img is None:
            if not bot_running:
                break
            if last_state != 'NO_WINDOW':
                emit('state', state='NO_WINDOW')
                last_state = 'NO_WINDOW'
                print("未取得游戏画面，请将游戏窗口完整放在同一屏幕并切到前台...")
            time.sleep(1)
            continue

        current_state = detect_game_state(img)
        if current_state != last_state:
            emit('state', state=current_state)
            last_state = current_state

        if current_state in ("START_BET", "HOLD_CARDS"):
            has_tallied = False
            settlement_reader.reset()
            reward_reader.reset_round()
            expected_cashout = None
            if phased is not None:
                phased.reset_round()
        elif current_state in ('HIGH_LOW', 'FAIL', 'RESULT'):
            reward_reader.reset_prompt()
        if current_state in ("START_BET", "HOLD_CARDS", "TAP_TO_PROCEED", "FAIL", "RESULT"):
            reset_flip_state()
        if current_state != "FAIL":
            has_recorded_fail = False

        if current_state == "UNKNOWN":
            time.sleep(0.5)
            continue

        if current_state == "START_BET":
            print("\n[状态] 初始下注")
            hand_id += 1
            guess_index = 0
            counter.reset()
            reset_flip_state()

            for tpl in ICON_TEMPLATES["START_BET"]:
                if find_and_click_icon(img, tpl, win_left, win_top):
                    break
            time.sleep(1)

        elif current_state == "HOLD_CARDS":
            print("\n[状态] 留牌阶段")
            recognized_cards, rects = card_rec.recognize(img)
            if len(recognized_cards) == 5:
                hand_ids = [c.card_id for c in recognized_cards]
                card_values = [get_real_card_value(c) for c in recognized_cards if c.card_id != JOKER_ID]
                counter.remove_cards(card_values)

                best, _ = calculate_best(hand_ids, "standard")

                for idx in best.held_indices:
                    x, y, w_box, h_box = rects[idx]
                    safe_click(x + w_box // 2, y + h_box // 2, win_left, win_top)
                    time.sleep(0.15)

                time.sleep(0.3)
                find_and_click_icon(img, TPL_REPLACE, win_left, win_top)
                time.sleep(1)

        elif current_state == "TAP_TO_PROCEED":
            h, w = img.shape[:2]
            safe_click(w // 2, h // 2, win_left, win_top)
            time.sleep(0.6)


        elif current_state == "ASK_CHALLENGE":

            if phased is not None:
                if phased.base_cash is None:
                    if is_success_prompt(img):
                        raise RuntimeError('当前已在翻倍途中，无法恢复本局成功次数。请从新一局开始。')
                    real_reward = read_screen_number(img, REWARD_ZONE)
                    next_reward = reward_reader.observe(real_reward, time.monotonic())
                    if next_reward is None:
                        time.sleep(.25)
                        continue
                    phased.start_round(next_reward // 2, daily_coins)
                elif is_success_prompt(img):
                    phased.confirm_success()
                action = phased.decide()
                goal = ('游戏自动结算' if phased.target_wins is None
                        else f'{phased.target_wins} 次成功')
                print(f'[三阶段] 第 {phased.stage + 1}/3 阶段 | '
                      f'已成功 {phased.successes} 次 | 目标: {goal} | '
                      + ('收手入账' if action == 'cashout' else '继续翻倍'))
                if action == 'cashout':
                    request_cashout(img, win_left, win_top, phased.expected_cash)
                else:
                    find_and_click_icon(img, TPL_CHECK, win_left, win_top, threshold=.55)
                time.sleep(.6)
                continue

            real_reward = read_screen_number(img, REWARD_ZONE)
            next_reward = reward_reader.observe(real_reward, time.monotonic())
            if next_reward is None:
                time.sleep(.25)
                continue
            current_cashout = next_reward // 2
            print(f"\n[账房] 当前在手现金: {current_cashout} | 挑战成功后将变为: {next_reward}")

            success_prompt = is_success_prompt(img)
            is_first_round = (not round_guessed) and (not success_prompt)
            decision = evaluate_legacy_challenge(
                daily_coins,
                current_cashout,
                next_reward,
                is_first_round=is_first_round,
                flip_result=last_flip_result,
                counter=counter,
                target_limit=TARGET_LIMIT,
            )
            for line in decision.log_lines:
                print(line)
            debug_logger.log_challenge_decision(
                hand_id=hand_id,
                guess_index=guess_index,
                is_first_round=is_first_round,
                daily_coins=daily_coins,
                current_cashout=current_cashout,
                next_reward=next_reward,
                flip_result=last_flip_result,
                deck=counter.deck,
                decision=decision,
            )
            if decision.action == 'cashout':
                request_cashout(img, win_left, win_top, current_cashout)
            else:
                find_and_click_icon(img, TPL_CHECK, win_left, win_top, threshold=0.55)

            time.sleep(0.6)
        elif current_state == "HIGH_LOW":
            if phased is not None and phased.base_cash is None:
                raise RuntimeError('当前已在翻倍途中，无法恢复本局成功次数。请从新一局开始。')
            try:
                rects = find_all_card_rects(img, HIGH_LOW_SEARCH_ZONE)
                if has_unstacked_pair(rects, HIGH_LOW_SEARCH_ZONE):
                    time.sleep(0.15)
                    continue
                current_rect = select_reference_card_rect(rects, HIGH_LOW_SEARCH_ZONE)

                if current_rect is not None:
                    single_card = card_rec.recognize_card(img, current_rect)
                    if single_card.card_id != JOKER_ID:
                        current_card_val = get_real_card_value(single_card)
                        prev_flip = last_flip_result
                        if (
                            prev_flip is not None
                            and prev_flip.status == 'confirmed'
                            and prev_flip.value != current_card_val
                        ):
                            print(
                                f"[翻牌读值] 正式明牌 ({single_card.rank}) 与先前翻牌读值 ({prev_flip.rank}) 不一致，以正式明牌为准。"
                            )
                        best_choice, rate = counter.get_best_choice_and_rate(current_card_val)

                        print(f"\n明牌: {single_card.rank}, 选: {best_choice.upper()} (胜率: {rate:.2%})")

                        if best_choice == "high":
                            guessed = find_and_click_icon(img, TPL_HIGH, win_left, win_top)
                        else:
                            guessed = find_and_click_icon(img, TPL_LOW, win_left, win_top)
                        if not guessed:
                            time.sleep(.6)
                            continue
                        counter.remove_cards([current_card_val])
                        guess_index += 1
                        round_guessed = True
                        debug_logger.log_guess_click(
                            hand_id=hand_id,
                            guess_index=guess_index,
                            shown_rank=str(single_card.rank),
                            shown_value=current_card_val,
                            choice=best_choice,
                            shown_win_rate=rate,
                            prev_flip=prev_flip,
                            deck=counter.deck,
                        )
                        last_flip_result = None
                        upcoming_card_val = None

                        if phased is not None:
                            phased.guess_clicked()
                            _wait_high_low_transition(current_rect)
                            if bot_running:
                                time.sleep(0.6)
                        else:
                            print("[翻牌读值] 启动多帧对比追踪...")
                            last_flip_result, crops = _track_flipped_card(
                                current_rect,
                                card_rec,
                                debug_logger,
                                hand_id,
                                guess_index,
                            )
                            upcoming_card_val = (
                                last_flip_result.value if last_flip_result.status == 'confirmed' else None
                            )
                            if last_flip_result.status == 'confirmed':
                                print(
                                    f"[翻牌读值] 已确认新牌: {last_flip_result.rank} "
                                    f"(连续 {last_flip_result.confirmed_frames} 帧, 耗时 {last_flip_result.elapsed_ms:.0f} ms)"
                                )
                            else:
                                print(
                                    f"[翻牌读值] 未能确认新牌 "
                                    f"(原因: {last_flip_result.reason}, 有效帧: {last_flip_result.confirmed_frames}, 耗时 {last_flip_result.elapsed_ms:.0f} ms)"
                                )
                            debug_logger.log_flip_result(
                                hand_id=hand_id,
                                guess_index=guess_index,
                                result=last_flip_result,
                                crops=crops,
                            )
                            if bot_running:
                                time.sleep(0.6)
                else:
                    print("\n[警告] 画面中未识别到任何白色卡牌，请确认画面处于 HIGH_LOW 状态且搜索区正常。")
            except Exception as e:
                print(f"\n[异常] 猜高低逻辑崩溃: {e}")

        elif current_state == "FAIL":
            if not has_recorded_fail:
                refresh_record_day()
                daily_fails += 1
                net_profit = calculate_net_profit(daily_coins, daily_fails, daily_wins, wins_complete, profit_baseline)
                save_daily_data(daily_coins, daily_fails, None, daily_wins, wins_complete, day=session_day)
                emit_stats()
                emit('failed')
                print(
                    f"\n💔 对局失败！累计失败: {daily_fails} 次 (门票损失: {daily_fails * 50}) | 今日净利润: {net_profit}")
                has_recorded_fail = True

            time.sleep(0.8)
            find_and_click_icon(img, TPL_CHECK, win_left, win_top, threshold=0.55)
            time.sleep(1)

        elif current_state == "RESULT":
            if not has_tallied:
                if settlement_reader.started is None:
                    print("\n[状态] 结算界面，等待金额稳定后核对账目...")
                if phased is not None:
                    phased.begin_settlement(expected_cashout is not None)
                    if phased.expected_cash is None:
                        raise RuntimeError('缺少本局翻倍记录，无法核对入账。请手动核对后开始新一局。')
                    expected_cashout = phased.expected_cash
                amount = read_result_number(img, RESULT_REWARD_ZONE)
                earned = settlement_reader.observe(amount, time.monotonic(), expected_cashout)
                if earned is None:
                    time.sleep(.2)
                    continue
                refresh_record_day()
                daily_coins += earned
                daily_wins += 1
                net_profit = calculate_net_profit(daily_coins, daily_fails, daily_wins, wins_complete, profit_baseline)
                print(
                    f"💰 成功入账: {earned} ! 当前总金币: {daily_coins} | 累计失败: {daily_fails} 次 | 今日净利润: {net_profit}")

                if phased is not None:
                    next_stage = phased.stage_after_credit(earned, coins=daily_coins)
                    save_daily_data(daily_coins, daily_fails, next_stage, daily_wins, wins_complete, day=session_day)
                    phased.stage = next_stage
                else:
                    save_daily_data(daily_coins, daily_fails, None, daily_wins, wins_complete, day=session_day)
                has_tallied = True
                emit_stats()
                emit('credit', amount=earned)

            time.sleep(0.8)
            find_and_click_icon(img, TPL_CHECK, win_left, win_top, threshold=0.55)
            time.sleep(1)
            if phased is not None and phased.complete:
                print('[三阶段] 三个目标均已成功入账，停止挂机。')
                break


if __name__ == "__main__":
    prepare_user_data(APP_DIR)
    auto_play_loop()
