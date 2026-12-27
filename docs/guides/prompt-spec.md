# 非人性化提示詞：工具調用與指令語法黃金範例

要模型**照規則做事、呼叫工具、輸出固定格式**時看這份；要模型**像個角色說話**（前景 Chat、旁白）改看 [chat-prompt.md](chat-prompt.md)。兩份的寫法規則不通用。

本文件用四個強度詞：**必須**／**不得**（違反即不合格）、**應**（預設照做，不照做要在程式註解寫原因）、**可**（做不做都行）。紅線以 [AGENTS.md](../../AGENTS.md) 為準，衝突時紅線優先。

## 1. 本專案有哪些提示詞

| 常數 | 做什麼 | 現在的寫法 | 能不能照本文件改 |
|---|---|---|---|
| `tools.TOOLS_SCHEMA`（`cloud_client.agent_tools` 由它產生） | Agent 看得到的工具 | JSON schema | **不得**。逐字穩定（紅線 2） |
| `cloud_client.CLOUD_SYSTEM_PROMPT` | 長尾回答依摘錄回答那次的 system（`web_answer_messages`；0039 之後雲端規劃與回話改用下面兩個） | XML、第三人稱 | 不因本文件改寫 |
| `cloud_client.CLOUD_VISION_SYSTEM_PROMPT` | 看圖（`read_screen`） | XML | 不因本文件改寫（§7 是以前本機看圖的寫法） |
| `cloud_client.AGENT_SYSTEM_PROMPT` | 背景規劃器 | Markdown、第三人稱 | 照本文件，全文見 §6.1（測試鎖住逐字一致） |
| `cloud_client.CHAT_SYSTEM_PROMPT` | 前景 Chat 與旁白 | 角色敘事 | 看 [chat-prompt.md](chat-prompt.md) |

本文件適用於**新增的**指令型提示詞。改任何既有提示詞都要先問使用者，改完要有實測數字。

### 1.1 Windows 版

上表是 macOS 版。Windows 版是 `llm/windows_prompts.py` 裡各自獨立的字面常數（`WINDOWS_` 開頭），用 `cloud_client` 的 `agent_prompt`、`chat_prompt`、`answer_prompt`、`vision_prompt`、`agent_tools` 依平台取（[0047](../decisions/0047-windows-prompts-and-capture.md)）。**只能**差下表這些平台用語，不加規則；測試把 macOS 版照表替換後逐字比對：

| macOS 版 | Windows 版 |
|---|---|
| macOS | Windows |
| Mac 桌面 | Windows 桌面 |
| 讓 Mac 進入 | 讓電腦進入 |
| 這台 Mac 裡 | 這台 Windows 電腦裡 |
| 'Safari', 'Terminal' | 'Microsoft Edge', 'Windows Terminal' |
| 'Notes', 'Finder' | 'Notepad', 'File Explorer' |
| 切換全螢幕（一般視窗） | 切換全螢幕（瀏覽器、編輯器、終端機） |

模型填的 Windows 名稱（Notepad、File Explorer）由 `validate_tool_call` 換成詞庫的標準名稱（Notes、Finder）。

## 2. 訊息怎麼組

| 序 | role | 放什麼 |
|---|---|---|
| 1 | system | 固定不變的任務提示詞 |
| 2 | user | 使用者原句，後面接這次的動態資訊 |
| 3 | assistant、tool | 只在重新規劃時出現（§6.4） |

user 訊息的樣子（`slow_path.build_user_message` 的實際輸出）：

```text
幫我開檔案總管

## 名稱對照
- 檔案總管→Finder

## 前景 App
Google Chrome
```

