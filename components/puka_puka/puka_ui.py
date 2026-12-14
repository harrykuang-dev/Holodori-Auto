from contextlib import closing
import ctypes
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import sys
from threading import Event, Lock, Thread
import time
import tkinter as tk
from tkinter import ttk
import webbrowser

from holodori.diagnostic_io import diagnostics_dir
from holodori.global_hotkey import GlobalHotkey
from holodori.modules import BY_ID
from holodori.physical_keys import canonical_hotkey, parse_stop_hotkey, shortcut_pressed
from holodori.settings import localize_capture_error, log_language
from holodori.tk_theme import BG, CARD_GAP, CARD_PADDING, FluentTheme, PAGE_MARGIN, SURFACE, build_developer_help_dialog
from holodori.windows import default_window_geometry


ACCENT = BY_ID['puka_puka'].accent
STATUS_COLOR = BY_ID['puka_puka'].status_color
ERROR_COLOR = '#B42318'
PROJECT_URL = 'https://github.com/harrykuang-dev/Holodori-Auto'
_KEY_STATE = None

COPY = {
    '繁體中文': (
        '局數上限', '已完成：{done} / {target} 局', '開始', '停止', '等待開始', '正在切換到遊戲…',
        '遊玩中', '正在停止', '已停止', '已達局數上限', '請輸入 1 至 9999 局。',
        '等待單人入口或關卡選單…', '等待棋盤…', '等待結算與領獎…',
        '落子 {moves}（{plies} 手）', '關閉',
        '自動補充能量', '正在補充能量…', '無法註冊開始快捷鍵 {key}，請改用其他按鍵或點擊「開始」。',
        '估算走法 {moves}', '已確認對手落子',
        '開發者模式', '試算當前局面',
        '正在擷取遊戲畫面並試算當前局面…', '診斷包已儲存：{path}',
        '開發者模式說明',
        '對局期間會儲存棋盤辨識結果、標註每格機率的疊圖、近期畫面與耗時摘要，用於定位與排查異常；點擊「試算當前局面」時亦會將截圖與標註疊圖寫入磁碟。未開啟時不會寫入任何檔案，資料不會自動上傳。',
        '診斷資料位於：',
        '每次對局會建立單一以日期時間命名的診斷 ZIP（上限 25 MB）。如遇異常，可透過下方項目地址提交 GitHub issue，附上問題描述與診斷包。開啟開發者模式會增加效能負擔。',
        '項目地址：', '發生錯誤'),
    'English': (
        'Match limit', 'Completed: {done} / {target} rounds', 'Start', 'Stop', 'Ready', 'Switching to the game…',
        'Playing', 'Stopping', 'Stopped', 'Match limit reached', 'Enter 1 to 9999 matches.',
        'Waiting for the solo lobby or stage menu…', 'Waiting for the board…', 'Waiting for results and rewards…',
        'Move {moves} ({plies} plies)', 'Close',
        'Automatically refill energy', 'Refilling energy…', 'Cannot register start shortcut {key}; choose another key or click Start.',
        'Estimated best move {moves}', 'Confirmed the opponent’s move',
        'Developer mode', 'Analyze Board',
        'Capturing one live frame to analyze the board…', 'Diagnostic ZIP saved: {path}',
        'Developer mode information',
        'Saves board recognition results, annotated confidence overlays, recent frames, and timing summaries during matches for troubleshooting. Clicking “Analyze Board” also saves screenshots and overlays to disk when enabled; when disabled, no files are written. Data is never uploaded automatically.',
        'Diagnostic files:',
        'Each match creates a single dated ZIP (up to 25 MB). If a problem occurs, attach it to a GitHub issue via the project link below with a description. Developer mode adds processing overhead.',
        'Project:', 'Error'),
    '日本語': (
        '対局数の上限', '完了：{done} / {target} 回', '開始', '停止', '待機中', 'ゲームに切り替え中…',
        '対局中', '停止中', '停止しました', '設定した対局数に到達', '1〜9999の対局数を入力してください。',
        'ソロ画面またはステージ選択を待機中…', '盤面を待機中…', '結果と報酬を待機中…',
        '着手 {moves}（{plies}手）', '閉じる',
        'エネルギーを自動回復', 'エネルギーを回復中…', '{key} を登録できません。別のキーか開始ボタンを使ってください。',
        '探索で選んだ手 {moves}', '相手の着手を確認しました',
        '開発者モード', '現局面を解析',
        'ゲーム画面を1枚取得して現局面を解析中…', '診断データを保存：{path}',
        '開発者モードの説明',
        '対局中の盤面認識結果、各マスの確信度オーバーレイ、直近フレーム、処理時間の概要を保存します。有効時は「現局面を解析」でも画像とオーバーレイを保存します（無効時はファイルを一切保存しません）。自動アップロードは行いません。',
        '診断データの保存先：',
        '実行ごとに日時付きの単一 ZIP（上限 25 MB）を作成します。問題が発生した場合は、下記のプロジェクトから GitHub issue に状況と診断パックを添付してください。有効にすると処理負荷が増えます。',
        'プロジェクト：', 'エラー'),
    '한국어': (
        '대국 수 제한', '완료: {done} / {target} 라운드', '시작', '중지', '준비', '게임으로 전환 중…',
        '진행 중', '중지 중', '중지됨', '대국 수 제한에 도달', '1~9999 사이의 대국 수를 입력하세요.',
        '솔로 화면 또는 스테이지 선택 대기 중…', '게임판 대기 중…', '결과 및 보상 대기 중…',
        '착수 {moves} ({plies}수)', '닫기',
        '에너지 자동 충전', '에너지 충전 중…', '{key} 등록 실패. 다른 단축키나 시작 버튼을 사용하세요.',
        '탐색으로 고른 수 {moves}', '상대의 착수를 확인했습니다',
        '개발자 모드', '현재 국면 분석',
        '게임 화면을 1장 캡처해 현재 국면을 분석하는 중…', '진단 파일 저장됨: {path}',
        '개발자 모드 안내',
        '대국 중 판면 인식 결과, 칸별 신뢰도 오버레이, 최근 프레임 및 처리 시간 요약을 저장합니다. 활성화 시 ‘현재 국면 분석’에서도 스크린샷과 오버레이를 저장하며, 비활성화 시 파일을 전혀 저장하지 않습니다. 자료는 자동으로 업로드되지 않습니다.',
        '진단 자료 위치:',
        '실행마다 날짜와 시간이 포함된 단일 ZIP(최대 25 MB)을 생성합니다. 문제가 생기면 아래 프로젝트 링크의 GitHub issue에 설명과 진단 파일을 첨부하세요. 활성화하면 처리 부하가 늘어납니다.',
        '프로젝트:', '오류'),
    'Indonesian': (
        'Batas pertandingan', 'Selesai: {done} / {target} ronde', 'Mulai', 'Berhenti', 'Siap', 'Beralih ke game…',
        'Sedang bermain', 'Menghentikan', 'Berhenti', 'Batas pertandingan tercapai', 'Masukkan 1 hingga 9999 pertandingan.',
        'Menunggu lobi solo atau menu level…', 'Menunggu papan…', 'Menunggu hasil dan hadiah…',
        'Langkah {moves} ({plies} giliran)', 'Tutup',
        'Isi ulang energi otomatis', 'Mengisi ulang energi…', 'Tidak dapat mendaftarkan {key}. Gunakan pintasan lain atau klik Mulai.',
        'Perkiraan langkah terbaik {moves}', 'Langkah lawan terkonfirmasi',
        'Mode pengembang', 'Analisis Papan',
        'Mengambil satu frame untuk menganalisis papan…', 'Diagnostik tersimpan: {path}',
        'Penjelasan mode pengembang',
        'Menyimpan hasil pengenalan papan, overlay keyakinan beranotasi, frame terbaru, dan ringkasan waktu selama pertandingan untuk diagnosis masalah. Saat aktif, “Analisis Papan” juga menyimpan tangkapan layar dan overlay; saat nonaktif, tidak ada file yang disimpan. Data tidak diunggah otomatis.',
        'Lokasi data diagnostik:',
        'Setiap sesi membuat satu file ZIP bertanggal (maks. 25 MB). Jika terjadi masalah, lampirkan pada issue GitHub melalui tautan proyek di bawah beserta penjelasannya. Mode pengembang menambah beban pemrosesan.',
        'Proyek:', 'Kesalahan'),
    '简体中文': (
        '局数上限', '已完成：{done} / {target} 局', '开始', '停止', '等待开始', '正在切换到游戏…',
        '游玩中', '正在停止', '已停止', '已达局数上限', '请输入 1 至 9999 局。',
        '等待单人入口或关卡菜单…', '等待棋盘…', '等待结算和领奖…',
        '落子 {moves}（{plies} 手）', '关闭',
        '自动补充能量', '正在补充能量…', '无法注册开始快捷键 {key}，请改用其他按键或点击「开始」。',
        '估算走法 {moves}', '已确认对手落子',
        '开发者模式', '试算当前局面',
        '正在抓取游戏画面并试算当前局面…', '诊断包已保存：{path}',
        '开发者模式说明',
        '对局期间会保存棋盘识别结果、标注每格概率的叠图、近期画面与耗时摘要，用于定位与排查异常；点击「试算当前局面」时也会将截图与标注叠图写入磁盘。未开启时不会写入任何文件，资料不会自动上传。',
        '诊断资料位于：',
        '每次对局会建立单一以日期时间命名的诊断 ZIP（上限 25 MB）。如遇异常，可通过下方项目地址提交 GitHub issue，附上问题描述与诊断包。开启开发者模式会增加性能负担。',
        '项目地址：', '发生错误'),
}
TEXT_FIELDS = (
    'limit', 'progress', 'start', 'stop', 'ready', 'starting',
    'playing', 'stopping', 'stopped', 'finished', 'invalid',
    'waiting_entry', 'waiting_board', 'waiting_result', 'move', 'close',
    'auto_refill', 'refilling', 'shortcut_unavailable', 'estimated_move', 'reply',
    'diagnostics', 'inspect_board', 'inspecting', 'diagnostics_saved',
    'developer_help_title', 'diagnostic_body', 'diagnostic_folder', 'diagnostic_detail', 'project', 'error',
)


