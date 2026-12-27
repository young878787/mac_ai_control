# 0047 提示詞每個平台一份；Windows 截圖失敗不改傳整個桌面

- 狀態：採用（修改 [0002](0002-stable-prompt-prefix.md)、[0042](0042-single-route-chat-agent.md) 的「前綴逐字穩定」：改成每個平台一份，各自逐字穩定）
- 日期：2026-12-27
- 來源：[Windows 計畫](../plans/completed/2026-12-27-windows-port.md) §4.2、§4.4；使用者 2026-12-27 的決定

## 背景

原本的提示詞與工具描述寫著 macOS、Safari、Finder，在 Windows 上會讓模型填出不存在的 App。用字串組合或把平台寫進 user 訊息，會讓前綴不穩定，也會動到已經實測過的 macOS 版。

macOS 截不到指定的視窗時會改截整個主螢幕。截圖會送到雲端，這個退路等於把使用者沒要求的畫面傳出去。

## 決定

1. **每個平台一份字面常數**：Windows 版在 `llm/windows_prompts.py`，不用字串組合。macOS 版一個字都不動。一個程序只會用到其中一份，前綴照樣穩定。
2. **只差平台用語**：差異逐條列在 [prompt-spec.md](../guides/prompt-spec.md) §1.1，測試照表替換後逐字比對；工具名稱、參數、enum 完全相同，`validate_tool_call` 只有一套。
3. 模型填的 Windows 名稱（Notepad、File Explorer）在驗證時換成詞庫的標準名稱；詞庫沒有、開始功能表也沒有的照樣拒絕。
4. **Windows 只截使用者要的範圍**：說「這頁」只截瀏覽器視窗；說螢幕、畫面、截圖、桌面才截整個主螢幕；都沒說只截最前面的視窗。指定的視窗找不到、縮到最小、沒有回應、截出來全黑，都回 ❌ 並說原因，不改截螢幕，也不送任何圖片。
5. 單一視窗用 `PrintWindow`（`PW_RENDERFULLCONTENT`）：被擋住也截得到；Pillow 的單視窗截圖讀的是視窗 DC，硬體加速的瀏覽器容易全黑。
6. macOS 的截圖行為不變（包括退回整個主螢幕）。

## 影響

- 改 macOS 版提示詞時要同時改 Windows 版，否則測試不過。
- 平台用語本身長短不同，Windows 版會比 macOS 版多幾個字（工具描述 2268 → 2303 字、Agent 944 → 948 字、Chat 862 → 868 字），沒有多出規則；上限由測試鎖住。
- Windows 截圖只在假的視窗與畫面上驗證，實機（Chrome／Edge、多螢幕、不同縮放比例）尚未驗證。
