# 0043 作業系統操作經 osapi 選平台實作；App 清單改背景更新

- 狀態：採用（修改 [0006](0006-front-window-target.md)（前景的讀法依平台不同，對象順序不變）、[0026](0026-import-linter.md) 的 C4、C5（禁止碰平台層，刪掉 catalog 例外）、[0041](0041-dir-file-limit.md)（router 子套件由 10 個變 12 個））
- 日期：2026-12-27
- 來源：[Windows 計畫](../plans/completed/2026-12-27-windows-port.md) W1、W11、§4.1、§4.2；使用者 2026-12-27 的決定

## 背景

Windows 要有和 macOS 相同的功能，但路由、Chat、Agent 與守門不應該有兩份。原本 `exec`、`local_tools` 直接呼叫 `macos`，`macos/context.py` 又同時放前景讀取與純查表（網站、常用功能），熱路徑的 `fast_path` 因此依賴平台層；`catalog` 也直接跑 `mdfind`，在 `.importlinter` 留了 C4、C5 各一條例外。

## 決定

1. **`router/osapi/` 是作業系統操作的唯一入口**，`router/macos/`、`router/windows/` 是同名、同參數的實作，兩者互不依賴。C2 的順序是 `intent` > `osapi` > `macos`｜`windows` > `text`。
   - 用函式內的靜態 import 選實作，不用 `importlib`：import-linter 才看得到依賴，也不會預載另一個平台的套件。
   - 依 `config.WINDOWS` 在呼叫時選，不在載入時綁定：離線測試在哪個平台跑都固定測 macOS 實作，Windows 實作另外用假的系統 API 測，兩邊都能跑兩套。
   - 不一次搬完：每個階段只把那個階段用到的操作移進 `osapi`。現在全部搬完了，工具不再直接 import `macos`。
2. **共用的純邏輯移到 `text/context.py`**（`FrontContext`、網站、常用功能的查表與綁定判斷）；讀前景留在平台層。C4、C5 改成禁止 `osapi`、`macos`、`windows` 整個套件。
3. **App 的標準名稱兩個平台共用**（詞庫的 `name`）。Windows 的顯示名稱、執行檔、開始功能表名稱寫在詞庫的 `windows` 欄位，AUMID 與 HWND 只留在平台層。`"windows": null`（Safari、iTerm）表示 Windows 沒有，不偷換成別的 App；`platforms` 限定只在某個平台出現的 App（Microsoft Edge 只在 Windows，不改變 macOS 的別名與 STT 提示詞）。STT 提示詞每個平台一份。
4. **`catalog` 不碰作業系統**：掃描函式由 `pipeline` 注入。過期改在背景執行緒更新，更新期間與更新失敗都沿用上次成功的清單。Windows 掃開始功能表實測 0.4～0.8 秒，在指令執行緒上同步重掃會讓每分鐘第一句變慢。

## 影響

- 剛安裝的 App 要到清單過期後的**下一句**才查得到（原本是過期後的那一句）。
- Windows 的桌面與工作列視窗視為沒有前景：它們屬於 `explorer.exe`，對桌面送關閉視窗會跳出關機對話框。
