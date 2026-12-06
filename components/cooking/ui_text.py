"""Localized Cooking interface and automatic model loading."""
UI = {
    '繁體中文': {
        'instructions': '先進入食材妙廚房遊戲，再點擊「開始」',
        'close': '關閉',
        'idle': '等待開始', 'loading': '正在載入模型…',
        'ready': '模型已載入；點擊「開始」或在遊戲中按 F8',
        'starting': '準備開始…', 'waiting_focus': '等待遊戲前景；切回料理畫面後開始',
        'running': '執行中', 'paused': '已暫停；回到遊戲按 F8 繼續',
        'stopping': '正在停止…', 'finished': '已結束；可再次開始',
        'error': '執行失敗；請查看紀錄。',
        'shortcut': '開始快捷鍵可載入模型並開始；執行中可暫停／繼續。停止快捷鍵結束執行。',
    },
    '简体中文': {
        'instructions': '先进入拼配厨房游戏，再点击「开始」',
        'close': '关闭',
        'idle': '等待开始', 'loading': '正在加载模型…',
        'ready': '模型已加载；点击「开始」或在游戏中按 F8',
        'starting': '准备开始…', 'waiting_focus': '等待游戏前台；切回料理画面后开始',
        'running': '运行中', 'paused': '已暂停；返回游戏按 F8 继续',
        'stopping': '正在停止…', 'finished': '已结束；可再次开始',
        'error': '运行失败；请查看记录。',
        'shortcut': '开始快捷键可加载模型并开始；运行中可暂停／继续。停止快捷键结束运行。',
    },
    'English': {
        'instructions': 'Open Collect Cooking, then click “Start”.',
        'close': 'Close',
        'idle': 'Waiting to start', 'loading': 'Loading models…',
        'ready': 'Model loaded; click Start or press F8 in the game',
        'starting': 'Preparing to start…', 'waiting_focus': 'Waiting for the game; return to Collect Cooking to start',
        'running': 'Running', 'paused': 'Paused; return to the game and press F8',
        'stopping': 'Stopping…', 'finished': 'Finished; ready to start again',
        'error': 'Run failed; see the log.',
        'shortcut': 'The start shortcut loads models and starts; during a run it pauses / resumes. The stop shortcut ends the run.',
    },
}

# The game names below match LangClientCommon clientId 691271528243200.
UI['日本語'] = dict(
    close='閉じる',
    instructions='先に「そろえてクッキング」を開き、「開始」をクリック',
    idle='開始待ち', loading='モデルを読み込み中…',
    ready='読み込み完了。「開始」をクリックするか、ゲーム内で F8', starting='開始準備中…',
    waiting_focus='ゲームの表示待ち。「そろえてクッキング」に戻ると開始します',
    running='実行中', paused='一時停止中。ゲームに戻り F8 で再開', stopping='停止中…',
    finished='終了しました。再度開始できます', error='実行に失敗しました。ログを確認してください。',
    shortcut='開始キーでモデルを読み込んで開始し、実行中は一時停止／再開します。停止キーで終了します。',
)
UI['한국어'] = dict(
    close='닫기',
    instructions='먼저 모아 쿠킹을 열고 「시작」을 누르세요',
    idle='시작 대기 중', loading='모델을 불러오는 중…',
    ready='모델 준비 완료. 「시작」을 누르거나 게임에서 F8', starting='시작 준비 중…',
    waiting_focus='게임 대기 중. 모아 쿠킹 화면으로 돌아가면 시작합니다',
    running='실행 중', paused='일시 정지. 게임으로 돌아가 F8로 재개', stopping='중지 중…',
    finished='종료됨. 다시 시작할 수 있습니다', error='실행 실패. 기록을 확인하세요.',
    shortcut='시작 키로 모델을 불러오고 시작하며, 실행 중에는 일시 정지/재개합니다. 중지 키로 종료합니다.',
)
UI['Indonesian'] = dict(
    close='Tutup',
    instructions='Buka Collect Cooking, lalu klik “Mulai”.',
    idle='Menunggu mulai', loading='Memuat model…',
    ready='Model siap; klik “Mulai” atau tekan F8 di dalam game', starting='Bersiap memulai…',
    waiting_focus='Menunggu game; kembali ke Collect Cooking untuk memulai',
    running='Berjalan', paused='Dijeda; kembali ke game dan tekan F8', stopping='Menghentikan…',
    finished='Selesai; siap memulai lagi', error='Gagal berjalan; lihat catatan.',
    shortcut='Pintasan mulai memuat model dan memulai; saat berjalan untuk menjeda/melanjutkan. Pintasan berhenti mengakhiri sesi.',
)

