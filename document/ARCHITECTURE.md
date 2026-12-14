# Architecture and validation / 架構與驗證

## Program structure

Holodori-Auto is a Windows program with five features. `main.py` starts the shared window and dispatches feature processes. `holodori/` owns navigation, language, shortcuts, Windows process supervision and the shared UI. The game recognition, models, controls and diagnostics are in `components/`.

```text
main.py
holodori/               shared settings, window and process management
components/high_low/    High & Low
components/fishing/     Fishing
components/jump_rope/   Jump Rope
components/cooking/     Cooking
components/puka_puka/   Raft Chess
```

The program runs one feature at a time and embeds its Tk window as a Windows child window. During a switch it waits for the active feature to close and for its Windows Job to become empty before starting the next feature. The job's kill-on-close flag ends any remaining feature processes if the main program exits unexpectedly. This boundary also isolates libraries with the same Python module name and releases capture, input and GPU resources when leaving a feature.

The shared preferences file at `%LOCALAPPDATA%\HolodoriAuto\settings.json` stores `language`, `start_key` and `stop_key`. The first launch can adopt existing High & Low preferences. Defaults are Traditional Chinese, `F8` and `Insert`. Feature statistics, records, preferences and engine caches keep their existing storage locations. During shortcut capture the active feature suspends its shortcut listener. Modifier-only presses are ignored. In Tk events `0x20000` represents Alt and `0x8` is a lock-state bit.

The host records the embedded feature's starting window size and minimum size, then applies them when the first feature is ready. Later tab changes preserve manual resizing and maximization. While a feature loads or closes, the host keeps the last tab selection and opens it after the child process exits. The version in the lower-left corner opens the Holodori-Auto repository.

All five features capture the game client through continuous DXGI Desktop Duplication in `holodori/capture.py`. On Windows HDR displays, `holodori/hdr_capture.py` requests FP16 output duplication (`IDXGIOutput5::DuplicateOutput1`, falling back to BGRA8), queries the display SDR white level via `holodori/windows.py`, and runs a D3D11 GPU shader on the client crop to convert linear HDR back to sRGB SDR so recognition and diagnostic images match SDR displays with minimal overhead. The game must be in the foreground, with its full client area visible on one display. Jump Rope uses the primary display and keeps its own capture rate and missing-frame policy. Static menus can read the latest image repeatedly. Timing-sensitive decisions can require a new DXGI timestamp, for example to sample motion or verify a change after a click.

All six interface languages share `Segoe UI` (via Windows FontLink) from a single font and theme source in `holodori/tk_theme.py`. Runtime log entries use Traditional Chinese for Traditional/Simplified Chinese UI and English for all other languages.

