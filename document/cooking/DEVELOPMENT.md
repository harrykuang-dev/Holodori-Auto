# 開發說明

> Current source / 目前原始碼 [components/cooking](../../components/cooking/). [Original reference / 原始文件](https://github.com/harrykuang-dev/Hololive-Dreams-Collect-Cooking-Auto/blob/90c09a242fe335284588d895482a25efe17c3ba6/docs/DEVELOPMENT.md) describes the historical standalone layout and commands. For the current program, use the [shared build and validation instructions](../ARCHITECTURE.md).

Holodori-Auto 標準版包含 DirectML 與 CPU 備援。TensorRT 以選用元件提供。模型格式、FP32 精度、快取與自動切換機制見[模型推論說明](INFERENCE.md)。

## 環境、模型與預檢

依[原始碼安裝說明](../../README.md)準備 Windows x64 與 Python 3.13。在倉庫根目錄執行：

```powershell
python tools/fetch_models.py
python tools/check_models_runtime.py
python main.py
```

安裝工具按 [manifest](../../components/cooking/models-manifest.json) 檢查壓縮包與模型。模型預檢會載入並暖機 ResNet-101，並回報實際後端。封裝後傳入 `--executable dist/Holodori-Auto/Holodori-Auto.exe` 可驗證可攜版。預檢不擷取或操作遊戲。

## 診斷格式

GUI開發者模式共用 `holodori/diagnostic_io.py`，在正常停止或例外結束後於 `%LOCALAPPDATA%\Holodori-Auto\diagnostics\cooking\` 產出單一已驗證的 `cooking-<timestamp>.zip`，硬上限 25,000,000 位元組（25 MB，包含 ZIP 檔頭、索引及中繼資料），不再切分為多個 `.parts/` 分段。關鍵輸入（`inputs.jsonl`）及逐局結果（`round-results.jsonl`）完整保留；僅在純文字超限時，`trace.jsonl` 按完整 JSONL 行保留頭尾並插入合法的 `{"truncated":true,...}` 標記。結算圖與異常／一般截圖按優先級淘汰，優先保留結算圖與卡頓／異常截圖。內容包含：

- `diagnostic.json`：版本、模型、系統與顯示器環境（含 HDR 資訊）、動作與等待原因統計、各食材累計分析耗時及刪減計數。
- `trace.jsonl`：辨識、規劃與耗時紀錄，以 `stream` 區分每局來源。
- `inputs.jsonl`：完整輸入、補點及過場紀錄，以 `stream` 區分每局來源。
- `round-results.jsonl`：每局實際分數、完成料理數、確認狀態、執行時間、實際後端、點擊數、等待原因及耗時摘要。無法確認數字時保存null及原因，不用內部估計或歷史最佳分數代替。
- `image-index.json`：原畫面參照、JPEG路徑、原尺寸與儲存尺寸。
- `round-screenshots/`：逐局結算截圖，與一般截圖共用 100 張／16 MB 容量上限，一般截圖優先於異常與結算截圖淘汰。逐局文字中的圖片路徑是原始參照，現存圖片以 `image-index.json` 為準。
- `screenshots/`：近期採樣畫面及卡頓／失敗追蹤畫面，與結算圖共用容量限制。
- `metadata/`：逐局摘要、執行檔案與模型指紋、擷取效能摘要。
- `launcher-tail.txt`：近期啟動紀錄。

截圖最長邊1536像素，以JPEG壓縮並以 `ZIP_STORED` 存入（避免無效重複壓縮）。一般畫面最多每2秒保留一張；超出張數、記憶體或 25 MB 預算時優先淘汰較早的一般截圖。停止時背景編碼執行緒具 10 秒等待上限，逾時仍會安全封裝已寫入資料而不卡死。成功打包並驗證 ZIP 後會自動移除 `.staging-*` 暫存資料夾，並依命名規則保留最新 30 份壓縮檔；Windows帳號路徑會替換為匿名參照，診斷包不包含完整影片、權重、原始碼副本或設定檔。

一般模式不保存詳細截圖或辨識紀錄，結束後移除該次暫存資料。舊版 `%LOCALAPPDATA%\CollectCookingAuto\sessions` 目錄不主動刪除或搬移。

開發用直接CLI保留完整記錄入口：

```powershell
python components/cooking/outputs/kitchen-bot/standalone.py --point-model components/cooking/models/inference/point-classifier-resnet101.onnx --games 5
```

此入口預設保存原生尺寸錄影及完整逐幀資料，容量需求與GUI診斷包不同。
