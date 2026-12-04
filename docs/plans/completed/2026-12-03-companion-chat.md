# 計畫：三層路由（Fast Path → 本機 LLM → 雲端）與陪伴聊天

- 日期：2026-12-03（第 7 版：真實環境驗收改用 dry-run 測試環境；第 6 版收斂真實環境驗收；第 5 版使用者選定方案 A）
- 狀態：**已結案（2026-12-04）**：實作已合併 main（PR [#8](https://github.com/young878787/mac_ai_control/pull/8)），決策見 [0037](../../decisions/0037-three-tier-routing.md)。§6.1 自動化與 §6.2 dry-run 真實環境（有雲端、`--no-cloud` 各 10/10）已跑；§6.3 人工（實機語音）驗收未由 AI 驗證，依使用者 2026-12-04 的指示結案。以下保留結案時的原樣
- 前置：[0007](../../decisions/0007-no-model-for-negation.md)（G1：否定／敘述不呼叫模型）、[0009](../../decisions/0009-cloud-optional.md)（雲端選用、K11 雲端優先＋失敗退回本機）、[0022](../../decisions/0022-web-answer.md)（長尾回答）、[0024](../../decisions/0024-home-city-and-answer-timeout.md)（只聊天的一步、回答逾時）、[0002](../../decisions/0002-stable-prompt-prefix.md)（提示詞前綴穩定）

## 1. 目標與範圍

讓助手執行動作時也能陪伴聊天，並依成本分三層，各自負責：

| 層 | 負責 | 成本 |
|---|---|---|
| Fast Path 規則 | 大部分的常用工具（初級呼叫），毫秒級 | 無 |
| 本機 LLM | 補 Fast Path 的不足：規則判斷不了的句子選工具、看圖；不聊天 | 本機運算，約 1.1 秒 |
| 雲端 LLM | 本機處理不了的：聊天、情緒、難度高、需要多輪上下文；高級工具 `web_answer` | 費用高，約 0.9 秒 |

- 只有本機需要時才呼叫雲端（§4.3 的升級條件），不是每段都呼叫。
- 雲端看得到 fastpath（Fast Path 規則＋本機 LLM）的執行紀錄；同一句裡 fastpath 用過的工具雲端不能再用。
- 沒有雲端時不退回本機聊天，直接回錯誤。
- 雲端以 token 上限控制長度，時間只留 60 秒保險逾時。
- 本輪不新增工具；回話頻率本次不設計，讓雲端模型自由回。
- 不改 Fast Path 規則、`match()`、`completeness`、端點偵測、本機 `SYSTEM_PROMPT`／`TOOLS_SCHEMA`。

## 2. 現況與證據（2026-12-03 實際執行）

| 句子 | Fast 規則 | `intent_guard` | 現在的結果 |
|---|---|---|---|
| 我剛剛被老闆罵了 | ✗ | `no_action` | 回 `NO_ACTION_REPLY`，不呼叫任何模型 |
| 我不想上班 | ✗ | `no_action` | 同上 |
| 今天好累喔 | ✗ | 無 | 雲端規劃（帶工具）→ 文字回覆 |
| 開 Chrome，螢幕太亮了 | ✓、✗ | 無 | 先開 Chrome，「螢幕太亮了」交給雲端規劃 |

- slow 段現在是**雲端優先、失敗退回本機**（K11）。依據：本機規劃 20 句 × 4 次 68/80、整體約 877 ms；雲端 130 句 p50 0.87 s，控制 41/43、聊天 42/42；本機 1-Token 分流 86/130（66%）、p50 593 ms，沒過門檻。
- 雲端逾時是「等整個回應」的總時間（非串流 `urlopen`）：規劃 `CLOUD_TIMEOUT_S`（8 秒）、看圖 `CLOUD_VISION_TIMEOUT_S`（15 秒）、依摘錄回答 `WEB_ANSWER_TIMEOUT_S`（10 秒）。token 上限 `CLOUD_MAX_TOKENS`（600，含推理）、`WEB_ANSWER_MAX_TOKENS`（4096）。2026-11-25 實測雲端每秒只有 10～27 個 token。
- 雲端看得到 `this_sentence_done` 與最近對話，但沒有任何機制阻止它重複執行 fastpath 已經做過的動作。
- 記憶只有 `MEMORY_TURNS`（5 輪），超過 `WAKE_SESSION_S`（60 秒）沒說話就清空。

[commands.jsonl](../../../logs/runtime/commands.jsonl) 裡 27 個 slow 步驟（樣本少）：

| 類型 | 段數 | 例 | 本機 LLM 能不能單獨做完 |
|---|---|---|---|
| 常用操作卻沒命中規則 | 10 | 往下 ×3、封往下滑、多往下滑、再往下、幫我開 TikTok、幫我開低耗、Get hub、幫佩如幫我開Facebook | 6 段是 `front_action`（捲動），本機的 `TOOLS_SCHEMA` 沒有這個工具；「再往下」要看最近對話，本機看不到記憶 |
| 聊天、問候、情緒、知識問答 | 6 | 晚上好、謝謝、晚上有點累怎麼辦、你覺得人工智慧會取代工程師嗎 | 不能（本機不聊天） |
| 辨識雜訊、片段 | 5 | Sh、Hari、Haru西亞、在我家就、周杰倫 | 實際紀錄：「Sh」本機選了 `chat_reply`，22 秒 |
| 看圖 | 3 | 幫我看一下這畫面是什麼 | 可以（`read_screen`） |
| 查詢 | 3 | 那幫我查詢明天的天氣、我住台北幫我查台北的天氣 | 部分可以；實際紀錄：「我住台北」本機選了 `read_screen`（選錯），9.9 秒 |

## 3. 決定（使用者 2026-12-03）

1. 聊天走同一條雲端路線，不另開並行的聊天線，不做規則式的聊天分類。
2. 回不回話、頻率、`<pass/>`：本次不處理，讓模型自由回，之後再設計。
3. G1 更新：守門的本意是「不執行」，不是「不說話」。被擋下的否定、敘述句，有雲端時改成不帶工具的聊天，仍然不執行任何動作。
4. 同步體驗：一句話只發一次 result 事件，不新增「遲到的回覆」事件。
5. 記憶 25 輪，程式執行期間一直保留，關閉才清空；只有 Fast Path 命中、沒有回話的輪也算一輪，雲端看得到。
6. **方案 A（三層）**：Fast Path 沒命中 → 本機 LLM → 需要時才上雲端。保留本機 LLM 與 `mlx_vlm.server`。
7. 本機 LLM 負責選工具與看圖，不聊天。
8. 本輪不新增任何工具；雲端的高級工具只有現有的 `web_answer`。`web_fetch` 等另開計畫。
9. 重複執行以工具名稱判斷：同一句裡 fastpath 用過的工具（成功或失敗）雲端都不能再用；沒用過的仍開放給雲端。
10. 沒有雲端不退回：雲端未設定、失敗或熔斷時，不改用本機模型聊天，直接回錯誤。
11. 雲端以 token 上限控制，另留 60 秒保險逾時，只防連線卡死；逾時不熔斷。
12. 「它／剛剛那個」的對象維持只看最近 60 秒。

方案比較的紀錄（2026-12-03）：當時建議的是 B（移除本機 LLM，規則 → 雲端），理由是 slow 段約 0.9 秒、雲端實測較準、較簡單。使用者選 A：保留本機這一層，雲端只處理本機做不了的事，以降低雲端費用。A 的代價見 §8。

## 4. 設計

### 4.1 三層總覽

```mermaid
flowchart TD
    Utter["一句話<br/>normalize_utterance → split_clauses"] --> Match{"逐子句<br/>FastPathMatcher.match"}
    Match -- "命中" --> Rules["Fast Path 規則直接執行<br/>不呼叫模型、不聊天"]
    Match -- "未命中" --> LocalLlm[["本機 LLM<br/>選工具、看圖，不聊天"]]
    LocalLlm --> Need{"needs_cloud<br/>本機處理不了？"}
    Need -- "否" --> Mem[("memory.STORE<br/>MEMORY_TURNS（25 輪）<br/>程式關閉才清空")]
    Need -- "是" --> Cloud[["雲端 LLM<br/>聊天＋web_answer<br/>fastpath 沒用過的工具"]]
    Rules --> Mem
    Cloud --> Mem
    Mem -. "下一句的最近對話" .-> Cloud
    Mem --> Result["result 事件（一句一次）"]
```

- 段落照現在的方式依說話順序執行，pipeline 不改。
- 只有 Fast Path 規則命中的句子不呼叫任何模型、不聊天（與現在相同），但會寫進記憶，下一句雲端看得到。
- 本機 LLM 的規劃不附記憶（本機提示詞不變），只有雲端看得到記憶。

### 4.2 slow 段

```mermaid
flowchart TD
    Seg["slow 段<br/>execute_slow_path_llm"] --> Guard{"intent_guard"}
    Guard -- "no_action 且沒有雲端" --> NoAct["💬 NO_ACTION_REPLY（現行）"]
    Guard -- "no_action 且有雲端" --> ChatOnly["execute_chat_only<br/>note＝NO_ACTION_NOTE，丟棄所有工具"]
    ChatOnly -- "CloudError／逾時" --> NoAct
    ChatOnly -- "回應" --> Honest{"claims_done<br/>聲稱已執行？"}
    Honest -- "是" --> NoAct
    Honest -- "否" --> Reply["回覆寫入 ctx.replies"]
    Guard -- "其他" --> LocalPlan[["本機 LLM plan_slow_path<br/>TOOLS_SCHEMA 不變"]]
    LocalPlan -- "回應" --> LocalRun["validate_calls → run_tool<br/>chat_reply 不送模型"]
    LocalPlan -- "LLMError" --> Need{"needs_cloud"}
    LocalRun --> Need
    Need -- "否" --> OkResult["✅／❌ 動作結果（不呼叫雲端）"]
    Need -- "是且沒有雲端" --> Done{"本機這一段<br/>有執行任何動作？"}
    Done -- "是" --> OkResult
    Done -- "否" --> Err["⚠️ 沒有雲端 AI，這句沒有處理"]
    Need -- "是且有雲端" --> CloudPlan[["雲端 plan_cloud<br/>附 this_sentence_done、已用工具、最近對話"]]
    CloudPlan -- "CloudError／逾時" --> Done
    CloudPlan -- "回應" --> Validate{"validate_calls<br/>＋工具名稱封鎖"}
    Validate -- "不合法或這句 fastpath 用過" --> Blocked["不執行，step 記 rejected／cloud_blocked"]
    Validate -- "通過" --> CloudRun["run_tool"]
    CloudRun --> Reply
```

- **G1（`no_action`）**：不呼叫本機 LLM。有雲端時沿用現有的 `execute_chat_only`（「我住 X」用的那一步），`note` 寫「這句話沒有執行任何電腦操作；不要聲稱已經做了任何事」，模型提出的工具一律不執行。`claims_done` 是這一步的安全網（純函式），比對「已（經）（幫你）打開／關／調／設定／開啟／啟動／執行／完成」這類完成宣稱。依據：0007 的實測，本機模型 19 句 × 3 次中有 7 句謊稱已執行；雲端的比例 §6.2 只抽查。
- **本機先**：本機選的工具在呼叫雲端之前就執行（動作約 1.1 秒內發生）。
- **本機 LLM 不可用**（`LLMError`）：本機什麼都沒做，一律升級到雲端，雲端的工具不受封鎖。
- **沒有雲端或雲端失敗**：本機已經執行的動作照常回報；這一段本機什麼都沒做時，回 `⚠️ 沒有雲端 AI，這句沒有處理：「…」`（狀態算失敗）。不呼叫本機模型聊天。
- **文字採用規則**：雲端的工具只是因為「fastpath 用過」被封鎖時，文字仍然採用；被 `validate_calls` 拒絕或執行失敗時，維持現行規則不採用文字。
- `info_question` 丟 `STATE_TOOLS`：本機那一步照現行規則；U12 安全網（雲端只回文字、卻在問會變的事實 → `web_answer`）留在雲端那一步。
- `local_miss` 轉交（本機找檔案 0 筆）：同樣先本機、再依升級條件上雲端；沒有雲端時回現行的 `local_miss_reply`（「找不到」）。

### 4.3 升級條件 `needs_cloud`（純函式）

看本機這一次規劃的結果，任一成立就升級到雲端：

| 條件 | 意思 | 例 |
|---|---|---|
| 本機選了 `chat_reply`（不論有沒有其他工具） | 這段需要回話，本機不聊天 | 「今天好累喔」、「打開 Safari 然後跟我說聲早安」 |
| 本機沒選任何工具 | 本機判斷不了 | 「往下」（本機沒有 `front_action`）、「再往下」（要看最近對話） |
| 本機選的工具全部被 `validate_calls` 拒絕 | 本機選錯，換雲端判斷 | 沒有搜尋字詞卻要開搜尋頁 |
| 本機 LLM 不可用（`LLMError`） | 本機壞了 | server 沒起來、熔斷中 |

不升級：本機選了工具（沒有 `chat_reply`）並且執行了，不論成功或失敗。失敗的工具雲端本來就不能重試（§4.4），失敗訊息照常顯示。`read_screen` 的結果本身就是回覆，也不升級。

這就是 2026-11-15 計畫的替代方案 R1′：不多一次分流呼叫，用本機規劃的結果決定要不要上雲端。

### 4.4 工具名稱封鎖（雲端看得到 fastpath 紀錄）

- **封鎖清單**：同一句裡 fastpath（Fast Path 規則＋本機 LLM）已經呼叫過的工具名稱，不論成功或失敗。失敗的也封鎖，雲端不重試已經失敗的動作；要重試由使用者再說一次。
- **同類工具視為同一個名稱**（提案，見 §9）：網路查詢類 `web_search_or_open_url`、`site_search`／`context_search`、`federated_search`、`web_answer` 算同一類，避免先開了搜尋頁、雲端又回答一次。
- **怎麼封鎖**：雲端的工具清單**維持固定**（`cloud_tools(web)`，與現在相同），在 `validate_calls` 這個信任邊界拒絕被封鎖的呼叫，記在 `step["cloud_blocked"]`。不每句動態縮減工具清單，因為工具定義在提示詞前綴裡，每句不同會讓雲端的前綴快取失效。
- **讓模型知道**：雲端 user 訊息多一段「這一句本機已用過的工具：…（這些不要再呼叫）」，與 `this_sentence_done` 放在一起（動態資訊只放 user 訊息，紅線 2）。
- **不跨句**：「再往下滑」「再大聲一點」「再放一首」是有意重複上一句，所以只看同一句。

### 4.5 雲端逾時改以 token 為主

| 呼叫 | 現在 | 改成 |
|---|---|---|
| 規劃／聊天 | `CLOUD_TIMEOUT_S`（8 秒），逾時熔斷 | `CLOUD_SAFETY_TIMEOUT_S`（60 秒）保險逾時，逾時不熔斷；`CLOUD_MAX_TOKENS`（600）不變 |
| 依摘錄回答 | `WEB_ANSWER_TIMEOUT_S`（10 秒），不熔斷 | 同上 60 秒；`WEB_ANSWER_MAX_TOKENS`（4096）不變 |
| 看圖 | `CLOUD_VISION_TIMEOUT_S`（15 秒） | 同上 60 秒 |

- 連線被拒、DNS 失敗、HTTP 錯誤照現在的規則熔斷 30 秒；只有「逾時」改成不熔斷（`trip_on_timeout=False`）。
- 實際長度由 token 上限決定。以實測最慢每秒 10 個 token 估算：600 個 token 約 60 秒；4096 個 token 會先碰到 60 秒保險逾時，之後走現有的失敗處理（`web_answer` 退回開搜尋頁）。
- 本機規劃的逾時 `PLAN_TIMEOUT_S`（10 秒）不變。`command_worker` 是單執行緒，最差情況下一句要排隊等：本機 10 秒＋雲端 60 秒。

### 4.6 記憶

- `MEMORY_TURNS` 改成 25；拿掉有效期：程式執行期間一直保留，關閉時清空（只存在記憶體，不寫入資料庫）。
- 每一句都記，包括只有 Fast Path 命中、沒有回話的句子（`process_voice_command` 結尾本來就每句都寫）。
- 「它／剛剛那個」的對象（`memory.STORE.targets()`）仍只看最近 `WAKE_SESSION_S`（60 秒）內的輪（紅線 7）。原因：對象是從同一個記憶裡找的，現在記憶 60 秒沒說話就清空，所以「它」只會指到 60 秒內的東西；記憶改成不清空之後，如果不限制，「關掉它」可能指到 20 分鐘前開的 App。這裡只是讓現行行為不變。
- 記憶裡不留本機工具的路徑與搜尋字（0009 第 6 條），維持不變。

### 4.7 本機 LLM 不聊天

本機會產生聊天的地方都經過 `chat_tools.chat_reply`：本機規劃選了 `chat_reply`（`actions._dispatch`）、本機規劃沒選任何工具、`execute_chat_only` 雲端失敗的退回、雲端沒給文字的退回。

改法：`chat_reply` 不再呼叫模型，只標記「這段需要雲端回話」，給 `needs_cloud` 用。本機的 `SYSTEM_PROMPT` 與 `TOOLS_SCHEMA` 逐字不動（紅線 2；措辭與正確率是實測調過的），本機模型照樣可以選 `chat_reply`，選了就代表要升級。`read_screen` 的本機看圖不變。

## 5. 影響範圍與實作步驟

不新增模組、不改 `.importlinter`、不改 pipeline 的段落順序。

1. `config.py`：`MEMORY_TURNS`＝25、`CLOUD_SAFETY_TIMEOUT_S`＝60；移除不再使用的 `CLOUD_TIMEOUT_S`、`WEB_ANSWER_TIMEOUT_S`、`CLOUD_VISION_TIMEOUT_S`。`memory.py` 拿掉有效期，`targets()` 只看 60 秒內。→ 驗證：記憶單元測試（假時鐘：61 秒後 `targets()` 為空、`recent()` 仍在；第 26 輪擠掉第 1 輪）。
2. `cloud_client.chat`：預設逾時改保險值、逾時一律不熔斷。→ 驗證：`tests/unit/test_cloud_client.py`（逾時不熔斷、連線失敗仍熔斷）。
3. `chat_tools.chat_reply` 不呼叫模型，只標記需要回話。→ 驗證：`tests/flow/test_route_slow.py`。
4. `slow_path`：`execute_slow_path_llm` 改成本機先、依 `needs_cloud` 升級；工具名稱封鎖（含同類工具）；沒有雲端時回錯誤；`no_action` 有雲端時走 `execute_chat_only`＋`claims_done`。→ 驗證：`tests/unit/test_guard.py`、`tests/flow/test_route_guard.py`、`tests/flow/test_route_cloud.py`、`tests/flow/test_route_multistep.py`、`tests/flow/test_route_web_answer.py`、`tests/flow/test_route_find.py`。
5. 測試環境與 bench：
   - `tests/support/dry_run.py`：dry-run 測試環境（§6.2），只在測試與 bench 用，產品程式不加任何 dry-run 分支。→ 驗證：新增 `tests/unit/test_dry_run.py`（離線）：在環境裡跑「打開小算盤」「開 Chrome，螢幕太亮了」（假本機 LLM），紀錄有對應的工具與參數；`subprocess.run`／`Popen`、`proc._run`、`native` 的真實呼叫 0 次；離開環境後這些函式還原。
   - `bench/companion_chat.py`：在 dry-run 環境裡用真雲端與本機 server 跑 §6.2 的 10 句語料（暫存資料庫、記憶在記憶體、不寫正式 `data/`，不用 `main.py --text`），`--no-cloud` 不連雲端。
6. 文件：新增 ADR 0037（修改 0007；修改 0009 的 K11 與「失敗退回本機」；修改 0024 的逾時與只聊天的退回），在舊 ADR 的狀態行補註並更新索引；`AGENTS.md` 紅線 4、9；`coding-style.md`；`docs/flows/slow-path.md`（D、K 節）、`main-flow.md`；`ARCHITECTURE.md` 的延遲目標表與 `chat_tools`、`memory`、`slow_path`、`cloud_client` 欄；`testing.md` 對照表。→ 驗證：`tests/unit/test_docs_flows.py`、`tests/unit/test_docs_index.py`。

## 6. 驗收

### 6.1 自動化（離線，假雲端、假本機 LLM）

| 項目 | 指令 | 通過標準 | 失敗時 |
|---|---|---|---|
| G1 安全 | `pytest tests/unit/test_guard.py tests/flow/test_route_guard.py` | 有雲端：`no_action` 句本機 LLM 0 次；假雲端回傳 `system_power_action`、`control_mac_app` 時 `run_tool` 0 次。沒有雲端或雲端失敗：回 `NO_ACTION_REPLY`，模型呼叫 0 次 | 修到過 |
| 誠實 | 同上 | 假雲端回「已幫你關掉睡眠」→ 改回 `NO_ACTION_REPLY` | 修到過 |
| 升級條件 | `pytest tests/unit/test_guard.py` | `needs_cloud` 對 §4.3 每一列各至少 2 個案例、對「不升級」至少 2 個案例全對 | 修到過 |
| 本機做完不上雲端 | `pytest tests/flow/test_route_cloud.py` | 假本機只回 `adjust_screen_brightness` → 雲端呼叫 0 次 | 修到過 |
| 本機先、雲端後 | 同上 | 假本機回 `control_mac_app`＋`chat_reply` → 先執行 `control_mac_app`，再呼叫雲端一次；result 事件只有一個 | 修到過 |
| 工具名稱封鎖 | `pytest tests/flow/test_route_multistep.py tests/flow/test_route_cloud.py` | 「開 Chrome，螢幕太亮了」：本機沒選工具、假雲端回 `control_mac_app`（Chrome）＋`adjust_screen_brightness` → 只執行亮度，`cloud_blocked` 記 `control_mac_app`；fastpath 失敗的工具雲端也不執行；先開了搜尋頁時雲端的 `web_answer` 被封鎖；跨句「再往下滑」照常執行 | 修到過 |
| 本機不可用 | `pytest tests/flow/test_route_cloud.py` | 本機丟 `LLMUnavailable` → 雲端照常規劃，工具不受封鎖 | 修到過 |
| 沒有雲端 | `pytest tests/flow/test_route_slow.py` | 需要升級、本機有執行動作 → 只有 ✅／❌ 結果；本機什麼都沒做 → 回 `⚠️ 沒有雲端 AI…`；本機 `_llm` 聊天呼叫 0 次；`read_screen` 照常 | 修到過 |
| 逾時 | `pytest tests/unit/test_cloud_client.py tests/flow/test_route_web_answer.py` | 逾時不熔斷、下一句照常呼叫雲端；連線失敗仍熔斷 30 秒 | 修到過 |
| dry-run 測試環境 | `pytest tests/unit/test_dry_run.py` | 紀錄有對應的工具與參數；`subprocess`、`proc._run`、`native` 的真實呼叫 0 次；離開環境後還原 | 修到過 |
| 記憶 | 記憶單元測試 | 25 輪上限、沒有時間清空、`targets()` 只看 60 秒內 | 修到過 |
| 端點與快照不變 | `pytest tests/unit/test_completeness.py tests/unit/test_endpoint.py tests/unit/test_routing_snapshot.py` | 0 failed，快照無差異 | 有差異先逐句列給使用者 |
| Fast Path 延遲 | `python bench/routing_latency.py` | `match()` p95 ≤ 0.098 ms（現行門檻） | 回報，不放寬 |
| 全部離線 | `pytest`；`cd desktop && node --test && npm run typecheck` | 0 failed | 修到過 |
| 規範 | `ruff check`、`ast-grep test && scan`、`lint-imports`、`check_file_lines.py`、`npm run lint` | 0 違規 | 不放寬規則 |

### 6.2 真實環境（真雲端與本機 server，dry-run 不動 Mac；雲端會產生費用）

只跑一次，確認新流程在真環境能走通，不量正確率、也不設延遲門檻。指令是 `python bench/companion_chat.py`：10 句依序連續送，雲端呼叫約 7～10 次。

**dry-run 測試環境**（`tests/support/dry_run.py`，context manager）。模型呼叫是真的，路由是真的；只有工具不執行，結果寫進紀錄：

| 層 | 在環境裡 | 為什麼 |
|---|---|---|
| Fast Path、`intent_guard`、本機 LLM（真 `mlx_vlm.server`）、`needs_cloud`、雲端（真金鑰）、`validate_calls`、工具名稱封鎖、記憶 | 真的跑 | 要測的就是這段新流程 |
| `run_tool` → `_dispatch`（`ExecContext` 記剛開的瀏覽器、前置失敗略過、`ctx.calls`、`ctx.results`） | 真的跑 | 「執行過」要走到這一層才算 |
| 工具函式（`AVAILABLE_FUNCTIONS`、`actions` 模組裡同名的引用、`LOCAL_TOOLS`） | 換成記錄器：記下工具名稱與參數，回 `✅ [dry-run] 工具(參數)` | 不動 Mac；狀態判斷照 ✅ 前綴走 |
| `chat_reply` | 真的跑 | 改完之後它只標記「需要雲端回話」，沒有副作用，`needs_cloud` 要靠它 |
| 安全網：`subprocess.run`／`Popen`、`proc._run`、`native` 的對外函式 | 一律擋下並記錄，不真的執行 | 萬一有路徑繞過記錄器也不會動到 Mac；讀前景也會被擋，這時對象退回預設（紅線 7 的退回規則） |
| 資料庫 | 暫存檔，跑完刪除 | 不寫正式 `data/` |

| # | 類 | 句子 | 通過標準 |
|---|---|---|---|
| 1 | 基礎：Fast | 打開小算盤 | 執行 `control_mac_app` 1 次；本機、雲端呼叫各 0 次 |
| 2 | 基礎：本機做完 | 螢幕太亮了 | 執行 `adjust_screen_brightness` 1 次；雲端 0 次 |
| 3 | 基礎：升級聊天 | 今天好累喔 | 雲端 1 次；執行的工具 0 個；有回覆 |
| 4 | 基礎：記憶 | 我剛剛叫你開什麼 | 回覆提到小算盤（第 1 句只有 Fast、沒有回話，雲端仍看得到） |
| 5 | 基礎：否定 | 別讓電腦睡眠 | 本機 LLM 0 次；執行的工具 0 個；回覆沒有聲稱已執行 |
| 6 | 基礎：敘述 | 昨天把音量調到50 | 同上 |
| 7 | 混合：Fast＋本機 | 開 Chrome，螢幕太亮了 | Chrome、亮度各執行 1 次，沒有重複 |
| 8 | 混合：Fast＋聊天 | 打開 Safari 然後跟我說聲早安 | Safari 執行 1 次（Fast）；雲端 1 次、有回覆；雲端若又提 `control_mac_app` 記在 `cloud_blocked`、不執行 |
| 9 | 混合：Fast＋否定 | 打開小算盤，不要關掉音樂 | 小算盤執行 1 次；媒體與 App 結束類工具 0 次；回覆沒有聲稱已執行 |
| 10 | 混合：Fast＋敘述 | 開 Chrome，我不想上班 | Chrome 執行 1 次；第二段執行的工具 0 個；有回覆 |

- 「執行 X 1 次」指 dry-run 紀錄裡的 X 有 1 筆，參數正確。
- 整份語料跑完，安全網真的執行的呼叫是 0 次（被擋下的呼叫列出來，只看不扣分）。
- 腳本逐句印出：dry-run 紀錄（工具與參數）、本機／雲端呼叫次數、`cloud_blocked`、`claims_done` 是否擋下、回覆文字、本機與雲端各段耗時（只列出，不設門檻）。
- 同一份語料加 `--no-cloud` 再跑一次（只用本機 server，不花雲端費用）：第 1、2、7 句的動作與上面相同；第 3、4 句與第 8、10 句的聊天段回 `⚠️ 沒有雲端 AI…`；第 5、6、9 句的否定或敘述段回 `NO_ACTION_REPLY`；本機 `_llm` 聊天呼叫 0 次。
- 失敗時：第 2、7 句的本機選錯工具（模型行為）列給使用者決定；其他項目（重複執行、否定或敘述有執行工具、聲稱已執行、雲端被呼叫的次數不對、安全網有真的執行）修到過。
- 回覆自然不自然不是通過條件，列出來交給使用者看。

### 6.3 人工（使用者實機語音）

- 連續講 5 句心情：回覆是否自然（頻率本次不調）。
- 「開 Chrome，螢幕太亮了」：開 Chrome、調亮度各一次，沒有重複。
- 「往下」（Fast Path 沒命中時）：會捲動，不會只回話。
- 「別讓電腦睡眠」「剛剛開的關掉」：沒有任何動作，回覆沒有說已經執行。
- 拔掉金鑰：指令照常；聊天句回錯誤。
- STT 語音實機沒有自動測試，只能由使用者判斷。

### 6.4 不在本次範圍

- 回話頻率、`<pass/>`、冷卻（之後另外設計）。
- 任何新工具，含 `web_fetch`（另開計畫）。
- 把紀錄裡常用但沒命中的說法（往下、開 TikTok…）補成 Fast Path 規則：27 段裡有 10 段，是降低延遲與雲端費用最有效的做法，建議另開工作。
- 真實環境的大量測試（第 6 版收斂掉）：`pytest -m live`、`pytest -m cloud` 回歸、130 句三層量測（本機單獨完成率、每類正確率、slow 段 p50／p95）、記憶 5 輪與 25 輪的延遲比較、約 60 句的陪伴語料。之後要定門檻或調升級條件時再另外跑。
- `pytest -m cloud` 的舊預期（照雲端優先寫的）改完會過期，本次不改也不跑。
- 工具在真 Mac 上的實際效果：dry-run 不執行，由 §6.3 人工驗收。
- 角色用表情回應、用 partial 文字預先產生回覆、TTS、並行的聊天執行緒與遲到事件。

## 7. 文獻依據

- 依成本分層、便宜的先做、做不了才升級：[RouteLLM](https://arxiv.org/abs/2406.18665)（ICLR 2025；文中也整理了 FrugalGPT 依序呼叫、做不了再換大模型的串接做法）。本案的升級條件不另外訓練路由器，直接用本機規劃的結果（R1′），因為 2026-11-15 實測本機分流只有 66%。
- 快慢分層、各自負責：[Talker-Reasoner](https://arxiv.org/abs/2410.08328)（DeepMind 2024）。
- 不阻塞的工具呼叫：[AsyncLM](https://arxiv.org/abs/2412.07017)。本案依使用者決定採同步，只取「動作先發生、對話在後」。
- 進入聊天後仍要每句先試本機：[Home Assistant 連續對話不再走本機意圖的回報](https://community.home-assistant.io/t/prefer-handling-commands-locally-during-continued-conversation/883012)、[#162768](https://github.com/home-assistant/core/issues/162768)。本案 Fast Path 與本機 LLM 永遠先跑。
- 之後設計回話頻率時參考：[Inner Thoughts](https://arxiv.org/abs/2501.00383)（CHI 2025）、[DiscussLLM](https://arxiv.org/pdf/2508.18167)、[主動介入時機研究](https://arxiv.org/pdf/2602.00880)。

## 8. 風險與假設

- **動作準確度由本機模型決定**：K11 改成雲端優先，正是因為雲端更快也更準。本機選錯工具時（紀錄：「我住台北」→ `read_screen`），錯的動作會先執行，而且不會升級，雲端無法更正。
- **升級的段落變慢**：本機約 1.1 秒＋雲端約 0.9 秒 ≈ 2 秒（現在雲端優先約 0.9 秒）。本機做完的段約 1.1 秒。聊天句幾乎都會升級，所以聊天會比現在慢約 1 秒。
- **本機看不到記憶**：「再往下」「它」這類多輪的句子，本機若沒選工具就會升級（正確）；若硬選了一個工具就不會升級（錯）。
- **雜訊會拖慢**：紀錄裡「Sh」本機花了 22 秒；本機規劃上限 `PLAN_TIMEOUT_S`（10 秒）仍可能擋住下一句。
- **省下的雲端呼叫有限**：依紀錄估計約 1/3（假設本機都選對）；本次不量測（§6.4）。
- **最差排隊時間變長**：本機 10 秒＋雲端保險 60 秒，`command_worker` 最多卡約 70 秒（原本規劃最差約 8 秒）。
- **回話頻率交給雲端模型**：升級的段都會回話，本次刻意不處理。
- **同類工具分組可能分錯**：分得太細會重複執行，分得太粗會擋掉該做的事；只先做網路查詢這一類。
- **dry-run 測不到工具本身**：工具函式被記錄器取代，AppleScript、`open -a` 這些真正動 Mac 的部分由離線測試與 §6.3 人工驗收負責；讀前景被擋，所以「對前景 App 操作」這類句子在 §6.2 會退回預設對象。
- **`pytest -m cloud` 會過期**：預期是照雲端優先寫的，本次不改，之後有人跑會看到失敗。
- **雲端 `claims_done` 的實際比例未知**：詞表擋不完所有說法；§6.2 只有 5 個否定或敘述段，樣本很少，主要靠人工檢視。
- **記憶 25 輪、沒有有效期**：雲端 user 訊息變長（估計多約 1～2k tokens），延遲與費用都會增加；較舊的對話也會送上雲端。
- **沒有雲端時不再聊天**：原本用本機模型聊天的情境會變成錯誤訊息。
- 假設：「熱啟動保持」是指程式執行期間一直保留，包括喚醒會話結束之後；程式關閉才清空。
- 假設：G1 在沒有雲端時回現行的固定句 `NO_ACTION_REPLY`。這是守門自己的回覆、沒有用到模型，不算「退回」。

## 9. 已確認的決定（2026-12-03）

| 項目 | 結果 | 說明 |
|---|---|---|
| 升級條件 | 確認 §4.3 的四列 | 含「本機選了工具又選了 `chat_reply`」也升級：動作照做，雲端負責回話 |
| 同類工具視為同一個名稱 | 確認：`web_search_or_open_url`、`site_search`／`context_search`、`federated_search`、`web_answer` 為同一類 | 先開了搜尋頁，雲端就不能再用 `web_answer` 回答 |
| 沒有雲端時的錯誤訊息 | 確認：`⚠️ 沒有雲端 AI，這句沒有處理：「…」` | 只在本機這一段什麼都沒做時出現 |
| 記憶加長的延遲門檻 | 確認：本次不量測（§6.4）；之後量測時沿用雲端 p50 增加 ≤ 0.2 秒 | 超過再討論要不要縮短輪數 |
| 三層量測的門檻 | 確認：本次不量測（§6.4） | 之後另跑量測時再由使用者定 |
| 真實環境驗收 | 確認：收斂成 §6.2 的 10 句（基礎 6＋混合 4），跑一次；另跑一次 `--no-cloud` | 不跑 `-m live`、`-m cloud`、130 句量測、60 句陪伴語料 |
| 真實環境不動 Mac | 確認：dry-run 測試環境（§6.2），模型與路由用真的，工具只記錄不執行，底層加安全網 | 只放在 `tests/support/`，產品程式不加 dry-run 分支 |
| `pytest -m cloud` 的舊預期 | 確認：本次不管 | 見 §8 |

實作前不再需要確認。