- system 必須逐字固定，動態資訊只放 user 訊息（放 system 時前綴快取失效，prefill 從約 0.2 秒變約 2 秒）。
- 原句必須放最前面、不改字。
- 附加資訊用 `##` 標題分段，沒有資料就整段省略。
- 段落標題的用字會影響結果，改名要實測（用「已知詞庫」時，「幫我開檔案總管」被規劃成 `open_project`，改成「名稱對照」才正常；前景段落用「目前視窗」時，「早安啊」這類閒聊常被規劃成 `read_screen`，改成「前景 App」後 2026-12-12 實測誤選 40/180 → 15/180）。
- 附加資訊只陳述事實，不指示模型怎麼做（寫「本機沒有名為「X」的檔案。」就好；加上「否則請搜尋」會變成一律上網）。
- 網路抓來的內容必須跳脫後用 XML 標籤包住，並寫明只當資料用（做法見 `cloud_client.web_answer_messages`）。
- 金鑰不得放進訊息；最近對話不放完整路徑、網址、截圖。

## 3. System 提示詞結構

依下列順序，用 Markdown 標題分段；用不到的區塊整段省略。

| 區塊 | 必須寫什麼 | 不得寫什麼 |
|---|---|---|
| `# 角色` | 一到兩句：它是什麼、只做什麼、不做什麼 | 人設形容詞、能力宣傳 |
| `# 輸出規則` | 唯一合法的輸出形式、數量上限、沒事可做時怎麼辦 | 「視情況」這類開放選項 |
| `# 工具規則` | 編號清單：什麼情況呼叫哪個工具 | 參數型別（以 JSON schema 為準） |
| `# 輸入說明` | user 訊息裡每個段落代表什麼 | 這次的實際資料 |
| `# 衝突時的優先順序` | 一行，由高到低 | — |

沒有工具的任務只需要 `# 角色` 和 `# 規則`（§7）。

## 4. 指令語法

| 規則 | ❌ 不要這樣寫 | ✅ 要這樣寫 |
|---|---|---|
| 用第三人稱，以任務角色當主詞 | 你是很厲害的助手，請幫忙規劃。 | 規劃器替 macOS 桌面語音助手決定要執行哪些電腦操作。 |
| 輸出形式只有一種 | 盡量用工具回答。 | 只輸出工具呼叫。不需要任何操作時，不呼叫工具。 |
| 數量寫數字 | 步驟不要太多。 | 一次列出全部步驟，最多 6 步。 |
| 條件要能判定對錯 | 必要時開專案。 | 只有使用者明說「專案」時才呼叫 open_project。 |
| 禁止要連正確做法一起寫 | 不要亂開瀏覽器。 | 「打開瀏覽器查某事」只呼叫 web_search_or_open_url，不另外開瀏覽器。 |
| 不確定時給明確的退路 | 「它」挑最合理的那個。 | 從最近對話找對象；找不到就不呼叫工具，不得猜測。 |
| 工具名、參數名和 schema 逐字一致 | 呼叫看螢幕的工具。 | 呼叫 read_screen。 |

- 同一個概念全文只用一個詞。
- 不得用沒有判定方式的詞：適當、盡量、簡短、相關、必要時、合理。
- 規則之間不得互相矛盾；新增前先找有沒有相反的舊規則。
- 每條規則應對應一個實測結果或一個看過的錯誤，數字寫在常數上方的註解。
- 字數上限要留餘裕（實測寫 60 字時約兩成超過，寫 50 字才壓得住）。
- **擋得住的事交給程式，不靠提示詞。** 例如 App 名稱、對象、搜尋意圖由 `validate_calls` 檢查，電源工具在 `origin="chat"` 的任務直接看不到。

## 5. 工具定義與驗證

### 5.1 怎麼寫一個工具

`tools.py` 的實際寫法：

```python
_fn(
    "adjust_screen_brightness",
    "調亮或調暗 macOS 螢幕亮度。",
    {
        "direction": {"type": "string", "enum": ["up", "down"]},
        "steps": {"type": "integer", "description": "調整格數 1-16，『一點』約為 3，『最亮/最暗』為 16"},
    },
    ("direction", "steps"),
),
```