_PUKA_SIMPLIFIED_TO_TW = (
    ('队长', '隊長'), ('鲸鱼', '鯨魚'), ('绿龟', '綠龜'), ('金龟', '金龜'),
    ('游戏窗口隐藏或已最小化', '遊戲視窗已隱藏或最小化'),
    ('无法读取游戏客户区', '無法讀取遊戲客戶區'),
    ('游戏客户区为 ', '遊戲客戶區為 '),
    ('游戏客户区不在显示器内', '遊戲客戶區不在顯示器內'),
    ('游戏客户区部分在显示器外或跨越了显示器', '遊戲客戶區部分在顯示器外或跨越了顯示器'),
    ('游戏窗口', '遊戲視窗'), ('游戏客户区', '遊戲客戶區'), ('实际为', '實際為'),
    ('无法确认部署用的候补图标', '無法確認部署用的候補圖示'),
    ('选中标记和合法落点', '選中標記和合法落點'),
    ('无法确认', '無法確認'), ('无法读取前台窗口进程', '無法讀取前景視窗行程'),
    ('无法验证前台窗口程序名', '無法驗證前景視窗程式名'),
    ('无法验证前台窗口', '無法驗證前景視窗'),
    ('位置或大小已变化', '位置或大小已變化'), ('已失去焦点', '已失去焦點'),
    ('检测到鼠标按键已按下', '偵測到滑鼠按鍵已按下'),
    ('落点被其他窗口挡住', '落點被其他視窗擋住'),
    ('无法移动鼠标到落点', '無法移動滑鼠到落點'),
    ('鼠标位置已变化', '滑鼠位置已變化'),
    ('求解期间棋盘已变化', '求解期間棋盤已變化'),
    ('画面尚未就绪', '畫面尚未就緒'),
    ('部分在显示器外或跨越了显示器', '部分在顯示器外或跨越了顯示器'),
    ('动物将棋棋谱库只支持三行四列棋盘', '棋譜庫僅支援 3×4 棋盤'),
    ('无效盘面 ', '無效盤面 '),
    ('完整开局棋谱库需要双方合计八枚棋子', '完整開局庫需要雙方合計 8 枚棋子'),
    ('棋谱库未返回请求的局面', '棋譜庫未回傳請求的局面'),
    ('棋谱库和本地规则给出的后继局面不一致', '棋譜庫與本地規則的後繼局面不一致'),
)
_PUKA_MOVE_EN = (
    ('部署隊長', 'Drop King'), ('部署队长', 'Drop King'),
    ('部署鯨魚', 'Drop Whale'), ('部署鲸鱼', 'Drop Whale'),
    ('部署海豚', 'Drop Dolphin'),
    ('部署綠龜', 'Drop Turtle'), ('部署绿龟', 'Drop Turtle'),
    ('部署金龜', 'Drop Gold'), ('部署金龟', 'Drop Gold'),
    ('→', ' -> '), ('×', ' x '),
)
_PUKA_CHANGE_EN = (
    ('隊長', 'King'), ('队长', 'King'),
    ('鯨魚', 'Whale'), ('鲸鱼', 'Whale'),
    ('海豚', 'Dolphin'),
    ('綠龜', 'Turtle'), ('绿龟', 'Turtle'),
    ('金龜', 'Gold'), ('金龟', 'Gold'),
    ('空', 'Empty'), ('，', ', '),
)
_PUKA_SOURCE_EN = {
    '離線必勝庫': 'offline winning book',
    '离线必胜库': 'offline winning book',
    '離線開局庫': 'offline book',
    '离线开局库': 'offline book',
    '原生搜尋': 'native search',
    '原生搜索': 'native search',
    '終局庫': 'tablebase',
    '终局库': 'tablebase',
}
_PUKA_HAT_RE = re.compile(r'尚未確認 ([A-D][1-4]) 的棋帽')
_PUKA_MIN_SIZE_RE = re.compile(r'遊戲客戶區為 (\d+)[×x](\d+)，至少需要 1152[×x]648')
_PUKA_ERROR_EN = (
    ('找到多個遊戲視窗，請先切到要使用的視窗，再按開始快捷鍵。', 'Multiple game windows found. Focus the target window and press the start shortcut.'),
    ('找到多個遊戲視窗，請先開啟要使用的視窗。', 'Multiple game windows found. Activate the target window first.'),
    ('找不到 hololive Dreams 遊戲視窗。', 'hololive Dreams game window not found.'),
    ('無法恢復最小化的遊戲視窗。', 'Cannot restore the minimized game window.'),
    ('Windows 未切換到遊戲，請手動切回後按開始快捷鍵。', 'Windows did not switch to the game. Focus it manually and press the start shortcut.'),
    ('能量不足。可手動補充，或開啟「自動補充能量」後再開始。', 'Not enough energy. Refill manually or enable automatic energy refill.'),
    ('補充後仍然需要能量，已停止本次入場。', 'Energy is still insufficient after refilling; stopped.'),
    ('無法確認一瓶道具的補充選項。', 'Cannot confirm the single-item refill option.'),
    ('遊戲視窗已隱藏或最小化', 'Game window is hidden or minimized'),
    ('無法讀取遊戲客戶區', 'Cannot read game client area'),
    ('遊戲客戶區不在顯示器內', 'Game client area is outside any display'),
    ('遊戲客戶區部分在顯示器外或跨越了顯示器', 'Game client area is partially off-screen or spans displays'),
    ('遊戲視窗位置或大小已變化', 'Game window moved or resized'),
    ('遊戲視窗已失去焦點', 'Game window lost focus'),
    ('偵測到滑鼠按鍵已按下', 'Mouse button is already pressed'),
    ('落點被其他視窗擋住', 'Click target is covered by another window'),
    ('無法移動滑鼠到落點', 'Cannot move cursor to target'),
    ('滑鼠位置已變化', 'Cursor moved unexpectedly'),
    ('無法讀取前景視窗行程', 'Cannot read foreground window process'),
    ('無法驗證前景視窗程式名', 'Cannot verify foreground window executable'),
    ('無法驗證前景視窗', 'Cannot verify foreground window'),
    ('無法確認部署用的候補圖示', 'Cannot confirm reserve icon for drop'),
    ('已成功落子', 'move submitted'),
    ('無法確認 ', 'Cannot confirm '),
    (' 的選中標記和合法落點', ' selection highlight and legal target'),
    ('等待新的遊戲畫面', 'Waiting for a fresh game frame'),
    ('等待新的棋盤畫面', 'Waiting for a fresh board frame'),
    ('等待對方完成落子', 'Waiting for opponent move'),
    ('等待我方回合', 'Waiting for blue turn'),
    ('等待提示移開後排棋帽', 'Waiting for banner to clear back row'),
    ('尚未確認藍方回合與單人棋盤。', 'Solo board and blue turn not confirmed.'),
    ('棋盤上應有雙方各一枚隊長', 'Expected one king for each side on board'),
    ('尚未確認棋盤的浮台排數', 'Board row count not confirmed'),
    ('尚未確認這個棋盤的浮台位置', 'Board tile layout not confirmed'),
    ('棋盤排數已變化', 'Board row count changed'),
    ('無法使用棋盤辨識模型', 'Board recognition model unavailable'),
    ('未收到有效的棋盤畫面', 'Invalid board frame received'),
    ('暫時無法從棋帽確認唯一的合法局面', 'Ambiguous legal reply from board hats'),
    ('預期狀態為空', 'Reserve mismatch'),
    ('求解期間棋盤已變化', 'Board changed during search'),
    ('正在重新讀取棋盤', 'Re-reading board'),
    ('尚未確認重新讀取的棋盤', 'Re-read board not confirmed'),
    ('尚未確認候補棋子', 'Reserve pieces not confirmed'),
    ('未能確認下一個遊戲畫面。', 'Next game screen not confirmed.'),
    ('等待確認是否重玩已通關關卡。', 'Waiting to confirm stage replay.'),
    ('等待目標點擊生效', 'Waiting for target click to take effect'),
    ('畫面尚未就緒', 'Screen not ready'),
    ('目前需要 16:9 遊戲客戶區，實際為 ', 'Requires a 16:9 game client area, got '),
    ('遊戲視窗部分在顯示器外或跨越了顯示器', 'Game window is partially off-screen or spans displays'),
    ('棋譜庫僅支援 3×4 棋盤', 'Opening book only supports 3x4 boards'),
    ('無效盤面 ', 'Invalid position '),
    ('完整開局庫需要雙方合計 8 枚棋子', 'Opening book requires 8 pieces on the board'),
    ('棋譜庫未回傳請求的局面', 'Opening book did not return the requested position'),
    ('棋譜庫與本地規則的後繼局面不一致', 'Opening book successor mismatches local rules'),
)
_PUKA_ERROR_TW = (
    ('Corrupt Raft opening book header', '浮台棋開局庫檔頭損毀'),
    ('Expected a 3x4 or 4x4 Raft position with a valid turn', '浮台棋盤面尺寸或回合資料無效'),
    ('Invalid Raft piece', '浮台棋棋子資料無效'),
    ('Duplicate Raft king', '浮台棋盤面出現重複隊長'),
    ('Expected a sorted Raft hand', '浮台棋候補棋子資料順序無效'),
    ('Invalid Raft hand', '浮台棋候補棋子資料無效'),
)