Developer diagnostics across Fishing, Jump Rope, Cooking and Raft Chess share `holodori/diagnostic_io.py`. Each run stages files in a temporary `.staging-*` directory and packages a single verified ZIP capped at 25 MB (`25,000,000` bytes, matching GitHub Issue upload limits) under `%LOCALAPPDATA%\Holodori-Auto\diagnostics\<mode>\`. High-priority anomaly/final evidence is retained ahead of routine frames, text logs/JSON/CSV trim structurally without breaking syntax, worker shutdown is time-bounded, staging directories are removed on success, and up to 30 archives per mode are kept (matching only this app's archive names). Legacy per-feature diagnostic directories are never deleted or migrated.

## Source and models

Clone the main repository to get all five features. [Source origins](SOURCE-ORIGINS.json) records the commits that the feature source was imported from. [Maintenance](UPDATING.md) describes changes to the canonical source and how to find historical training or diagnostic references.

`components/cooking/models-manifest.json` pins the upstream `models.zip` and each checkpoint by size and SHA-256. The installer verifies the archive and the manifest's exact entries, rejects unsafe paths and links, and verifies every model in staging before installing missing files. To keep an existing conflicting model, move it to a backup location before running the installer again.

```powershell
python tools/fetch_models.py
python tools/fetch_models.py --archive C:\path\models.zip
python tools/fetch_models.py --check
```

## Build and accelerator layout

Use Windows x64 and Python 3.13. The README gives the setup for the standard build. After installing runtime and build requirements, reinstall `onnxruntime-directml==1.24.4` with `--force-reinstall --no-deps` to select the DirectML implementation because the OCR dependency also declares a CPU ONNX Runtime distribution.

```powershell
python tools/build_release.py --output dist/Holodori-Auto
```

The standard folder contains the executable, `_internal/`, feature resources and the cooking models. DirectML is the standard GPU backend. To build the optional NVIDIA component in a compatible build environment, install `requirements-nvidia.txt` and select a fresh output folder.

```powershell
python -m pip install -r requirements-nvidia.txt
python tools/build_tensorrt_component.py --output dist/nvidia/accelerators/tensorrt
python tools/build_tensorrt_component.py --output dist/nvidia/accelerators/tensorrt --verify
```

The builder verifies the component format, Python ABI, architecture, dependency versions and sizes of required files. The optional archive supplies `accelerators/tensorrt/` next to `Holodori-Auto.exe`. Jump Rope and Cooking share this component on supported NVIDIA hardware. They use different models and keep separate device-specific engine caches. Jump Rope requires a hardware GPU backend. Cooking can fall back to CPU.

## Verification

```powershell
python -m unittest discover -s tests -v
python tools/check_models_runtime.py --report work/source-model-runtime.json
python tools/smoke_test.py --report work/source-ui.json
python main.py --check-raft-search-only --report work/source-raft-search.json
python main.py --check-raft-vision-only --report work/source-raft-vision.json
python tools/verify_bundle.py dist/Holodori-Auto/Holodori-Auto.exe --report work/packaged-contents.json
python tools/check_models_runtime.py --executable dist/Holodori-Auto/Holodori-Auto.exe --report work/packaged-model-runtime.json
python tools/smoke_test.py --executable dist/Holodori-Auto/Holodori-Auto.exe --report work/packaged-ui.json
.\dist\Holodori-Auto\Holodori-Auto.exe --check-raft-search-only --report work/packaged-raft-search.json
.\dist\Holodori-Auto\Holodori-Auto.exe --check-raft-vision-only --report work/packaged-raft-vision.json
```

The Raft Chess search check verifies a forced win and the longest survival in a forced loss using fixed 4×4 positions. The vision check loads the bundled ONNX model and checks output for both board sizes with synthetic images. Both run offline without game input.

The UI checks cover all five features with temporary preferences and without game input. GitHub Actions retries a native Tk event-loop watchdog timeout in a fresh process. Assertions and exhausted retries fail the workflow. Run the GPU preflights on supported hardware. For example, `python main.py --check-jump-model-only --backend directml --report work/jump-directml.json` uses synthetic pixels without opening the game.

## 繁體中文

Holodori-Auto 的五個功能都在 `components/` 維護，共用 `main.py` 入口、導覽、語言、快捷鍵與 Windows 建置。程式一次使用一個功能程序。切換前等待既有功能和 Windows Job 內的程序關閉，以釋放畫面擷取、輸入及 GPU 資源。共用設定存於 `%LOCALAPPDATA%\HolodoriAuto\settings.json`，現有紀錄、功能設定與模型快取沿用原路徑。

程式啟動時依顯示器 DPI 和首個功能的預設大小配置視窗。切換功能時保留使用者手動調整的大小與最大化狀態。功能載入或關閉期間，程式會保留最後選取的分頁，等子程序結束後再開啟。點擊左下角的版本號可開啟 Holodori-Auto 倉庫。

五個功能都透過 `holodori/capture.py` 使用 DXGI 持續擷取遊戲客戶區。在 Windows HDR 顯示器上，`holodori/hdr_capture.py` 會透過 `IDXGIOutput5::DuplicateOutput1` 請求 FP16 輸出（不支援時回退 BGRA8），由 `holodori/windows.py` 查詢顯示器 SDR 白點倍率，並以 D3D11 GPU 著色器直接將客戶區裁切轉換回 sRGB SDR，確保辨識結果與診斷截圖在 HDR 下與 SDR 一致。遊戲須保持在前景，客戶區完整顯示於同一台螢幕。跳繩使用主螢幕，沿用自己的擷取頻率與缺幀判定。靜態選單可以重讀最新畫面，動作取樣或點擊後的確認則可要求更新的 DXGI 時間戳。

六種介面語言共用 `holodori/tk_theme.py` 的單一字體與主題定義（統一使用 `Segoe UI` 與系統 FontLink）。執行期日誌依介面語言輸出繁體中文（繁／簡中文介面）或英文（其餘語言）。

釣魚、跳繩、料理與浮台棋的開發者模式共用 `holodori/diagnostic_io.py`。每次執行在暫存 `.staging-*` 目錄收集資料，結束後於 `%LOCALAPPDATA%\Holodori-Auto\diagnostics\<mode>\` 產出單一已驗證、上限 25 MB（`25,000,000` 位元組）的 ZIP 檔，優先保留異常與結算截圖，必要時依完整行／結構截斷文字與 JSON，停止時具背景執行緒等待上限，並自動清理暫存目錄及按命名規則保留最新 30 份壓縮檔；舊版各模式診斷目錄不主動刪除或搬移。

標準版提供 DirectML。NVIDIA 使用者可另外安裝 TensorRT 元件到執行檔旁的 `accelerators/tensorrt/`。跳繩需要相容的硬體 GPU。料理可回退至 CPU。兩個功能共用加速元件，各自保留模型和快取。料理模型由 `tools/fetch_models.py` 下載並按大小、SHA-256 與 manifest 核對。

請用上方命令執行單元測試、模型預檢與五個功能的原始碼及可攜版介面檢查。測試會使用暫存設定，介面檢查不操作遊戲。`--check-raft-search-only` 使用固定的 4×4 盤面離線驗證強制勝法與必敗時能撐最久的走法。`--check-raft-vision-only` 載入內建 ONNX 模型，以合成畫面驗證兩種棋盤尺寸的輸出。來源提交與開發流程收錄於[來源紀錄](SOURCE-ORIGINS.json)及[維護文件](UPDATING.md)。
