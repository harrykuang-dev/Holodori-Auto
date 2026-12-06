# Raft Chess / 浮台棋

The Raft Chess feature is implemented in [`components/puka_puka`](../components/puka_puka). Its navigation label and the in-game name used in the instructions are localized independently.

- `win_window.py` verifies the foreground game process and keeps the client geometry fixed while capturing or clicking. The Start shortcut activates the game before capture. It restores a minimized game with Windows and checks that its client is visible in a supported 16:9 layout.
- `stages.py` identifies the solo lobby, stage cards, results, rewards, event settlement pages and the energy dialog from visual controls. The outlined blue button identifies the result screen. Its checkmark identifies reward confirmation for both wins and losses. Normal and Challenge both start from the center card once the game makes it available. A refill requires the user to enable the checkbox and the panel to show the default one-item selection.
- `vision.py` checks raft edges to distinguish three- and four-row boards when entering a match. The confirmed row count supplies the geometry for both the ordinary and selected views until that match ends. Hat shapes and the color and pattern of the raft markings identify pieces. The reader checks visible white edges when nearby art overlaps an empty raft and uses matching colored marks to confirm clipped hats. A warning banner can cover the back row, so reading resumes when it clears.
- `hat_side_model.py` uses a small CPU model to resolve an uncertain side for a known non-leader hat on a direct board read. Agreeing raft markings and hat profiles take priority. Reply tracking compares observations with legal replies and visible reserves, and can retain one temporarily hidden piece in an unchanged square. A relocation needs visible evidence at its destination and a deployment also needs the matching reserve to disappear.
- `pilot.py` verifies the board before selecting a piece and checks the selection and destination highlights before the final click. If the initial check fails, the program rebuilds the position from an eight-frame window and recalculates the move. An unclear opponent reply on your turn also triggers a full reread after four seconds. The recovered board must differ from both the board before your move and the board immediately after it. The program then calculates a move from the confirmed board and reserves.
- A run can start from a recognized entry, match or result screen in the solo flow. Wins, draws and losses count as soon as the first result screen is confirmed. Reward and event pages are handled afterward.
- `puka_ui.py` displays the localized completed-round count and appends run events to the scrollable log below Start and Stop. The log stays in memory and clears when the feature closes.
- `solver.py` uses the same rules for both board sizes. The public Animal Shogi tablebase covers eligible standard eight-piece positions on the three-row board. The request contains the abstract board, reserves and side to move. The 4×4 board uses `native_search.py` for iterative deepening with a 15-second budget per search. A proven win stops the search. When every move is a proven loss, the solver picks the move that delays defeat longest. Otherwise it returns the result from the last fully searched depth. Local Python search is available when the native solver cannot be loaded.

```powershell
python -m unittest discover -s tests -p 'test_puka*.py' -v
```

For a recognition report, include the full game window with reserves visible and the last lines of the run log. For a pause after a move or screen transition, include a short recording from the last action to the pause. Recordings and snapshots are collected manually. Replays and fixtures can exercise recognition without clicking the game.

Use `python tools/calibrate_raft_hats.py <annotated-captures.npz>` to regenerate the compact hat references from labeled square crops. The tool writes silhouettes and highlight descriptors.

## 繁體中文

- 浮台棋在進入對局時確認三排或四排，並沿用該尺寸至本局結束。辨識依據包括棋帽的形狀、朝向，以及浮台標記的顏色和圖案。空白浮台會檢查可見白邊，帽子遭遮擋時會比對可見的同陣營標記。一般讀盤遇到棋種已確認、陣營不明的非隊長棋子時，可用本機模型輔助判斷。
- 對手回應依合法走法與畫面中的候補棋核對。若回到我方回合仍無法確認對手走法，4 秒後會以多幀重讀棋盤與候補棋。新局面必須和我方落子前、以及我方剛落子時的局面都不同，才能繼續。首次選子前的核對失敗時，也會從八幀重新確認盤面並求解。落子前仍要核對選子和落點高亮。
- 可從單人流程中可辨識的入場、對局或結果畫面開始。勝、和、負在確認第一個結果畫面時就計入局數，右下角藍色按鈕的外框和勾號用來辨識續關，領獎與活動頁會接著處理。
- 符合條件的三排棋局可查詢公開的動物將棋棋譜庫。4×4 棋盤使用原生 CPU 逐層搜尋，每次求解有 15 秒預算。證明有強制勝法就採用，證明所有走法都會輸就選能撐最久的一步，其餘情況採用最後一層完整搜尋的結果。原生求解器無法載入時可回退至 Python 搜尋。
- 開始與停止按鈕下方的可捲動記錄會顯示落子、結算與錯誤。記錄只在記憶體中，關閉浮台棋即清空。辨識問題請提供含候補棋子的完整畫面與最後幾行記錄。若在落子或轉場後停住，短錄影從最後一次操作錄到停住即可。