def _to_traditional(text):
    out = str(text)
    for src, dst in _PUKA_SIMPLIFIED_TO_TW:
        if src in out:
            out = out.replace(src, dst)
    return out


def _format_move_label(label, lang):
    text = _to_traditional(label)
    if lang == 'zh-TW':
        return text
    for src, dst in _PUKA_MOVE_EN:
        if src in text:
            text = text.replace(src, dst)
    return text


def _format_reply_changes(changes, lang):
    text = _to_traditional(changes)
    if lang == 'zh-TW':
        return text
    for src, dst in _PUKA_CHANGE_EN:
        if src in text:
            text = text.replace(src, dst)
    return text


def _format_puka_text(message, lang):
    text = _to_traditional(message)
    if lang == 'zh-TW':
        text = localize_capture_error(text, 'zh-TW')
        for src, dst in _PUKA_ERROR_TW:
            if src in text:
                text = text.replace(src, dst)
        return text
    text = localize_capture_error(text, 'en')
    text = _PUKA_HAT_RE.sub(r'Hat not confirmed on \1', text)
    text = _PUKA_MIN_SIZE_RE.sub(r'Game client area is \1x\2; at least 1152x648 required', text)
    for src, dst in _PUKA_ERROR_EN:
        if src in text:
            text = text.replace(src, dst)
    for src, dst in _PUKA_MOVE_EN:
        if src in text:
            text = text.replace(src, dst)
    return text