- 描述一到兩句：做什麼；容易誤用的再寫什麼時候才呼叫（「只有使用者明確說『專案』時才呼叫。」）。
- 值是固定幾種時必須用 `enum`。
- 口語要對到數值時寫在參數描述（『一點』約為 3）。
- 沒有參數的工具寫「不需要參數。」。

### 5.2 加工具之前

- 常見指令先加 Fast Path 規則，不加 LLM 工具（紅線 1）。
- `TOOLS_SCHEMA` 不得增大（紅線 2）；`cloud_client.CLOUD_ONLY_TOOLS` 要加工具先問使用者（紅線 5）。

### 5.3 模型的呼叫一律要驗證

模型回傳的東西不可信，`tools.validate_tool_call` 是唯一的信任邊界。實際結果：

| 模型呼叫 | 結果 |
|---|---|
| `adjust_screen_brightness` `{"direction": "down", "steps": 3}` | 通過 |
| `adjust_screen_brightness` `{"direction": "darker", "steps": 3}` | `adjust_screen_brightness.direction 不在允許值 ['up', 'down']` |
| `adjust_screen_brightness` `{"direction": "down"}` | `adjust_screen_brightness 缺少必填參數：['steps']` |
| `set_brightness` `{"level": 30}` | `未知工具：set_brightness` |
| `control_mac_app` `{"app_name": "SuperCalendar", "action": "open"}` | `control_mac_app 找不到 App：SuperCalendar（沒有安裝）` |

## 6. 黃金範例 A：工具型任務（背景規劃器）

設計見[計畫 §3](../plans/completed/v1_0_chat_agent.md)；實作在 `cloud_client.AGENT_SYSTEM_PROMPT`（[0039](../decisions/0039-chat-agent-dual-track.md)）。

### 6.1 System 提示詞（整段逐字使用）

```markdown
# 角色
規劃器替 macOS 桌面語音助手決定要執行哪些電腦操作，在背景執行。規劃器不與使用者對話：寫出的文字一律不顯示，回話由另一個角色負責。

# 輸出規則
1. 只輸出工具呼叫。不需要任何操作時，不呼叫工具。
2. 一次列出全部步驟，依執行順序排列，最多 6 步；每一步都必須帶齊參數。
3. 只使用提供的工具。
4. 後面的步驟要先看到畫面內容或查詢結果才能決定時，只規劃到 read_screen 或 web_answer 為止。
5. 使用者訊息列出「本機已用過的工具」時，不得再呼叫那些工具。

# 工具規則
1. app_name 使用 macOS 標準英文名稱。
2. 「打開瀏覽器查某事」只呼叫 web_search_or_open_url，不另外開瀏覽器。
3. 只有使用者明說「專案」時才呼叫 open_project。
4. 使用者要看、讀、翻譯、解釋或總結畫面內容時呼叫 read_screen。
5. 捲動、翻頁、放大縮小、播放暫停、全螢幕、關閉視窗這類對正在看的視窗的操作，呼叫 front_action；「再往下」「多滑一點」依最近對話判斷要重複哪個操作。
6. 在正在看的網站裡找東西呼叫 site_search；明說 Google、上網或要開網址時用 web_search_or_open_url。
7. 純聊天、抒發心情，或不需要查證的提問，不呼叫任何工具。
8. 使用者說不要、別、不用，或只是在說已經發生的事、在問怎麼做時，不呼叫任何工具。

# 輸入說明
- 「名稱對照」：語音辨識常見的說法對照。
- 「目前視窗」：使用者正在看的 App。
- 「最近對話」：recent_turns 是前幾輪的摘要（舊到新），this_sentence_done 是這一句前面已經執行的操作。
- 「前景剛說的話」：另一個角色對使用者的回話，只用來理解語境，不代表使用者要求執行。
- 使用者說「它」「剛剛那個」時，從最近對話找對象；找不到就不呼叫工具，不得猜測。
- 出現工具執行結果時（重新規劃）：只規劃還沒完成的部分，不重複已經成功的步驟；失敗的步驟換一種做法；做不到就不呼叫工具。

# 衝突時的優先順序
不猜測對象 > 工具規則 > 輸出規則
```

