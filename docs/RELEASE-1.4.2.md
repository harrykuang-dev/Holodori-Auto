# Holodori-Auto v1.4.2

## 繁體中文

- **比大小**：大幅提升翻牌辨識準確率，修正翻牌瞬間容易讀錯點數導致誤判繼續或收手的問題。
- **比大小**：沒看清翻出的新牌時，穩健模式一般局改為安全收手，不再當作必勝繼續翻倍（原有每日上限與激進策略規則不變）。

下載 `Holodori-Auto-v1.4.2-windows.7z` 解壓後執行 `Holodori-Auto.exe`。選用的 TensorRT 元件可沿用舊版。

## English

- **High & Low**: Greatly improved flipped-card recognition, fixing misreads right after a card flips that caused wrong continue or cash-out decisions.
- **High & Low**: When a newly flipped card cannot be read clearly, the normal Conservative branch now cashes out safely instead of assuming a guaranteed win (existing daily-limit and Aggressive rules are unchanged).

Extract `Holodori-Auto-v1.4.2-windows.7z` and run `Holodori-Auto.exe`. The optional TensorRT add-on from earlier releases can be reused.