def _format_source(source, lang):
    text = _to_traditional(source)
    if lang == 'zh-TW':
        return text
    return _PUKA_SOURCE_EN.get(text, text)


def _diagnostics_root() -> Path:
    return diagnostics_dir('puka_puka')


def warmup_board_model():
    from board_model import warmup_board_model as _warmup
    return _warmup()


def warmup_native_search():
    from solver import warmup_native_search as _warmup
    return _warmup()


def warmup_opening_book():
    from opening_book import get_book
    return get_book()


def GameWindow(*args, **kwargs):
    from win_window import GameWindow as _GameWindow
    return _GameWindow(*args, **kwargs)


def run(*args, **kwargs):
    from pilot import run as _run
    return _run(*args, **kwargs)


def _key_state(vk):
    global _KEY_STATE
    if _KEY_STATE is None:
        fn = ctypes.WinDLL('user32', use_last_error=True).GetAsyncKeyState
        fn.argtypes = (ctypes.c_int,)
        fn.restype = ctypes.c_short
        _KEY_STATE = fn
    return _KEY_STATE(vk)


def match_limit(value):
    if not value.isascii() or not value.isdecimal() or len(value) > 4 or not 1 <= int(value) <= 9999:
        raise ValueError('Expected a match limit from 1 to 9999')
    return int(value)


