# Raft Chess / 浮台棋

The Raft Chess feature is implemented in [`components/puka_puka`](../components/puka_puka). Its navigation label and the in-game name used in the instructions are localized independently.

- `win_window.py` verifies the foreground game process and keeps the client geometry fixed while capturing or clicking. The Start shortcut activates the game before capture. It restores a minimized game with Windows and checks that its client is visible in a supported 16:9 layout.
- `stages.py` identifies the solo lobby, stage cards, results, rewards, event settlement pages and the energy dialog from visual controls. The outlined blue button identifies the result screen. Its checkmark identifies reward confirmation for both wins and losses. Normal and Challenge both start from the center card once the game makes it available. A refill requires the user to enable the checkbox and the panel to show the default one-item selection.
- `board_model.py` runs `raft-board.onnx` (a lightweight dual-stream MobileNetV3-Small hat encoder + spatial 3×3 deck encoder + 2-layer grid-context Transformer, ~6.9 MB FP32, CPU-only ONNX Runtime) over the entire 3×4 or 4×4 board in a single pass (~5 ms median on CPU). Separate hat and deck streams with non-clipping row-4 hat bounds avoid seam bleeding and clipped front-row hats, while board-level self-attention resolves foreground-hat deck overlaps and portrait/speech-bubble occlusions.
- `vision.py` checks raft edges to distinguish three- and four-row boards when entering a match, decodes per-square probabilities using both confidence and top1–top2 margin checks, enforces the dual-king invariant, and matches opponent replies via log-likelihood scoring over all legal successors consistent with the visible reserves. A warning banner can cover the back row, so reading resumes when it clears.
- `pilot.py` verifies the board before selecting a piece (`0.15s` pre-click confirmation) and checks the selection and destination highlights before the final click. While waiting (`0.50s` post-banner confirmation) across the turn-transition and warning banners, off-book candidate replies are speculatively pre-solved in the background and reused only if the post-banner confirmed position matches exactly. If a pre-click check fails or an opponent reply remains genuinely mismatched for four seconds, `BoardWindow` fuses log-probabilities across multiple fresh frames to recover the board before recalculating the move.
- `diagnostics.py` provides live session vision recording (rolling frame ring buffer, deduplicated `events.jsonl`, automatic ASCII-annotated `overlay.jpg` snapshots on stalls/low-confidence/inventory anomalies, and a scrubbed `diagnostics.zip`) plus a one-click **Inspect Board** dry-run capture in `puka_ui.py` that reads one live frame without sending game input.
- `tools/analyze_raft_vision.py` replays desktop recordings (`.mp4`), screenshots, or diagnostic folders offline and produces `report.json`, `report.html`, and annotated tile overlays.
- `opening_book.py` loads the bundled offline `raft-book.bin` (~658 KB compressed, 171k+ entries with vertical mirror support) covering complete independently verified winning strategies for 13/14 observed 3×4 openings and 3/4 fixed 4×4 openings plus deep opening lines and winning deviation subtrees for both symmetric openings.
- `native_search.py` and `solver.py` run completely offline during live play (zero network requests): instant `<0.01 ms` book lookups fall back to a unified 3×4/4×4 Numba engine (~3.5–3.8M nodes/sec) with a persistent 2-bucket Zobrist transposition table, zero-GIL `GetTickCount64` clock and abort flag, PVS, Aspiration windows, MVV-LVA/check/killer/history ordering, `POPCOUNT16` mobility evaluation, and dynamic soft-deadline time management. Explicit `probe()` calls also persist responses locally.

```powershell
python -m unittest discover -s tests -p 'test_puka*.py' -v
python tools/analyze_raft_vision.py <recording-or-screenshot>
```

## 繁體中文

- 浮台棋在進入對局時確認三排或四排，並沿用該尺寸至本局結束。棋盤辨識使用內建的 `raft-board.onnx`（雙分支輕量網格上下文模型，約 6.9 MB、純 CPU 整盤推論中位數約 5 ms），同時讀取每格獨立的棋帽與 `3×3` 浮台空間特徵，並透過整盤自注意力處理前排高帽疊蓋後排浮台與頭像／對話框遮擋。
- 單幀讀盤會同時檢查最高機率、前兩名信心差（margin）與雙方各一枚隊長約束；對手回應則對所有符合候補棋子的合法後續局面以對數似然（log-likelihood）評分比對。換回合與危險警告橫幅期間會在背景預先求解未命中開局庫的候選局面，橫幅結束並經 `0.50s` 穩定確認且盤面完全一致時直接採用（不一致則立即中止並重新求解）；選子前保留 `0.15s` 連續核對與選中／落點驗證。若確實出現追蹤不符超過 4 秒或首次選子前核對失敗，改以多幀對數機率融合重讀棋盤與候補棋再重新求解。
- 求解與開局庫全程**離線執行（不連網）**：內建 `raft-book.bin`（約 658 KB、17 萬筆以上並支援垂直鏡像查詢），涵蓋 13/14 種 3×4 開局與 3/4 種 4×4 固定開局的完整必勝全局樹，以及兩種對稱開局的深度開局主線與分支必勝樹（`<0.01 ms` 即時回應）；未命中離線庫的局面由支援 3×4 與 4×4 的新版 Numba 原生核心（2-bucket 跨回合 Zobrist 置換表、零 GIL 計時、PVS／Aspiration／MVV-LVA／將軍／Killer／History 排序、`POPCOUNT16` 評估與動態軟時限）接手高速求解。
- 介面內提供「記錄辨識診斷」勾選框、「即時盤面健檢」與「診斷資料夾」按鈕：開啟診斷記錄後，對局遇卡頓、低信心／低邊際或觸發重讀會自動保存原圖、前幾幀緩衝圖、全 ASCII 標註每格機率的疊圖（`overlay.jpg`）、去重後的事件日誌與完整 `diagnostics.zip`；點擊「即時盤面健檢」可在不點擊遊戲的前提下抓取單幀立刻檢視辨識結果與建議走法。
- 可使用 `python tools/analyze_raft_vision.py <影片或截圖>` 離線回放錄影或截圖，自動產出 `report.json`、`report.html` 與異常疊圖供分析。
