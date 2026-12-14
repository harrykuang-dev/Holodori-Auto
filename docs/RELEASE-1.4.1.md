# Holodori-Auto v1.4.1

## 繁體中文

- **HDR 支援**：五個模式自動支援 Windows HDR 顯示器，辨識與診斷截圖皆與 SDR 螢幕一致。([Issue #29](https://github.com/harrykuang-dev/Holodori-Auto/issues/29))
- **比大小**：原「重設當日記錄」改為「校準當日記錄」，可填入目前累積硬幣並接續穩健與激進策略。
- **料理**：修正過場與洗牌期間可能卡住的問題，兩道菜過場改點中立區。
- **開發者模式**：降低對主程式的效能影響，診斷檔統一保存於 `%LOCALAPPDATA%\Holodori-Auto\diagnostics\<模式>\`，每次運行產出單一上限 25 MB 的 ZIP 並自動保留最新 30 份。
- **介面與日誌**：修正說明彈窗換行、保留目前分頁懸停外框，並將五個模式的執行日誌統一為繁體中文與英文。

下載 `Holodori-Auto-v1.4.1-windows.7z` 解壓後執行 `Holodori-Auto.exe`。選用的 TensorRT 元件可沿用舊版。

## English

- **HDR support**: All five modes automatically support Windows HDR displays, matching SDR recognition and diagnostic screenshots. ([Issue #29](https://github.com/harrykuang-dev/Holodori-Auto/issues/29))
- **High & Low**: Replaced **Reset daily record** with **Calibrate daily record** to enter current daily coins and continue both strategies.
- **Collect Cooking**: Fixed stalls around transitions and shuffles; between-dish transitions now click the neutral zone.
- **Developer mode**: Reduced runtime overhead; diagnostics save as a single `<= 25 MB` ZIP under `%LOCALAPPDATA%\Holodori-Auto\diagnostics\<mode>\`, keeping the latest 30 archives per mode.
- **UI & logs**: Fixed help dialog wrapping, preserved active tab borders on hover, and unified runtime logs across all five modes into Traditional Chinese and English.

Extract `Holodori-Auto-v1.4.1-windows.7z` and run `Holodori-Auto.exe`. The optional TensorRT add-on from earlier releases can be reused.
