## 繁體中文

### 料理

- 簡單和普通難度也能辨識結算畫面並自動續關。
- 新增「爆盤」選項。完成一道菜後會依序挑選不同食物，避免湊成三個，直到托盤爆掉，再結算並開始下一局。
- 食材點位辨識統一使用 ResNet-101，料理仍可使用 CPU 推論。

### 浮台棋

- 修正勝利和失敗畫面按下「下一步」後卡在領獎頁的問題。程式現在以右下角的按鈕外框和勾號辨識「OK」，不再依賴中央獎勵卡的白色比例。 [Issue #28](https://github.com/harrykuang-dev/Holodori-Auto/issues/28)

### 共用底層

- 整合視窗操作、滑鼠輸入、快捷鍵、設定儲存和診斷封存。跳繩與料理共用 GPU 偵測和部分推論底層，沿用各自的模型和快取。

下載 `Holodori-Auto-v1.3.3-windows.7z`，解壓後執行 `Holodori-Auto.exe`。TensorRT 為選用元件，可沿用舊版套件。下載檔案的校驗值見 `SHA256SUMS.txt`。

## English

### Cooking

- Automatic continuation now recognizes the results screens on Easy and Normal.
- Added an optional Burst Tray mode. After finishing one dish, the program picks different foods to avoid forming triples until the tray bursts, then handles the results and starts the next round.
- Food point recognition now uses ResNet-101. Cooking still supports CPU inference.

### Raft Chess

- Fixed a stall on the reward screen after wins and losses. The program recognizes OK from the outline and checkmark of the lower-right button regardless of the reward card's background. [Issue #28](https://github.com/harrykuang-dev/Holodori-Auto/issues/28)

### Shared infrastructure

- Shared window handling, mouse input, shortcuts, settings storage and diagnostic archiving across features. Jump Rope and Cooking share GPU detection and parts of their inference infrastructure, with separate models and caches.

Extract `Holodori-Auto-v1.3.3-windows.7z` and run `Holodori-Auto.exe`. The optional TensorRT add-on from earlier releases can be reused. See `SHA256SUMS.txt` for download checksums.

