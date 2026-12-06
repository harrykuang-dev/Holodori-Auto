# Raft Chess / 浮台棋

The Raft Chess feature is implemented in [`components/puka_puka`](../components/puka_puka). Its navigation label and the in-game name used in the instructions are localized independently.

- `win_window.py` verifies the foreground game process and keeps the client geometry fixed while capturing or clicking. The Start shortcut activates the game before capture. It restores a minimized game with Windows and checks that its client is visible in a supported 16:9 layout.
- `stages.py` identifies the solo lobby, stage cards, results, rewards, event settlement pages and the energy dialog from visual controls. The outlined blue button identifies the result screen. Its checkmark identifies reward confirmation for both wins and losses. Normal and Challenge both start from the center card once the game makes it available. A refill requires the user to enable the checkbox and the panel to show the default one-item selection.
- `board_model.py` runs `raft-board.onnx` (a lightweight dual-stream MobileNetV3-Small hat encoder + spatial 3×3 deck encoder + 2-layer grid-context Transformer, ~6.9 MB FP32, CPU-only ONNX Runtime) over the entire 3×4 or 4×4 board in a single pass (~5 ms median on CPU). Separate hat and deck streams with non-clipping row-4 hat bounds avoid seam bleeding and clipped front-row hats, while board-level self-attention resolves foreground-hat deck overlaps and portrait/speech-bubble occlusions.
- `vision.py` checks raft edges to distinguish three- and four-row boards when entering a match, decodes per-square probabilities using both confidence and top1–top2 margin checks, enforces the dual-king invariant, and matches opponent replies via log-likelihood scoring over all legal successors consistent with the visible reserves. A warning banner can cover the back row, so reading resumes when it clears.
- `pilot.py` verifies the board before selecting a piece and checks the selection and destination highlights before the final click. If a pre-click check fails or an opponent reply remains unclear for four seconds, `BoardWindow` fuses log-probabilities across multiple fresh frames to recover the board before recalculating the move.
- `diagnostics.py` provides live session vision recording (rolling frame ring buffer, `events.jsonl`, automatic annotated overlay snapshots on stalls/low-confidence/inventory anomalies, and a scrubbed `diagnostics.zip`) plus a one-click **Inspect Board** dry-run capture in `puka_ui.py` that reads one live frame without sending game input.
- `tools/analyze_raft_vision.py` replays desktop recordings (`.mp4`), screenshots, or diagnostic folders offline and produces `report.json`, `report.html`, and annotated tile overlays.
- `solver.py` uses the same rules for both board sizes. The public Animal Shogi tablebase covers eligible standard eight-piece positions on the three-row board. The 4×4 board uses `native_search.py` for iterative deepening with a 15-second budget per search, falling back to local Python search when unavailable.

```powershell
python -m unittest discover -s tests -p 'test_puka*.py' -v
python tools/analyze_raft_vision.py <recording-or-screenshot>
```

## 繁體中文

- 浮台棋在進入對局時確認三排或四排，並沿用該尺寸至本局結束。棋盤辨識使用內建的 `raft-board.onnx`（雙分支輕量網格上下文模型，約 6.9 MB、純 CPU 整盤推論中位數約 5 ms），同時讀取每格獨立的棋帽與 `3×3` 浮台空間特徵，並透過整盤自注意力處理前排高帽疊蓋後排浮台與頭像／對話框遮擋。
- 單幀讀盤會同時檢查最高機率、前兩名信心差（margin）與雙方各一枚隊長約束；對手回應則對所有符合候補棋子的合法後續局面以對數似然（log-likelihood）評分比對。若回到我方回合仍無法確認對手走法，4 秒後或首次選子前核對失敗時，改以多幀對數機率融合重讀棋盤與候補棋再重新求解。
- 介面內提供「記錄辨識診斷」勾選框、「即時盤面健檢」與「診斷資料夾」按鈕：開啟診斷記錄後，對局遇卡頓、低信心／低邊際或觸發重讀會自動保存原圖、前幾幀緩衝圖、標註每格機率的疊圖（`overlay.jpg`）與完整 `diagnostics.zip`；點擊「即時盤面健檢」可在不點擊遊戲的前提下抓取單幀立刻檢視辨識結果與建議走法。
- 可使用 `python tools/analyze_raft_vision.py <影片或截圖>` 離線回放錄影或截圖，自動產出 `report.json`、`report.html` 與異常疊圖供分析。