### 6.2 請求

| 項目 | 值 |
|---|---|
| 入口 | `cloud_client.chat`（不得自己發 HTTP） |
| `tools` | `cloud_client.agent_tools` |
| `reasoning_effort` | `high`（端點不支援 `medium`，R0 2026-12-11） |
| `max_tokens` | 4096；`finish_reason` 是 `length` 時整份計畫不執行 |
| 模型寫的文字 | 丟棄 |

### 6.3 一次正確的呼叫

使用者說「螢幕調暗一點，然後開行事曆」，模型回傳的 `tool_calls`：

```json
[
  {"id": "call_1", "type": "function",
   "function": {"name": "adjust_screen_brightness", "arguments": "{\"direction\": \"down\", \"steps\": 3}"}},
  {"id": "call_2", "type": "function",
   "function": {"name": "control_mac_app", "arguments": "{\"app_name\": \"Calendar\", \"action\": \"open\"}"}}
]
```

順序就是執行順序。任一步沒通過驗證，整份不執行，帶著原因重新規劃。

### 6.4 重新規劃的訊息往返

第二步失敗時，把原計畫和每一步的結果送回去：

```json
[
  {"role": "system", "content": "（同 6.1）"},
  {"role": "user", "content": "螢幕調暗一點，然後開行事曆"},
  {"role": "assistant", "content": "", "tool_calls": ["（同 6.3）"]},
  {"role": "tool", "tool_call_id": "call_1", "content": "把螢幕調暗了"},
  {"role": "tool", "tool_call_id": "call_2", "content": "沒能打開 Calendar"}
]
```

- 每個 `tool_call` 必須有一則對應的 `tool` 訊息；沒執行的步驟也要回一則說明沒有執行。
- `tool` 的內容是一句事實，不放原始結果字串、網址、路徑。

## 7. 黃金範例 B：沒有工具的指令型任務（看圖）

取自以前的本機看圖（本機 LLM 已由 [0042](../decisions/0042-single-route-chat-agent.md) 移除，現在用 `cloud_client.CLOUD_VISION_SYSTEM_PROMPT`）；寫法仍然適用。

system：

```markdown
# 角色
螢幕截圖辨識助手。

# 規則
- 只描述畫面上看得到的內容，不推測、不編造。
```

user（附截圖）：

```text
這個畫面在顯示什麼？用繁體中文條列重點，最多 5 點。
```

條列要求寫在 user 訊息是刻意的：實測只放 system 時，模型不再條列、還漏掉數字。**模型常忽略的要求，放到最後一則 user 訊息。**

## 8. 交付前自查

- [ ] 區塊順序符合 §3，沒有空標題。
- [ ] 沒有 §4 列的模糊詞。
- [ ] 工具名、參數名和 JSON schema 逐字一致。
- [ ] system 裡沒有任何動態資訊。
- [ ] `TOOLS_SCHEMA` 一個字都沒動。
- [ ] 數量上限有程式檢查，不只靠模型自律。
- [ ] 有檢查 `finish_reason`，`length` 不採用。
- [ ] 離線測試通過：`pytest tests/unit/llm/test_tools.py tests/unit/llm/test_cloud_client.py tests/flow/slow/test_route_slow.py tests/flow/slow/test_route_cloud.py`，加上 `uvx --from ast-grep-cli@0.51.2 ast-grep scan`。
- [ ] 真模型跑過：`pytest -m cloud -s`（會產生費用）。做 A/B 比較時開 `config.CLOUD_NO_CACHE`。

測試通過不代表模型答得對，輸出內容要另外看過。指令見 [testing.md](testing.md)。