def shortcut_down(shortcut):
    return shortcut_pressed(shortcut, _key_state)


class PukaPukaApp:
    def __init__(self, root, *, smoke=False):
        self.root = root
        self.smoke = smoke
        self.worker = None
        self.inspect_worker = None
        self.closing = False
        self.capturing = False
        self.help_dialog = None
        self.stop_event = Event()
        self.messages = SimpleQueue()
        self.completed = 0
        self.target = None
        self.state = 'ready'
        self.stop_shortcut = None
        self.stop_held = False
        self.start_generation = 0
        self.start_listener = None
        self._warmup_lock = Lock()
        self._warmup_done = Event()
        self._warmup_started = False
        self._warmup_thread = None
        self._prewarm_job = None
        self.language = tk.StringVar(root, '繁體中文')
        self.start_key = tk.StringVar(root, 'F8')
        self.stop_key = tk.StringVar(root, 'Insert')
        self.rounds = tk.StringVar(root, '1')
        self.auto_refill = tk.BooleanVar(root, False)
        self.diagnostics = tk.BooleanVar(root, False)
        scale = root.winfo_fpixels('1i') / 96
        self.scale = scale
        self.px = lambda value: round(value * scale)
        (width, height), (min_w, min_h), _ = default_window_geometry(root)
        root.geometry(f'{width}x{height}')
        root.minsize(min_w, min_h)
        root.configure(bg=BG)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        self.theme = FluentTheme(
            root, self.px,
            accent=ACCENT, hover='#0E7077', pressed='#0C6168',
            action_text='#FFFFFF', focus_border=ACCENT, primary_focus='#084A50',
            prefix='Puka',
            stop_icon_color='#242424',
            info_name='PageInfo', info_backdrop=BG,
            info_hover='#DDF1F1', info_pressed='#CBE6E6', info_padding=0,
            has_subtle=False, has_checkbox=True,
        )
        style = self.theme.style
        style.configure('Page.TCheckbutton', background=BG)
        style.map('Page.TCheckbutton', background=[('disabled', BG), ('active', BG)],
                  foreground=[('disabled', '#A0A0A0')])
        style.configure('Card.TCheckbutton', background=SURFACE)
        style.map('Card.TCheckbutton', background=[('disabled', SURFACE), ('active', SURFACE)],
                  foreground=[('disabled', '#A0A0A0')])
        self.theme.button('CardAction', SURFACE, '#F5F5F5', '#EBEBEB', '#242424', '#D1D1D1', backdrop=SURFACE)

        self.main = ttk.Frame(root, padding=(self.px(PAGE_MARGIN), 0))
        self.main.grid(sticky='nsew')
        self.main.columnconfigure(0, weight=1)
        self.main.rowconfigure(4, weight=1)

        card_pad = (self.px(CARD_PADDING[0]), self.px(CARD_PADDING[1]))
        progress = ttk.Frame(self.main, style='Card.TFrame', padding=card_pad)
        progress.grid(row=0, column=0, sticky='ew', pady=(0, self.px(CARD_GAP)))
        progress.columnconfigure(0, weight=1)
        self.status = ttk.Label(progress, style='CardStatus.TLabel', foreground=STATUS_COLOR, justify='left')
        self.status.grid(row=0, column=0, sticky='ew', pady=(0, self.px(4)))
        self.count_label = ttk.Label(progress, style='Count.TLabel', justify='left')
        self.count_label.grid(row=1, column=0, sticky='ew')
        def _wrap_progress(event):
            wrap = max(1, event.width - self.px(32))
            self.status.configure(wraplength=wrap)
            self.count_label.configure(wraplength=wrap)
        progress.bind('<Configure>', _wrap_progress)

        settings = ttk.Frame(self.main, style='Card.TFrame', padding=card_pad)
        settings.grid(row=1, column=0, sticky='ew', pady=(0, self.px(CARD_GAP)))
        settings.columnconfigure(1, weight=1)
        self.limit_label = ttk.Label(settings, style='Card.TLabel')
        self.limit_label.grid(row=0, column=0, padx=(0, self.px(16)), sticky='w')
        round_field = self.theme.rounded
        inset = self.px(5) + 1
        style.element_create('MatchLimit.field', 'image', round_field(SURFACE, '#D1D1D1', 4, SURFACE),
                             ('disabled', round_field('#F0F0F0', '#E5E5E5', 4, SURFACE)),
                             ('focus', round_field(SURFACE, ACCENT, 4, SURFACE)),
                             border=(self.px(6), inset, self.px(6), inset),
                             width=self.px(13), height=2 * inset + 1, sticky='nswe')
        style.layout('MatchLimit.TEntry', [('MatchLimit.field', {'sticky': 'nswe', 'children': [
            ('Entry.padding', {'sticky': 'nswe', 'children': [('Entry.textarea', {'sticky': 'nswe'})]})]})])
        style.configure('MatchLimit.TEntry', padding=(self.px(8), 0), borderwidth=0)
        self.entry = ttk.Entry(settings, style='MatchLimit.TEntry', textvariable=self.rounds,
                               width=12)
        self.entry.grid(row=0, column=1, sticky='ew', pady=self.px(6))

        self.refill_checkbox = ttk.Checkbutton(settings, style='Card.TCheckbutton', variable=self.auto_refill)
        self.refill_checkbox.grid(row=1, column=0, columnspan=2, sticky='w', pady=(self.px(8), 0))

        self.inspect_button = ttk.Button(settings, style='CardAction.TButton', command=self.inspect_board)
        self.inspect_button.grid(row=2, column=0, columnspan=2, sticky='ew', pady=(self.px(10), 0))

        controls = ttk.Frame(self.main)
        controls.grid(row=2, column=0, sticky='ew', pady=(0, self.px(CARD_GAP)))
        controls.columnconfigure((0, 1), weight=1, uniform='puka')
        self.start_button = ttk.Button(controls, style='Primary.TButton', command=self.start,
                                       image=(self.theme.play_icons['normal'], 'disabled', self.theme.play_icons['disabled']),
                                       compound='left')
        self.start_button.grid(row=0, column=0, sticky='nsew', padx=(0, self.px(6)))
        self.stop_button = ttk.Button(controls, style='Secondary.TButton', command=self.stop,
                                      image=(self.theme.stop_icons['normal'], 'disabled', self.theme.stop_icons['disabled']),
                                      compound='left')
        self.stop_button.grid(row=0, column=1, sticky='nsew', padx=(self.px(6), 0))

        developer_row = ttk.Frame(self.main)
        developer_row.grid(row=3, column=0, sticky='ew', pady=(0, self.px(CARD_GAP)))
        self.diagnostics_checkbox = ttk.Checkbutton(developer_row, style='Page.TCheckbutton', variable=self.diagnostics)
        self.diagnostics_checkbox.pack(side='left')
        self.developer_help = ttk.Button(
            developer_row, image=self.theme.help_icon, style='PageInfo.TButton',
            command=self.show_developer_help, takefocus=True,
        )
        self.developer_help.pack(side='left', padx=(self.px(1), 0))

        log_card = ttk.Frame(self.main, style='Card.TFrame', padding=self.px(12))
        log_card.grid(row=4, column=0, sticky='nsew')
        self.log = tk.Text(log_card, height=1, width=1, wrap='word', state='disabled',
                           bg=SURFACE, fg='#242424', relief='flat',
                           borderwidth=0, highlightthickness=0, **self.theme.log_options())
        scroll = ttk.Scrollbar(log_card, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y', padx=(self.px(8), 0))
        self.log.pack(fill='both', expand=True)

        self.rounds.trace_add('write', lambda *_: self.refresh())
        self.translate()
        root.protocol('WM_DELETE_WINDOW', self.close)
        if not self.smoke:
            self.start_listener = GlobalHotkey(
                lambda: self.messages.put(('start_shortcut', self.start_generation)),
                lambda value, ok, _error: self.messages.put(
                    ('shortcut_status', self.start_generation, value, ok)),
            )
            self.start_listener.configure(enabled=False)
            self.start_listener.start()
            root.after_idle(self._schedule_prewarm)
        root.after(50, self.poll)

    def _schedule_prewarm(self):
        if self.closing or self.smoke:
            return
        self._prewarm_job = self.root.after(40, self.start_prewarm)

    def start_prewarm(self):
        self._prewarm_job = None
        if self.closing or self.smoke:
            return
        with self._warmup_lock:
            if self._warmup_started:
                return
            self._warmup_started = True
            self._warmup_thread = Thread(target=self._run_prewarm, name='puka-puka-prewarm', daemon=True)
            self._warmup_thread.start()

    def _run_prewarm(self):
        prev_interval = sys.getswitchinterval()
        try:
            sys.setswitchinterval(0.002)
            for stage in (warmup_opening_book, warmup_board_model, warmup_native_search):
                if self.closing:
                    return
                try:
                    stage()
                except Exception:
                    pass
                if self.closing:
                    return
                time.sleep(0.01)
        finally:
            try:
                sys.setswitchinterval(prev_interval)
            except Exception:
                pass
            self._warmup_done.set()

    def _await_warmup(self, stop_check=None):
        done = getattr(self, '_warmup_done', None)
        if done is not None and getattr(self, '_warmup_started', False):
            while not done.wait(0.05):
                if stop_check is not None and stop_check():
                    raise InterruptedError('已停止')
            if not getattr(self, 'closing', False):
                return
        warmup_native_search()
        warmup_board_model()

    def translate(self):
        language = self.language.get()
        self.text = dict(zip(TEXT_FIELDS, COPY[language]))
        log_key = '繁體中文' if log_language(language) == 'zh-TW' else 'English'
        self.log_text = dict(zip(TEXT_FIELDS, COPY[log_key]))
        self.limit_label.configure(text=self.text['limit'])
        self.refill_checkbox.configure(text=self.text['auto_refill'])
        self.diagnostics_checkbox.configure(text=self.text['diagnostics'])
        self.inspect_button.configure(text=self.text['inspect_board'])
        self.start_button.configure(text=self.text['start'])
        self.stop_button.configure(text=self.text['stop'])
        self.close_help()
        self.refresh()

    def refresh(self):
        self.status.configure(text=self.text[self.state], foreground=ERROR_COLOR if self.state == 'error' else STATUS_COLOR)
        goal = self.target if self.target is not None else self.rounds.get() or '–'
        self.count_label.configure(text=self.text['progress'].format(done=self.completed, target=goal))
        active = self.worker is not None
        inspecting = self.inspect_worker is not None
        busy = active or inspecting
        dialog_open = self.help_dialog is not None
        self.entry.configure(state='disabled' if busy else 'normal')
        self.refill_checkbox.configure(state='disabled' if busy else 'normal')
        self.diagnostics_checkbox.configure(state='disabled' if busy else 'normal')
        self.developer_help.configure(state='disabled' if self.closing else 'normal')
        self.inspect_button.configure(state='disabled' if busy or dialog_open or self.smoke else 'normal')
        self.start_button.configure(state='disabled' if busy or dialog_open or self.smoke else 'normal')
        self.stop_button.configure(state='normal' if active and not self.stop_event.is_set() else 'disabled')

    def log_event(self, event, *args):
        lang = log_language(self.language.get())
        copy = getattr(self, 'log_text', self.text)
        if event == 'info':
            message = args[0]
        elif event == 'error':
            message = _format_puka_text(args[0], lang)
        elif event == 'move':
            template = 'estimated_move' if args[1] is None else 'move'
            message = copy[template].format(moves=_format_move_label(args[0], lang), plies=args[2])
        elif event == 'shortcut_status':
            message = copy['shortcut_unavailable'].format(key=args[0])
        elif event == 'completed':
            message = copy['progress'].format(done=args[0], target=args[1])
        elif event == 'reply':
            changes = _format_reply_changes(args[1], lang)
            message = f"{copy['reply']}  {changes}".rstrip()
        elif event == 'diagnostics_saved':
            message = copy['diagnostics_saved'].format(path=args[0])
        else:
            message = copy[event]

        self.log.configure(state='normal')
        self.log.insert('end', message + '\n')
        if int(self.log.index('end-1c').split('.')[0]) > 500:
            self.log.delete('1.0', '101.0')
        self.log.see('end')
        self.log.configure(state='disabled')

    def configure_start_shortcut(self):
        if self.start_listener is not None:
            enabled = not (self.closing or self.capturing or self.help_dialog or self.worker or self.inspect_worker)
            self.start_listener.configure(value=self.start_key.get(), enabled=enabled)

    def begin_capture(self):
        self.capturing = True
        self.start_generation += 1
        self.configure_start_shortcut()

    def end_capture(self):
        self.stop_shortcut = parse_stop_hotkey(self.stop_key.get())
        if not self.smoke:
            self.stop_held = shortcut_down(self.stop_shortcut)
        self.capturing = False
        self.configure_start_shortcut()

    def open_diagnostics(self, _event=None):
        if self.smoke:
            return 'break'
        folder = _diagnostics_root()
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))
        except OSError as error:
            self.log_event('error', str(error))
        return 'break'

    def inspect_board(self):
        if (self.worker is not None or self.inspect_worker is not None
                or self.smoke or self.closing or self.help_dialog):
            return
        save_files = bool(self.diagnostics.get())
        lang = log_language(self.language.get())
        self.log_event('inspecting')
        self.inspect_worker = Thread(
            target=self._run_inspect,
            args=(save_files, lang),
            name='puka-puka-inspect',
            daemon=True,
        )
        self.start_generation += 1
        self.configure_start_shortcut()
        self.inspect_worker.start()
        self.refresh()

    def _run_inspect(self, save_files=False, lang='zh-TW'):
        tag = '[試算]' if lang == 'zh-TW' else '[Analyze]'
        try:
            self._await_warmup(self.stop_event.is_set)
            from diagnostics import capture_and_inspect_live, format_board_grid

            result = capture_and_inspect_live(self.stop_event.is_set, save_files=save_files)
        except Exception as error:
            detail = _format_puka_text(str(error) or type(error).__name__, lang)
            self.messages.put(('info', f"{tag} {detail}"))
            return
        insp = result['inspection']
        summary = insp.get('summary') or {}
        scene_label = '場景' if lang == 'zh-TW' else 'scene'
        parts = [f"{tag} {scene_label}={insp.get('scene') or 'none'}"]
        if insp.get('rows'):
            parts.append(f"{insp['rows']}x4")
        if insp.get('latency_ms') is not None:
            parts.append(f"{insp['latency_ms']:.1f}ms")
        if summary:
            parts.append(f"minP={summary['min_prob']:.4f}({summary['worst_square']})")
            parts.append(f"minM={summary['min_margin']:.4f}")
        if insp.get('error'):
            err_key = '錯誤' if lang == 'zh-TW' else 'err'
            parts.append(f"{err_key}={_format_puka_text(insp['error'], lang)}")
            self.messages.put(('info', ' | '.join(parts)))
        elif insp.get('board') and insp.get('rows'):
            parts.append(f"inv={'OK' if insp.get('full_inventory') else 'BAD'}")
            self.messages.put(('info', ' | '.join(parts)))
            self.messages.put(('info', format_board_grid(insp['board'], insp['rows'], lang=lang)))
            rec = result.get('recommendation')
            if rec:
                move_txt = _format_move_label(rec['move'], lang)
                src_txt = _format_source(rec['source'], lang)
                if lang == 'zh-TW':
                    self.messages.put(('info', f"{tag} 建議走法：{move_txt}（{src_txt}，深度={rec['depth']}）"))
                else:
                    self.messages.put(('info', f"{tag} Move: {move_txt} ({src_txt}, depth={rec['depth']})"))
        else:
            self.messages.put(('info', ' | '.join(parts)))
        if save_files and (result.get('archive') or result.get('overlay')):
            self.messages.put(('diagnostics_saved', str(result.get('archive') or result.get('overlay'))))

    def start(self):
        if (self.worker is not None or self.inspect_worker is not None
                or self.smoke or self.closing or self.capturing or self.help_dialog):
            return
        try:
            target = match_limit(self.rounds.get().strip())
        except ValueError:
            self.log_event('invalid')
            return
        self.completed, self.target = 0, target
        self.stop_event.clear()
        self.state = 'starting'
        self.log_event('starting')
        self.worker = Thread(
            target=self.play,
            args=(target,),
            kwargs={'auto_refill': self.auto_refill.get(), 'diagnostics': self.diagnostics.get()},
            name='puka-puka-play',
        )
        self.start_generation += 1
        self.configure_start_shortcut()
        self.worker.start()
        self.refresh()

    def play(self, target, *, auto_refill=False, diagnostics=False):
        def notify(kind, *args):
            self.messages.put((kind, *args))

        recorder = None
        if diagnostics:
            from diagnostics import RaftDiagnosticsRecorder
            recorder = RaftDiagnosticsRecorder(async_snapshots=True)
        status = 'completed'
        error_text = None
        try:
            done = getattr(self, '_warmup_done', None)
            if done is not None and getattr(self, '_warmup_started', False):
                while not done.wait(0.05):
                    if self.stop_event.is_set():
                        raise InterruptedError('已停止')
            if done is None or not done.is_set():
                warmup_native_search()
                warmup_board_model()
            with closing(GameWindow(self.stop_event.is_set)) as game:
                notify('playing')
                if recorder is not None:
                    run(game, target, notify, auto_refill=auto_refill, recorder=recorder)
                else:
                    run(game, target, notify, auto_refill=auto_refill)
        except InterruptedError:
            status = 'stopped'
            notify('stopped')
        except Exception as error:
            status = 'error'
            error_text = str(error) or type(error).__name__
            notify('error', error_text)
        else:
            notify('finished')
        finally:
            if recorder is not None:
                try:
                    archive = recorder.finalize(status=status, error=error_text)
                except Exception:
                    pass
                else:
                    notify('diagnostics_saved', str(archive))

    def stop(self):
        if self.worker is not None and not self.stop_event.is_set():
            self.stop_event.set()
            self.state = 'stopping'
            self.log_event('stopping')
            self.refresh()

    def poll(self):
        start_requested = False
        try:
            while True:
                event, *args = self.messages.get_nowait()
                if event == 'start_shortcut':
                    start_requested |= args[0] == self.start_generation
                    continue
                if event == 'shortcut_status':
                    generation, value, ok = args
                    if (not ok and generation == self.start_generation and value == self.start_key.get()
                            and not (self.capturing or self.help_dialog or self.closing or self.worker)):
                        self.log_event(event, value)
                    continue
                if event in ('finished', 'stopped', 'playing'):
                    self.state = event
                elif event == 'completed':
                    self.completed = args[0]
                elif event == 'error':
                    self.state = 'error'
                self.log_event(event, *args)
                self.refresh()
        except Empty:
            pass
        if self.worker is not None and not self.worker.is_alive():
            self.worker = None
            self.configure_start_shortcut()
            self.refresh()
        inspect_worker = getattr(self, 'inspect_worker', None)
        if inspect_worker is not None and not inspect_worker.is_alive():
            self.inspect_worker = None
            inspect_worker = None
            self.configure_start_shortcut()
            self.refresh()
        if self.closing and self.worker is None and inspect_worker is None:
            self.root.destroy()
            return
        if not self.smoke and self.stop_shortcut:
            pressed = shortcut_down(self.stop_shortcut)
            stop_requested = pressed and not self.stop_held
            self.stop_held = pressed
            if not (self.capturing or self.help_dialog or self.closing):
                if stop_requested:
                    self.stop()
                elif start_requested:
                    self.start()
        self.root.after(50, self.poll)

    def show_developer_help(self):
        if self.closing:
            return
        if self.help_dialog is not None and self.help_dialog.winfo_exists():
            self.help_dialog.lift()
            return
        self.start_generation += 1
        self.configure_start_shortcut()
        self.help_dialog = build_developer_help_dialog(
            self.root, self.px, self.theme,
            title=self.text['developer_help_title'],
            heading=self.text['diagnostics'],
            body=self.text['diagnostic_body'],
            folder_intro=self.text['diagnostic_folder'],
            folder_text=_diagnostics_root(),
            on_open_folder=self.open_diagnostics,
            detail=self.text['diagnostic_detail'],
            project_heading=self.text['project'],
            project_url=PROJECT_URL,
            on_open_project=lambda: webbrowser.open(PROJECT_URL),
            close_text=self.text['close'],
            on_close=self.close_help,
            link_color=ACCENT,
        )
        self.refresh()

    def close_help(self):
        if self.help_dialog is not None:
            if self.help_dialog.winfo_exists():
                self.help_dialog.destroy()
            self.help_dialog = None
            self.configure_start_shortcut()
            self.refresh()

    def close(self):
        self.closing = True
        if self._prewarm_job is not None:
            try:
                self.root.after_cancel(self._prewarm_job)
            except tk.TclError:
                pass
            self._prewarm_job = None
        if self.start_listener is not None:
            self.start_listener.close()
        self.close_help()
        self.stop()

    def is_busy(self):
        return bool((self.worker and self.worker.is_alive())
                    or (self.inspect_worker and self.inspect_worker.is_alive()))

    def can_edit_language(self):
        return True

    def can_edit_shortcuts(self, *, shared_capture=False):
        return not (self.is_busy() or self.closing or self.help_dialog is not None
                    or (not shared_capture and self.capturing))

    def suspend_shortcuts(self, target='start'):
        self.begin_capture()

    def resume_shortcuts(self):
        self.end_capture()

    def apply_embedded_language(self, language):
        self.language.set(language)
        self.translate()

    def apply_embedded_settings(self, language, start_key, stop_key):
        self.suspend_shortcuts()
        self.start_key.set(canonical_hotkey(start_key))
        self.stop_key.set(canonical_hotkey(stop_key))
        self.apply_embedded_language(language)
        self.resume_shortcuts()

    def embedded_state(self):
        return {'_completed': self.completed}

    def restore_embedded_state(self, saved):
        self.completed = saved.get('_completed', 0)
        self.translate()

    show_help = show_developer_help
    open_help = show_developer_help
