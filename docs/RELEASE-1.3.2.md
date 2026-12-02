# Holodori-Auto v1.3.2

## 繁體中文

### 浮台棋

- 落子前無法確認盤面時，會以多張畫面重讀棋盤和候補棋，再用確認後的盤面重新求解。選子及落點仍須通過高亮檢查。
- 回到我方回合後，若畫面中的候補棋與推算不符，或無法從棋帽確認唯一的對手走法，程式會先繼續比對。4 秒後仍未確認，就重讀整個棋盤和候補棋，確認對手已走完後繼續同一局。
- 勝、和、負在第一個可確認的結果畫面就計入已完成局數，接著處理領獎及轉場。結果辨識會核對按鈕外框，避免在轉場時誤判。從可辨識的單人入口、選關、對局或結算畫面按開始，程式可從該處接續。
- 4×4 棋盤改用原生 CPU 搜尋，逐層加深，每次求解有 15 秒預算。證明有強制勝法就立即採用，證明所有走法都會輸就選能撐最久的一步。時間用完時採用最後一層完整搜尋的結果。符合條件的三排棋局仍可查詢公開的動物將棋棋譜庫。

### 文件、授權與驗證

- 統一六種語言 README 的下載、使用、建置與維護說明，說明程式以畫面辨識運作、只支援 16:9 遊戲視窗，並依遊戲字串核對各語言的小遊戲名稱。補充浮台棋的流程及診斷文件。
- 專案原創程式碼與文件採用 MIT 授權。跳繩程式與 YOLO 衍生權重沿用 AGPL-3.0-only，第三方材料保留各自的條款及聲明。第三方聲明補列比大小的部分程式碼來源。[授權與對應原始碼](https://github.com/harrykuang-dev/Holodori-Auto/blob/v1.3.2/LICENSES.md) · [第三方聲明](https://github.com/harrykuang-dev/Holodori-Auto/blob/v1.3.2/THIRD_PARTY_NOTICES.md)
- 增加多幀重讀、結果辨識與接續流程的測試，以及可在 Windows 封裝版離線驗證 4×4 強制勝負的檢查命令。

下載並解壓 `Holodori-Auto-v1.3.2-windows.7z`，再執行 `Holodori-Auto.exe`。選用的 TensorRT 元件可沿用 1.3.1 的檔案。兩份壓縮檔的校驗值見 `SHA256SUMS.txt`。[使用說明](https://github.com/harrykuang-dev/Holodori-Auto/blob/v1.3.2/README.zh-TW.md)

## English

### Raft Chess

- If the board cannot be confirmed just before a move, the program rereads the board and reserves across multiple frames and recalculates the move from the confirmed position. It still checks the selection and destination highlights before clicking.
- Once it is your turn again, the program keeps checking if the visible reserves differ from what it expected or if the hats do not identify a unique opponent move. If the position is still unconfirmed after four seconds, it rereads the full board and reserves and resumes the same match once it confirms that the opponent has played.
- Wins, draws, and losses count on the first confirmed result screen. The program then handles rewards and transitions. It checks the Next button's outline to distinguish the first result screen from a transition. Start from a recognizable solo lobby, stage selection, active match, or result screen to continue from there.
- The 4×4 board uses native CPU search with iterative deepening and a 15-second budget per search. It immediately plays a proven forced win, delays defeat as long as possible if every move is a proven loss, and uses the last completed depth if time runs out. Eligible three-row positions can still use the public Animal Shogi tablebase.

### Documentation, licensing, and validation

- Aligned the six localized READMEs on downloads, usage, builds, and maintenance. They describe how the program uses screen recognition, specify the 16:9 game-window requirement, and use minigame names checked against the game's localized strings. The Raft Chess documentation covers match flow and diagnostics.
- Original project code and documentation use the MIT License. The Jump Rope implementation and YOLO-derived weights retain AGPL-3.0-only, and third-party material retains its respective terms and notices. The notices now credit an additional code source for High & Low. [Licensing and corresponding source](https://github.com/harrykuang-dev/Holodori-Auto/blob/v1.3.2/LICENSES.md) · [Third-party notices](https://github.com/harrykuang-dev/Holodori-Auto/blob/v1.3.2/THIRD_PARTY_NOTICES.md)
- Added tests for multi-frame recovery, result detection, and resuming the match flow, plus an offline command to check forced wins and losses in the packaged 4×4 solver.

Download and extract `Holodori-Auto-v1.3.2-windows.7z`, then run `Holodori-Auto.exe`. The optional TensorRT component from 1.3.1 can be reused. See `SHA256SUMS.txt` for both archive checksums. [README](https://github.com/harrykuang-dev/Holodori-Auto/blob/v1.3.2/README.md)