UI['繁體中文'].update(
    title='自動料理', language='語言/Language', games='目標局數', start='開始', stop='停止',
    start_key='開始快捷鍵', stop_key='停止快捷鍵', completed='已完成：{completed} / {target} 局',
    invalid_games='局數必須是正整數。', conflict='開始與停止快捷鍵不能重疊。',
    hotkey_error='無法註冊快捷鍵 {key}（{error}）；請改用其他按鍵。',
    developer='開發者模式', developer_help='開發者模式說明', burst_tray='完成1道後結束',
    diagnostic_body='會儲存辨識結果、點擊時序、部分遊戲截圖及效能摘要，用於定位與排查異常。資料不會自動上傳。',
    diagnostic_folder='診斷資料位於：',
    diagnostic_detail='每次執行會建立以日期時間命名的 ZIP。如遇異常，可透過下方項目地址提交 GitHub issue，附上問題描述與診斷包。開啟開發者模式會增加效能負擔。',
    project='項目地址：', diagnostic_saved='診斷包已儲存：{path}', diagnostic_error='無法儲存診斷包：{error}',
)
UI['简体中文'].update(
    title='自动料理', language='语言/Language', games='目标局数', start='开始', stop='停止',
    start_key='开始快捷键', stop_key='停止快捷键', completed='已完成：{completed} / {target} 局',
    invalid_games='局数必须是正整数。', conflict='开始与停止快捷键不能重叠。',
    hotkey_error='无法注册快捷键 {key}（{error}）；请改用其他按键。',
    developer='开发者模式', developer_help='开发者模式说明', burst_tray='完成1道后结束',
    diagnostic_body='会保存识别结果、点击时序、部分游戏截图及性能摘要，用于定位与排查异常。资料不会自动上传。',
    diagnostic_folder='诊断资料位于：',
    diagnostic_detail='每次运行会建立以日期时间命名的 ZIP。如遇异常，可通过下方项目地址提交 GitHub issue，附上问题描述与诊断包。开启开发者模式会增加性能负担。',
    project='项目地址：', diagnostic_saved='诊断包已保存：{path}', diagnostic_error='无法保存诊断包：{error}',
)
UI['English'].update(
    title='Collect Cooking Auto', language='Language', games='Target games', start='Start', stop='Stop',
    start_key='Start shortcut', stop_key='Stop shortcut', completed='Completed: {completed} / {target} games',
    invalid_games='Enter a positive whole number of games.', conflict='Start and stop shortcuts must not overlap.',
    hotkey_error='Cannot register shortcut {key} ({error}). Choose another key.',
    developer='Developer mode', developer_help='Developer mode information', burst_tray='End after 1 dish',
    diagnostic_body='Saves recognition results, click timing, selected game screenshots and performance summaries for troubleshooting. Data is not uploaded automatically.',
    diagnostic_folder='Diagnostic files:',
    diagnostic_detail='Each run creates a dated ZIP. If a problem occurs, attach it to a GitHub issue with a description. Developer mode adds processing overhead.',
    project='Project:', diagnostic_saved='Diagnostic ZIP saved: {path}', diagnostic_error='Could not save diagnostic ZIP: {error}',
)
UI['日本語'].update(
    title='自動クッキング', language='言語/Language', games='目標プレイ回数', start='開始', stop='停止',
    start_key='開始ショートカット', stop_key='停止ショートカット', completed='完了：{completed} / {target} 回',
    invalid_games='プレイ回数は1以上の整数を入力してください。', conflict='開始と停止のショートカットは別のキーにしてください。',
    hotkey_error='ショートカット {key} を登録できません（{error}）。別のキーを選んでください。',
    developer='開発者モード', developer_help='開発者モードの説明', burst_tray='1品完成後に終了',
    diagnostic_body='問題の調査用に認識結果、クリックのタイミング、一部のゲーム画像、処理時間の概要を保存します。自動アップロードは行いません。',
    diagnostic_folder='診断データの保存先：',
    diagnostic_detail='実行ごとに日時付きの ZIP を作成します。問題が発生した場合は、下記の GitHub issue に状況と診断 ZIP を添付してください。有効にすると処理負荷が増えます。',
    project='プロジェクト：', diagnostic_saved='診断 ZIP を保存しました：{path}', diagnostic_error='診断 ZIP を保存できません：{error}',
)
UI['한국어'].update(
    title='자동 쿠킹', language='언어/Language', games='목표 판수', start='시작', stop='중지',
    start_key='시작 단축키', stop_key='중지 단축키', completed='완료: {completed} / {target} 판',
    invalid_games='판수는 양의 정수로 입력하세요.', conflict='시작과 중지 단축키는 서로 달라야 합니다.',
    hotkey_error='단축키 {key} 등록 실패 ({error}). 다른 키를 선택하세요.',
    developer='개발자 모드', developer_help='개발자 모드 안내', burst_tray='1요리 완료 후 종료',
    diagnostic_body='문제 진단을 위해 인식 결과, 클릭 시점, 일부 게임 화면과 성능 요약을 저장합니다. 자료는 자동으로 업로드되지 않습니다.',
    diagnostic_folder='진단 자료 위치:',
    diagnostic_detail='실행마다 날짜와 시간이 포함된 ZIP을 만듭니다. 문제가 생기면 아래 GitHub issue에 설명과 진단 ZIP을 첨부하세요. 활성화하면 처리 부하가 늘어납니다.',
    project='프로젝트:', diagnostic_saved='진단 ZIP 저장됨: {path}', diagnostic_error='진단 ZIP 저장 실패: {error}',
)
UI['Indonesian'].update(
    title='Collect Cooking Otomatis', language='Bahasa/Language', games='Target permainan', start='Mulai', stop='Hentikan',
    start_key='Pintasan mulai', stop_key='Pintasan berhenti', completed='Selesai: {completed} / {target} permainan',
    invalid_games='Masukkan jumlah permainan berupa bilangan bulat positif.', conflict='Pintasan mulai dan berhenti tidak boleh sama.',
    hotkey_error='Tidak dapat mendaftarkan pintasan {key} ({error}). Pilih tombol lain.',
    developer='Mode pengembang', developer_help='Penjelasan mode pengembang', burst_tray='Akhiri setelah 1 hidangan',
    diagnostic_body='Menyimpan hasil pengenalan, waktu klik, sebagian tangkapan layar game, dan ringkasan performa untuk mendiagnosis masalah. Data tidak diunggah otomatis.',
    diagnostic_folder='Lokasi data diagnostik:',
    diagnostic_detail='Setiap sesi membuat ZIP bertanggal. Jika terjadi masalah, lampirkan ZIP dan penjelasannya pada issue GitHub di bawah. Mode ini menambah beban pemrosesan.',
    project='Proyek:', diagnostic_saved='ZIP diagnostik disimpan: {path}', diagnostic_error='Gagal menyimpan ZIP diagnostik: {error}',
)
for language,prompt in {
    'English':'Press shortcut…', '繁體中文':'請按下快捷鍵…', '简体中文':'请按下快捷键…',
    '日本語':'キーを押してください…', '한국어':'단축키를 눌러 주세요…', 'Indonesian':'Tekan pintasan…',
}.items():UI[language]['capture']=prompt

UI = {name: UI[name] for name in ('English', '繁體中文', '日本語', '한국어', 'Indonesian', '简体中文')}
