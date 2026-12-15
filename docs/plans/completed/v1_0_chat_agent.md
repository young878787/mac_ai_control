# 計畫 v1.0 定案：前景 Chat＋背景 Agent（Hook 閉環、旁白、雙軌隔離記憶）

- 日期：2026-12-10；**v1.0 定案 2026-12-11**（整合雙線並行、Hook 閉環、旁白導演、傲嬌中二角色提示詞 [chat-prompt.md](../../guides/chat-prompt.md)、並發與安全補丁，以及 **Chat／Agent 記憶與上下文雙軌隔離**）
- 狀態：**已結案（2026-12-12）**：實作完成（含 [實測修正](2026-12-11-v1-live-fixes.md)），決策見 [ADR 0039](../../decisions/0039-chat-agent-dual-track.md)；以下 §13 的 ADR 草稿已定稿為 0039（草稿編號 0038 已被否定守門使用）
- 參考（只讀）：`ai_vt_v0_3.md`（已刪除，最後版本在 commit `f802512`：`git show f802512:docs/plans/active/ai_vt_v0_3.md`）全文（Talker-Reasoner、ThinAgentFSM、TaskEvent／TaskManager／EventBus／Hook、旁白導演、零 token 測試）；`cmu_chat`（BERT V／A、取樣參數、提示詞規格）；`AI_VT_V2`（`mood_v1` 四情緒＋互動意願）
- 會修改的決策：[0037](../../decisions/0037-three-tier-routing.md) 第 2、5 條、[0009](../../decisions/0009-cloud-optional.md) 第 4、5 條、AGENTS 紅線 4、9、12 的措辭（結案時新增 ADR）

---

## 0. 目標

前景能一直聊天，背景同時跑 Agent，兩邊不互相卡住，且**記憶與上下文各自隔離**。

- **Chat（前景，Talker）**：掌管這台電腦的角色（傲嬌可愛、中二、愛嘴炮但會認真關心），看得到背景每件事的即時狀態，用自己的話說出來：聊天、開場、進度、卡住、完成、失敗（電腦不爭氣也照實說）。提示詞是第三人稱純敘事，不用 XML，不提工具與輸入來源。
- **Agent（背景，Reasoner）**：一次規劃出可以直接執行的步驟，Python 一步一步執行，配三道護欄；thinking 用 `high`（R0：端點不支援 `medium`），提示詞是制式的 Markdown；不說話。
- **Router 同步雙發**：不是由 Chat 觸發 Agent，而是確定性路由（`cloud_lanes`）同時啟動背景 Agent 與前景 Chat；Chat 說的話永遠不進路由或 Agent。
- **雙軌隔離記憶（v1.0 定案）**：Chat 與 Agent 的上下文分開控管、採滑動視窗不永久寫入；**隱藏導演／旁白不進入對話上下文**，**Chat 嘴炮與旁白不進入 Agent 上下文**，兩邊只透過精簡的事實／工具歷程交換必要資訊。
- **Hook 閉環**：所有狀態變化只走 `TaskManager.transition()`，經 EventBus 依優先序觸發 Hook（安全、看板、承諾、記憶、旁白）。

沒有雲端時，行為與現在逐字相同（北極星）。

---

## 1. 閉環總覽

```mermaid
flowchart TD
    U["使用者這句話"] --> P{"pipeline<br/>有進行中的任務，而且整句是查詢或取消？"}
    P -- "是" --> TC["任務控制路徑<br/>status → Chat 照實說進度<br/>cancel → TaskManager.cancel → Chat 應一聲"]
    P -- "否" --> R["Fast Path → 本機 LLM → needs_cloud（不變）"]
    R -- "不升級" --> Done["本機結果"]
    R -- "升級" --> L{"cloud_lanes"}
    L -- "只要 chat" --> C1["前景 Chat：回話"]
    L -- "agent，或 chat＋agent" --> LA["TaskRunner.launch（立刻回來）"]
    LA --> C2["前景 Chat：開場，或回話兼開場<br/>（回傳後 attach_promise）"]
    LA --> Q["背景 AgentPool（最多 2 個並行）"]
    Q --> FSM["ThinAgentFSM.tick()<br/>PLANNING → PREFLIGHT → EXECUTING ⇄ REPLANNING → 終態"]
    FSM --> TM["TaskManager.transition()（唯一的狀態入口）"]
    TC --> TM
    TM --> BUS["EventBus.emit：依優先序執行 Hook"]
    BUS --> H0["safety 0：執行前否決（含視窗焦點檢查）"]
    BUS --> H1["board 10：UI task 事件＋tasks.jsonl"]
    BUS --> H2["promises 20：帳本、逾時就發 slow"]
    BUS --> H3["memory 30：寫入工具歷程（不汙染 Chat 對話）"]
    BUS --> H4["narrate 90：交給旁白導演"]
    H2 -. "slow 事件" .-> TM
    H4 --> D["旁白導演<br/>門檻、節流、合併、TTL、讓位"]
    D --> T["Chat：旁白（背景執行緒，不寫入對話上下文）"]
    T --> UI["UI narration 事件"]
    H3 --> MEM["雙軌記憶 memory.STORE<br/>Chat 軌道 vs. Agent 工具歷程軌道"]
    MEM --> U
```

執行緒：

| 執行緒 | 做什麼 | 會不會等 |
|---|---|---|
| `command_worker`（既有，單執行緒） | 每句話的路由、本機工具、前景 Chat、啟動任務 | **不等背景**；前景 Chat 期間持有 `TalkerGate` |
| `AgentPool`（新，`AGENT_MAX_CONCURRENT`＝2） | 每個任務一條，跑 `tick()` 到終態；第 3 個以後排隊（`queued` 事件） | 每一步執行前：前景正在執行工具（`foreground_busy`）就先讓前景；同時要搶同一個資源鎖的就排隊 |
| `Narrator`（新，1 條） | 每 0.2 秒 `director.tick(now)`；要講就呼叫 Chat，一次只講一句 | 前景 Chat 持有 `TalkerGate` 時，進度類先等，結果類搶下一個空檔 |

---

## 2. 路由與意圖（現有意圖稍微擴大＋新路徑）

### 2.1 雲端分線 `cloud_lanes`（純函式，放在 `slow_path`，與 `needs_cloud` 並列）

**Fast Path 維持現狀**：命中就照現在執行，不呼叫 Chat、不啟動 Agent、不開口。下表只管升級到雲端的部分。

| 情況 | 走哪一線 |
|---|---|
| G1 `no_action`、「我住 X」 | Chat 回話（note；G1 檢查 `claims_done`） |
| 本機選了 `chat_reply`，而且是會變的事實（`verify_query` 成立） | U12：直接 `web_answer`，不啟動 Agent |
| 本機選了 `chat_reply`＋其他工具 | 本機先執行；**Agent（背景）＋Chat 回話** |
| 本機只選 `chat_reply`，句子有動作詞 | **Agent（背景）＋Chat 回話**（投機式背景規劃：本機可能把要做事的句子誤判成聊天） |
| 本機只選 `chat_reply`，句子沒有動作詞 | Chat 回話 |
| 本機沒選任何工具、全部被拒、被提問守門丟光、`LLMError`、`local_miss` | Agent（背景）＋Chat 開場 |

「Agent＋Chat 回話」：

- **先啟動 Agent，再呼叫 Chat**，不等 Chat 說完。回話兼開場，只呼叫一次 Chat（`reply_check` 場景）。Agent 一樣不能再用本機用過的工具。
- 動作詞是純函式 `query_intent.has_action_cue(text)`，詞庫 `query_cues.action_cue`：打開、開啟、開一下、幫我開、關掉、關閉、查一下、查查、幫我查、搜尋、找一下、幫我找、播放、放一首、暫停、整理、調高、調低、調大、調小、切到、鎖定。不收單一個「開」「關」「查」（「開心」「沒關係」會誤中）。
- 這種任務標 `origin="chat"`：
  - 排出至少一步之前，不發旁白、不顯示在任務狀態列、不算進任務控制（§2.2）。
  - **安全收斂（v1.0 新增）**：`origin="chat"` 投機任務的 `visible_tools` 遮罩掉電源工具（Agent 看到的 `system_power_action` 只剩睡眠、鎖定，見 §3.1），避免聊天誤觸發鎖定或睡眠；深色模式（`dark_mode`）照常可用。
  - 排不出步驟（EMPTY）就**安靜結束**，不寫記憶；唯一例外是回話裡已經做了具體承諾（§6.6）。

### 2.2 新路徑：任務控制（`pipeline`，與 `sources.is_yes` 同一個位置：句首、整句、只有一個子句）

只有 `TaskManager` 有進行中的任務（`origin="chat"` 的要排出步驟後才算）時才比對；沒有任務時，這些句子照原本的路走（例如「算了」走 G1 → Chat）。

| 意圖 | 整句命中（詞庫 `query_cues` 新增 `task_status`、`task_cancel`） | 動作 |
|---|---|---|
| status | 好了沒、好了嗎、弄好了沒、查到了沒、進度呢、還要多久 | 不呼叫 Agent；Chat〔status 場景〕照看板實際狀態說 |
| cancel | 算了、不用了、取消、先不要了、別弄了、停下來 | `TaskManager.cancel(最新的進行中任務)` → 下一次 `tick()` 前生效；Chat〔cancelled 場景〕應一聲；已經做完的步驟不復原 |

- 比對是純函式 `query_intent.task_intent(text)`（不讀狀態；「有沒有任務」由 pipeline 判斷）。
- 這條路排在 G1 前面，但**只會停下任務，不會執行任何電腦操作**。

---

## 3. Agent（背景）

### 3.1 統一工具登記表（v0.3 §2.3）

`agent.AGENT_TOOL_SPECS`：雲端工具去掉 `chat_reply`，`system_power_action` 拆成兩個（有搜尋金鑰 11 個，沒有 10 個）。**拆分（使用者 2026-12-11 定，方案 B）**：Agent 看到的 `system_power_action` 只收 `sleep`、`lock_screen`（打斷使用者、無法用語音復原）；深色模式另成 `dark_mode`（`dark_mode_on`／`dark_mode_off`／`toggle_dark_mode`），執行時對應到本機的 `system_power_action`（同 `site_search`→`context_search`），同一句 Fast Path 用過 `system_power_action` 時兩者都封鎖。只在 `cloud_client.agent_tools`／`agent_schemas`，本機 `TOOLS_SCHEMA`、Fast Path、雲端規劃的工具清單不動。每個工具一筆 `{readonly, resources, display_ok, display_fail, salience, yield_to_replan}`。`TOOLS_SCHEMA` 與 `cloud_tools` 不動（紅線 2）。

| 工具 | resources | `yield_to_replan` | 成功／失敗的事實模板 |
|---|---|---|---|
| `control_mac_app` | `apps` | `False` | 打開了／關掉了 {app_name}；沒能打開／關掉 {app_name} |
| `set_system_volume`、`adjust_screen_brightness`、`system_power_action`（睡眠、鎖定）、`dark_mode` | `system` | `False` | 把音量調到 {n}…；切成深色模式了…；沒能調整音量… |
| `web_search_or_open_url`、`site_search` | `browser` | `False` | 打開了網頁搜尋；沒能打開網頁 |
| `front_action` | `screen` | `False` | 對目前的視窗做了「{label}」；沒能… |
| `open_project` | `apps` | `False` | 打開了專案 {project_name}；沒能… |
| `read_screen` | `screen` | `True` | （結果本身就是回覆） |
| `web_answer` | — | `True` | （結果本身就是回覆） |

事實不放原始結果字串、網址、路徑、搜尋摘錄；失敗不帶原因（一樣叫 Chat 報告，讓它自然地說不行）。

### 3.2 ThinAgentFSM（`agent.py`，只依賴注入的 `plan`、`preflight`、`execute`、`tm`）

| 階段 | 做什麼 | LLM |
|---|---|---|
| PLANNING | `cloud_client.chat([AGENT_SYSTEM_PROMPT, user], tools=agent_tools(web), max_tokens=4096, sampling={"reasoning_effort": "high"})`；`tool_calls` 的順序就是步驟，超過 6 步截掉；`content` 丟棄；沒有任何呼叫 → EMPTY | 1 |
| PREFLIGHT | 整份計畫過 `validate_calls(agent_schemas(web), blocked)`＋提問守門＋**查與開的規則**（下面，第一份與重新規劃那份都一樣）；**任一步被拒 → 整份不執行**，帶著原因進 REPLANNING；只是被封鎖的步驟略過 | 0 |
| EXECUTING | 每次 `tick()` 只推進一步：檢查取消 → 斷路器 → safety Hook 否決 → 取得資源鎖 → `run_tool`（任務自己的 `ExecContext`）→ 以 `_FAIL_PREFIXES` 判斷成敗；失敗就停下後面的步驟 | 0 |
| REPLANNING | 第 2 次呼叫：原計畫的 `tool_calls`＋每步一則 `role: tool`（事實句、被拒原因、沒有執行，或 `yield_to_replan` 工具的結果）→ 剩下的計畫 → 再走 PREFLIGHT | 1（上限） |
| 終態 | SUCCEEDED、FAILED、CANCELLED、EMPTY | 0 |

**資訊採集斷點（v1.0 新增）**：若後續步驟依賴 `read_screen` 或 `web_answer` 的輸出內容，Agent 應先排到該資訊採集工具為止（由 `AGENT_SYSTEM_PROMPT` 規範），執行完後若仍需後續動作，可消耗唯一 1 次 `REPLANNING` 帶著實際結果規劃下一步，避免盲猜參數。

**查與開（使用者 2026-12-11 定；只用在 Agent，Fast Path 與 `web_answer` 回答那次不變）**：沒有明說要開就不開網頁，一律先在背景查；使用者在同一句明說要開，才在同一個任務裡查完再開，不另外拆工具或拆分段。取代原本 `validate_calls` 依整句 `answer_mode` 雙向改寫的做法：

1. `web_answer` 一律照用，不因為原句要看畫面改成開網頁（先查）。
2. 開網頁類（`web_search_or_open_url`、`site_search`）：原句**沒有**明說要開 → 改成 `web_answer`（查詢字沿用），記 `[Agent 導向] 沒說開，改背景查`；原句**有**明說要開 → 照開，明說要開本身就算搜尋意圖（不再要求「搜／查／找」）。
3. 開網頁時模型給的網址照現行規則：只放行原句裡字面出現的網址與詞庫網站首頁，其他網址拒絕；不是網址的查詢字開搜尋頁。
4. 「明說要開」：詞庫 `query_cues.explicit_open`，只認動詞：打開、開啟、點開、開來看、開起來、給我看、讓我看、給我們看、秀出、秀給我、顯示；瀏覽器、網站、網頁這類名詞單獨出現不算（糾正句「沒有我說的是這網頁」不是要開）；不收單一個「開」（「開心」）。純函式 `query_intent.explicit_open(text)`。（第 7 步後使用者 2026-12-11 改：原本含整份 `open_cue`）
5. 沒有搜尋金鑰（沒有 `web_answer`，不能背景查）時：沒明說開的開網頁類照**舊規則**（搜尋意圖守門、說到的網站首頁、本機 0 筆轉交用原話）；守門不過才拒絕。（第 7 步後使用者 2026-12-11 改：原本一律拒絕，會讓「找我的 python 教學」「去 YouTube 看影片」「在這裡幫我找貓咪影片」整份被拒）

**三大護欄**：

1. 一次規劃、照計畫執行：最多 6 步，重新規劃最多 1 次。
2. 依階段遮罩工具 `visible_tools(phase, origin)`：規劃時是 `AGENT_TOOL_SPECS`（`origin="chat"` 時排除 `system_power_action`）；執行時只放行目前這一步的工具（safety Hook 強制）；終態是空的。
3. 斷路器：每次呼叫 4096 token，`finish_reason=length` → 這份計畫不執行；一個任務的 `completion_tokens` 合計 8000；同一組 `(tool, args)` 連續第 3 次就熔斷。

**EMPTY**：`origin="agent"`：`local_miss` → 旁白直接送 `local_miss_reply`；U12（會變的事實、網路查詢沒被封鎖）→ 補一步 `web_answer`；原句要看畫面 → 補一步 `read_screen`；其他 → Chat〔empty 場景〕回這句話。`origin="chat"`（已經回過話）：原句要看畫面 → 補一步 `read_screen`；其他 → 安靜結束，回話裡有具體承諾才送 unmet 場景（§6.6）。

**輸入**：user 訊息依循 §4.1 的 Agent 上下文隔離原則（`build_user_message`＋最近工具歷程＋極少量近期使用者原句＋已用工具＋今天日期＋`local_miss`，**不含 Chat 回覆與旁白**）。`blocked`＝啟動那一句 fastpath 用過的工具。

**`AGENT_SYSTEM_PROMPT`**（制式的 Markdown，逐字固定）：全文放在 [prompt-spec.md §6.1](../../guides/prompt-spec.md#61-system-提示詞整段逐字使用)，實作時逐字複製；這裡不另存一份。

### 3.3 並行與資源

- 每個任務有自己的 `ExecContext`（記 `calls` 與啟動時的 `frontmost_app`，終態時交給 memory Hook）。
- **前景視窗漂移保護（v1.0 新增）**：任務啟動時記錄當下的 `frontmost_app`。執行 `front_action` 前，由 `safety` Hook 檢查目前前景 App 是否仍與啟動時一致；若使用者已手動切換視窗，直接否決該步（避免打錯 App），交由 Chat 自然報錯。
- 資源鎖 `screen`、`browser`、`apps`、`system`：只在任務之間互斥。前景**不拿鎖、不等**，Fast Path 的延遲不受影響；但任務的每一步執行前，會先等前景目前這一步執行完（`foreground_busy`）。
- 跨執行緒共用的狀態：`memory.STORE` 加鎖；`sources.STORE` 本來就有鎖。
- 程式關閉：取消全部任務，`join`（逾時 `EXTERNAL_TIMEOUT_S`），不等雲端回應。

---

## 4. 雙軌隔離記憶、TaskManager、EventBus 與 Hook

### 4.1 雙軌記憶與上下文隔離（`memory.py`，v1.0 定案）

為避免 Chat 嘴炮汙染 Agent 規劃、避免旁白與開場造成同句雙寫與上下文稀釋，記憶系統採**記憶體內滑動視窗（不永遠寫入）**，並嚴格分為兩條獨立軌道：

| 軌道 | 儲存內容 | 容量上限 | 誰讀 | 絕對不放進來的內容 |
|---|---|---|---|---|
| **Chat 對話軌道** (`chat_turns`) | 僅記錄真正的使用者聊天輪次：`{user_text, chat_reply}`（限 `reply`、`reply_check` 前景主動回話） | 最近 `CHAT_HISTORY_TURNS`（6 輪） | **只給 Chat** | **隱藏導演／旁白**（`opening`、`progress`、`slow`、`result`、`failure`、`unmet`、`merged`、`status`、`cancelled`）、原始工具參數與執行細節 |
| **工具／任務歷程軌道** (`action_history`) | 結構化的電腦操作紀錄：`{intent, calls, fact_summary, status, t}`（來自 Fast Path、本機工具、背景任務終態） | 最近 `ACTION_HISTORY_LEN`（6 筆，附 TTL 過期） | **Agent（主讀）**；Chat 只讀精簡事實句 | Chat 的傲嬌回覆、情緒、旁白文字 |

- **對 Chat 的上下文組裝**：
  - 讀 `chat_turns`（純對話，舊到新）。
  - 讀即時看板 `board()`（正在跑的任務）。
  - 讀 `action_history` 中最近剛完成的 1～2 筆精簡事實（用獨立敘事格式，例如 `剛剛背景裡「…」那件事收工了，做完的是…`，**不套用** `使用者說「…」` 模板，徹底杜絕同句雙寫）。
  - **導演／旁白完全不回寫 `chat_turns`**，僅保留單一任務的 `last_narration` 欄位供旁白防重複用（任務結束即隨之釋放）。
- **對 Agent 的上下文組裝**：
  - 讀 `action_history`（讓 Agent 知道剛開過什麼 App、做過什麼操作，供「關掉它」「換一首」指代消解）。
  - 對話上下文**極度節流**：最多只帶入最近 `AGENT_CHAT_CONTEXT_TURNS`（預設 `2` 句）的**純使用者原句**（`user_text`），**完全不帶入 Chat 的回覆與旁白**，確保 Agent 規劃不受角色中二語氣干擾。
- **不永遠寫入**：兩條軌道皆為執行期記憶體內的固定長度環形緩衝（`deque(maxlen=...)`），程式關閉即清空；稽核與除錯另外寫入只寫不讀的 `logs/tasks.jsonl`。

### 4.2 TaskManager、EventBus 與 Hook（`tasks.py`）

```python
@dataclass(frozen=True)
class TaskEvent:
    task_id: int
    intent: str                      # 原句
    state: Literal["created", "queued", "running", "slow", "succeeded", "failed", "cancelled"]
    kind: str                        # planned／step／step_failed／preflight_rejected／replanning／empty／unmet／…
    step: Optional[Tuple[int, int]]  # (i, n)
    tool: Optional[str]
    fact: Optional[str]              # 只放真的發生的事（§3.1 的模板）
    salience: float
    t: float                         # 注入的時鐘
```

- `TaskManager.transition(task, **event)` 是**唯一**能改任務狀態的地方：先更新看板，再 `bus.emit(event)`。`cancel(task_id)`、`board()`（快照）、`active()`、`attach_promise(task_id, promised)` 都有鎖。
- **承諾競態修補（v1.0 新增）**：`TaskManager.attach_promise(task_id, promised)` 在鎖內檢查任務狀態：若任務仍在進行就記下 `promised`；**若任務已經先一步進入 `EMPTY` 終態，立刻補發 `unmet` 事件交給旁白導演**，消弭前景 Chat 與背景 Agent 的時間差漏洞。
- `EventBus`：Hook 依優先序同步執行；一個 Hook 拋例外只記 log，不影響其他 Hook 和任務。

| Hook | 收哪些事件 | 優先序 | 職責 |
|---|---|---|---|
| `safety` | `before_run`（同步，可以否決） | 0 | 最後一道白名單：工具必須是目前這一步、在 `visible_tools(phase, origin)` 裡、不在 `blocked` 裡；若為 `front_action` 則檢查前景 App 未漂移；否決 → 這一步算失敗 |
| `board` | 全部 | 10 | 送 UI 的 `task` 事件（id、原句、狀態、步驟、事實、經過秒數）；寫 `logs/tasks.jsonl`（家目錄換成 `~`） |
| `promises` | 全部 | 20 | `origin="agent"` 於 `created` 記帳、`origin="chat"` 於 `planned` 記帳；終態結清；過了 `AGENT_SLOW_S` 還沒結清 → `transition(slow)`（每個任務最多 1 次） |
| `memory` | 終態（`origin="chat"` 的 EMPTY 除外） | 30 | 寫入 **工具／任務歷程軌道** `memory.STORE.add_action(intent, task.calls, fact_summary, status)`；**不寫入 Chat 對話軌道** |
| `narrate` | 全部 | 90 | 交給旁白導演（§5） |

---

## 5. 旁白導演（`narrator.py`，純邏輯，時鐘注入）

v0.3 §6.2 全套，並對齊時間常數：

| 規則 | 值 |
|---|---|
| 門檻 | `salience ≥ 0.5` 才講進度；`slow`、終態一定講 |
| 節流 | 同一個任務兩則旁白至少隔 `NARRATE_TASK_GAP_S`＝8 秒（前景開場也算一則），期間的進度合併 |
| 合併 | 1.5 秒內不同任務的事件合成一則（merged 場景） |
| TTL | 一般進度類（`progress`）等了 3 秒還講不出來（前景佔用 `TalkerGate`）就丟掉；**`slow`、結果、失敗、取消、unmet 不受 3 秒 TTL 過期**（避免 `slow` 在 8 秒節流期間被 TTL 吃掉） |
| 讓位 | 前景 Chat 持有 `TalkerGate` 時，旁白排隊；結果類搶下一個空檔 |
| 不重複 | 場景裡附上這個任務的 `last_narration`（存在任務物件上，不進對話記憶） |

| 事件 | salience | 場景 |
|---|---|---|
| `created`、`planned`、`step` | 0.1～0.2 | 不講 |
| `queued` | 0.3 | 不講（看板有顯示） |
| `step_failed`→要重新規劃、`preflight_rejected` | 0.8 | progress |
| `slow` | 0.6 | slow |
| `succeeded` | 終態 | result；`read_screen`／`web_answer` 是最後一步時直接送工具回覆，不呼叫 Chat；後面還做了別的動作（例如查完再開網頁）走 Chat（result／merged），說的才包含後面做的事（第 8 步 M1 案例 3 確認） |
| `failed` | 終態 | failure（一樣呼叫 Chat，讓它自然地說不行） |
| `cancelled` | 終態 | 已經由前景的 cancelled 場景講過，不再講 |
| `empty`（`origin="agent"`） | 終態 | empty |
| `empty`（`origin="chat"`） | 終態 | 不講；回話裡有具體承諾 → unmet |

旁白的 Chat 失敗（CloudError、`length`、空字串、`claims_done` 出現在 progress／slow／failure／unmet、承諾對不上 §6.6）→ 不送，記 log；終態事件改送一行固定文字（`✅ 背景完成：{事實}`／`❌ 背景沒完成：{事實}`），保證結果一定會出現。

---

## 6. Chat（前景與旁白共用）

### 6.1 請求（v1.0 調整 `max_tokens` 緩衝）

不帶 `tools`；`temperature` 0.8、`min_p` 0.06、`presence_penalty` 0.4、`repetition_penalty` 1.0、**`max_tokens` 120**（由 80 放寬至 120 當安全緩衝，避免傲嬌中二語氣撞上 `length` 截斷；字數仍由提示詞軟控在 70 字以內）、`reasoning_effort` `"none"`、`no-cache`；`length` → 不採用。`cloud_client.chat()` 加 `sampling`（白名單鍵；`None` 時 body 逐字不變）。四情緒固定 `COMPANION_MOOD`；BERT 每句原句只推論一次（`lru_cache`）。

### 6.2 `CHAT_SYSTEM_PROMPT`（傲嬌中二角色；第三人稱純敘事、沒有 XML、不提工具與輸入來源）

全文放在 [chat-prompt.md §1](../../guides/chat-prompt.md#1-黃金範例system-提示詞)，實作時逐字複製；這裡不另存一份。場景句（§6.4）與心情句照同一份的寫法規範。

### 6.3 user 訊息（同樣是純敘事，依序組成）

```
稍早，使用者說「今天好累喔」，它回了「哼，誰叫你不好好休息。」。                ← Chat 對話軌道（純對話，不含旁白）
剛剛背景裡「打開 Chrome」那件事收工了，那時打開了 Google Chrome。                ← 工具歷程軌道（最近 1～2 筆精簡事實）
現在背景裡，「幫我整理巴哈熱門」那件事正在做第 2 步（共 3 步），已經過了 6 秒。    ← 即時看板（正在做的那一步，`tasks.shown_step`），沒有任務就不寫
使用者剛剛說：「好無聊喔」。                                                    ← 前景才有
{場景句}
它現在心情不好不壞，有力氣鬥嘴，但沒打算沒完沒了。它直覺對方這句聽起來有點悶，這種事放在心裡就好。前兩次它都用「哼」「欸你」開場，同一招再用就遜了。
開口前它心裡清楚：沒看到的結果不能吹，而且只有一行、70 字以內的空間。
```

- **不放**：名稱對照、目前視窗（讀前景）、截圖或畫面內容、工具名稱與參數、`this_sentence_done`、V／A 與情緒數值、過場旁白紀錄。

### 6.4 場景句（`companion.SCENES`，常數；測試用它辨識場景）

| 場景 | 誰觸發 | 句子（{} 由程式填入） |
|---|---|---|
| reply | 前景 | 使用者正在跟它搭話，輪到它接招。 |
| reply_check | 前景（回話＋啟動任務） | 使用者正在跟它搭話{，這句裡有件事它已經辦妥：事實}。背景的小幫手同時在看還有沒有要動手的地方，結果還沒回來，它頂多能說一聲正在幫忙看，絕不提前誇口已經辦妥。 |
| opening | 前景（啟動任務） | 它剛把這件事丟給背景的小幫手，結果還沒出來。它想讓對方知道自己接下了，至於會怎麼做、做不做得成，現在誰也不知道。 |
| status | 前景（任務控制） | 使用者在催背景那件事。它看得到的進度就是上面那些，有多少說多少。 |
| cancelled | 前景（任務控制） | 使用者喊停，背景那件事已經停手{，停手前做完的有：事實}。它可能有點不甘願，但還是應了。 |
| progress | 旁白 | 背景那件事卡了一下：{事實}。小幫手正在換方法，結果還沒個影，它忍不住想碎念一句。 |
| slow | 旁白 | 背景那件事弄了 {N} 秒還沒好。它不想讓對方以為它睡著了，也很想嫌一下這台電腦的速度。 |
| result | 旁白 | 背景那件事成了：{事實}。它很想邀功，又要裝作這沒什麼。 |
| failure | 旁白 | 背景那件事沒成{：事實}。它面子有點掛不住，但沒做到就是沒做到；要怪也只能怪電腦或網路。 |
| empty | 旁白 | 小幫手看完，說這句用不著動電腦。輪到它親自回使用者那句「{原句}」。 |
| unmet | 旁白 | 它剛剛拍胸脯說要幫忙，結果小幫手發現「{原句}」根本沒有能動手的地方。它得把話收回來，雖然很丟臉。 |
| merged | 旁白 | 背景好幾件事同時有消息：{逐件}。它只有一句話的空間全部交代完。 |

旁白場景都會再加一句「它記得上一次是這樣說的：「{上一則}」，同樣的話講兩次太遜了」。

### 6.5 送到桌面

- 前景 Chat 的文字照舊放進 `ctx.replies`，跟著 `result` 事件送出。
- 背景用全域的 `emit`（`assistant` 在啟動時注入 `TaskRunner`；router 不 import `ui_bus`）：
  - `{"type": "task", "task_id", "intent", "state", "step", "fact", "elapsed_s"}`
  - `{"type": "narration", "task_ids", "scene", "text"}`
- 桌面 `chat-log.js`：`narration` → 一則 assistant 訊息；`task` → 聊天室上方的任務狀態列（進行中的任務、步驟、經過秒數；終態 5 秒後移除）。舊前端忽略未知事件（[chat-log.js:127](../../../desktop/domain/chat-log.js#L127)）。

### 6.6 承諾要對得上計畫

Chat 的文字只拿來顯示，**永遠不進路由**：Fast Path、本機 LLM、Agent 都不讀 Chat 說的話。「說的和做的一致」靠反向檢查：

`slow_path.promised_tools(text)`（純函式，與 `claims_done` 並列）認出「我去／幫你／這就／馬上＋具體動作」的承諾，回傳要哪一類工具才算兌現：

| 承諾的動作 | 算兌現的工具 |
|---|---|
| 開、打開、開啟 | `control_mac_app`、`open_project`、`web_search_or_open_url`、`site_search` |
| 關、關掉 | `control_mac_app`、`front_action` |
| 查、搜、找 | `web_answer`、`web_search_or_open_url`、`site_search`、`read_screen` |
| 播、放、暫停 | `front_action`、`control_mac_app`、`web_search_or_open_url` |
| 調 | `set_system_volume`、`adjust_screen_brightness` |

「我看看」「我想想」「弄一下」沒有講具體動作，不算承諾。

| 開口時的狀態 | 處理 |
|---|---|
| 沒有任務在跑（只走 Chat） | 承諾的動作要在這一句已經執行的呼叫裡，否則不採用，回 `NO_ACTION_REPLY` |
| 任務剛啟動、計畫還沒出來 | 呼叫 `TaskManager.attach_promise(task_id, promised)`：若任務仍在跑則記帳；若已先結束為 EMPTY，立刻補發 `unmet` 旁白 |
| 計畫出來了，但做的是別的事 | 不另外處理：結果旁白只說實際做了什麼 |
| 旁白（任務已經是終態） | 承諾的動作要在任務的 `calls` 裡，否則不採用，改送 §5 的固定文字 |

---

## 7. 檔案與分層

| 檔案 | 內容 | 分層 |
|---|---|---|
| `router/tasks.py`（新） | `TaskEvent`、`TaskManager`（含 `attach_promise`）、`EventBus`、Hook 登記 | C3 |
| `router/agent.py`（新） | `AGENT_TOOL_SPECS`（含 `yield_to_replan`）、`describe`、`visible_tools`、`Breaker`、`ThinAgentFSM.tick()` | C3 |
| `router/narrator.py`（新） | 旁白導演（門檻、節流、合併、TTL、讓位） | C3 |
| `router/companion.py`（新） | 情緒、BERT 白話、敘事組裝（分離對話軌與事實軌）、`SCENES` | C3 |
| `router/emotion_va.py`（新） | BERT 推論 | C3；加進 C4 `forbidden_modules` |
| `router/task_runner.py`（新） | `TaskRunner`（`AgentPool`、`Narrator` 執行緒、資源鎖、`TalkerGate`、`foreground_busy`）；接進 FSM 與 Hook 實作（含視窗漂移檢查） | C2，放在 `pipeline` 與 `slow_path` 之間 |
| `router/slow_path.py` | `cloud_lanes`、`chat_lane(scene, …)`、`promised_tools`；Agent 線只設 `ctx.launch`；刪掉 `plan_cloud`、`_execute_cloud` | C2 |
| `router/pipeline.py` | 任務控制路徑；`ctx.launch` → `task_runner.launch` → opening／`attach_promise`；包 `foreground_busy` | C2 |
| `router/cloud_client.py` | `chat(sampling)`、`AGENT_SYSTEM_PROMPT`、`CHAT_SYSTEM_PROMPT`、`agent_tools`；刪掉 `split_chat_texts` 與 `chat_reply(text)` 的覆寫；`CLOUD_SYSTEM_PROMPT` 不動（只剩 `web_answer` 用） | C3 |
| `router/memory.py` | 加鎖；**雙軌隔離記憶**（`chat_turns` 滑動視窗 vs. `action_history` 工具歷程視窗；不永遠寫入） | C3 |
| `router/query_intent.py`、`vocab/lexicon.json` | `task_intent`、`has_action_cue`；`task_status`、`task_cancel`、`action_cue` 詞表 | C4（純函式） |
| `mac_ai/assistant.py`、`main.py` | 啟動與關閉 `TaskRunner`、注入 `emit`；BERT 暖機；`_LOGGED_STEP_KEYS` 加 `task_id` | — |
| `mac_ai/config.py` | `AGENT_*`、`CHAT_*`、`NARRATE_*`、`COMPANION_MOOD`、`ACTION_HISTORY_LEN`、`AGENT_CHAT_CONTEXT_TURNS`、BERT 路徑、`TASK_LOG` | — |
| `desktop/domain/chat-log.js`、`desktop/renderer/chat/` | `narration`、`task` | `domain/`、畫面 |
| `tests/support/agent_main_cases.py`（新） | 主測試三案例（§10.0）：輪次資料、`Trace`、通用不變式 G1～G10 與各輪檢查函式；測試與 bench 共用 | 測試 |
| `tests/flow/test_agent_main.py`（新） | M-off、M-nocloud | 測試 |
| `tests/fixtures/agent_main/nocloud_baseline.json`（新） | 三案例在現行程式、沒有雲端時的回覆與工具呼叫基線 | 測試資料 |
| `bench/agent_main.py`（新） | M-live（合併原 R3 的 `bench/agent_lanes.py`，不再另建）：整條路由＋真本機＋真雲端（`--no-cloud` 只用真本機）、dry-run 工具、輸出 `trace.jsonl`／`checks.txt`／`transcript.txt`／`review.csv` | bench |

每個新檔預估 ≤ 300 行；`slow_path.py` 刪掉 `plan_cloud`、`_execute_cloud` 後約 520 行。

---

## 8. 影響範圍

| 面向 | 變化 |
|---|---|
| 前景延遲 | Chat 線：1 次 Chat（`none`、120 token）。Agent 線與「回話＋Agent」：前景只付一次 Chat，**不等 Agent**；`command_worker` 最差卡住約 70 秒（本機 10＋Chat 60），與現在一樣 |
| 背景延遲 | `high` 規劃，R0 實測單次 p50 0.5 s、p95 1.8 s；每個任務 1～2 次 Agent＋0～3 次旁白 |
| 雲端費用 | Agent 線每句 2～6 次呼叫（現在 1 次）；本機判成聊天但有動作詞、或聊天＋動作的句子，多 1 次 `high` 的 Agent 呼叫 |
| 行為 | G1、我住 X 改走 Chat（不帶工具）；雙軌記憶隔離（旁白不進對話、嘴炮不進 Agent）；部分合法計畫改重規劃；有任務時「算了」取消任務；背景結果晚於 `result` 出現；`origin="chat"` 遮罩電源工具；`front_action` 檢查視窗焦點 |
| 不變 | Fast Path（命中時不開口）、`match()`、`completeness`、端點偵測、本機規劃、`validate_tool_call`、工具名稱封鎖、`web_answer` 回答那次、看圖、沒有雲端時的行為 |
| 既有測試（改之前逐條列給使用者看） | `tests/flow/test_route_cloud.py`、`test_route_guard.py`、`test_route_web_answer.py`、`test_route_weather.py`、`tests/unit/test_cloud_client.py`、`test_memory.py`、`test_dry_run.py`、`tests/unit/test_ui_contract.py`、`bench/companion_chat.py` |
| 文件 | `docs/flows/slow-path.md`、`main-flow.md`、新增 `docs/flows/agent-tasks.md`、`module-deps.md`、`ARCHITECTURE.md`、`testing.md`、README（`tokenizers`）、AGENTS 紅線 4、9、12、新 ADR＋索引＋coding-style |

---

## 9. 實作步驟

| # | 步驟 | 驗證 |
|---|---|---|
| 1 | `config`；`cloud_client.chat(sampling)`；`bench/agent_probe.py`（含 `low` vs `medium` EMPTY 探測） | A2；**R0（閘門：數字交給使用者決定是否繼續）** |
| 1b | 主測試案例定稿：`tests/support/agent_main_cases.py`（三案例的輸入、觸發、劇本、預期、審查重點）＋前提檢查（`match()`／守門／`has_action_cue`）；用**現行程式**錄 `nocloud_baseline.json`；`test_agent_main.py` 先整檔 `xfail(strict=True)` | 前提檢查鎖住；**案例與預期交給使用者確認後才往下做** |
| 2 | `memory.py` 雙軌隔離；`emotion_va`、`companion`、`CHAT_SYSTEM_PROMPT`、`chat_lane`、`promised_tools`；G1、我住 X、`chat_reply` 改走 Chat | A1、A3～A7、A10、R1 |
| 3 | `tasks.py`（TaskManager、attach_promise、EventBus、Hook 登記） | T1～T6 |
| 4 | `agent.py`（登記表、FSM、護欄、origin 遮罩） | U1～U10 |
| 5 | `narrator.py`（含 `slow` 免 TTL 過期） | N1～N10 |
| 6 | `task_runner.py`（執行緒、鎖、讓位、視窗漂移檢查、Hook 實作） | C1～C6 |
| 7 | `cloud_lanes`、`has_action_cue`＋詞表、`pipeline` 的啟動與任務控制路徑、`task_intent`＋詞表；刪掉舊的雲端規劃 | A9、S1～S33 |
| 8 | `assistant`／`main` 接線；桌面 `narration`、`task` | D1～D3；**拿掉 `test_agent_main.py` 的 xfail → M1 全綠**（第 6、7 步完成時先跑 M1 看進度） |
| 9 | 改 §8 列的既有測試（先列給使用者看）；`.importlinter`、`module-deps.md` | A8 |
| 10 | `bench/agent_main.py`（含原 R3）、`bench/chat_prompt.py`；更新 `bench/companion_chat.py` | **M2、M3（主測試）**；R2、R4 |
| 11 | 文件、ADR 草稿 | `pytest tests/unit/test_docs_flows.py` |

---

## 10. 驗收計畫

**主測試是 §10.0 的 Agent 整套三案例**：每個案例都混合 Fast Path、Chat、Agent；同一份案例資料，離線（零 token，整條路由、本機規劃固定）與真本機＋真雲端（整條路由）都跑，固定檢查由腳本判 PASS／FAIL，Chat 說出的每一句交給人工審查。§10.1～§10.4 是支撐主測試的單元、流程與 bench；任何一項都不能取代主測試。

自動化不評聊天品質，只驗「組得對、路由對、記憶隔離對、護欄對、閉環對、旁白時機與內容來源對、最後結果對」；說得好不好由 §10.0.5 的人工審查判斷。

### 10.0 主測試：Agent 整套三案例（M）

#### 10.0.1 一份案例、四種跑法

| 跑法 | 指令 | 路由與本機 LLM | 雲端 | 工具 | 時間 | 用途 |
|---|---|---|---|---|---|---|
| M-off（離線） | `pytest tests/flow/test_agent_main.py` | 整條路由都是真的（正規化 → Fast Path → 守門 → 本機規劃 → `needs_cloud` → `cloud_lanes` → `pipeline`）；只有本機 LLM 換成案例寫好的規劃（`FakeLLM`） | `ScriptedCloud` 案例劇本 | 假工具＋`front` fixture | 假時鐘＋`ManualRunner` 依觸發條件推進 | 每次改 `agent`／`tasks`／`narrator`／`companion`／`task_runner`／`slow_path`／`pipeline`／`memory`／`fast_path` 都跑；**0 token** |
| M-nocloud（離線） | 同上，參數化 `cloud=None` | 同上 | 沒有金鑰 | 同上 | 同上 | 北極星：三案例在沒有雲端時，回覆與工具呼叫和現在逐字相同 |
| M-live（真本機＋真雲端，**合併原 R3**） | `python bench/agent_main.py [--case 1\|2\|3] [--repeat N]` | **整條路由＋真的本機 LLM**（要先起 `mlx_vlm.server`） | 真的 Agent（`medium`）與 Chat | dry-run 記錄器（`tests/support/dry_run.py`），不動 Mac | 真執行緒、真時鐘；依觸發條件輪詢，單一條件最多等 90 秒 | 階段驗收與改提示詞後跑；**會產生費用**（三案例一輪約 30 次雲端呼叫，`--repeat 2` 約 60 次） |
| M-live-nocloud | `python bench/agent_main.py --no-cloud` | 同 M-live | 不連雲端 | 同 M-live | 同 M-live | 0 費用；真本機下沒有雲端時，不建立任務、不開口，回覆與現行一致 |

- **四種跑法一律黑箱（沿用 dry-run 測試環境，不影響 Mac）**：
  - 工具一律換成記錄器：只記下「呼叫了哪個工具、帶什麼參數、屬於哪個任務」，回 `✅ [dry-run] …`，**不實際開啟、關閉、調整任何東西**。M-off 用假工具，M-live 用 `tests/support/dry_run.py`。
  - 底層安全網照舊：`subprocess.run`／`Popen`、`proc._run`、`native` 對外函式一律擋下並記錄；擋下清單不是空的就 FAIL（G12）。
  - 前景 App 不讀真的 Mac：用案例的 `front` 欄位餵假的前景（M-off 用 `front` fixture，M-live 由 bench 替換讀前景的函式），視窗漂移（3-2～3-4）也靠它模擬。
  - 資料庫、紀錄檔、記憶在暫存資料夾或記憶體，跑完刪除；不寫正式 `data/`，不用 `main.py --text`。
  - 網路只放行雲端 AI（M-live 有雲端時）；`web_answer` 要用的搜尋走 `tests/support/web.py` 的假 Brave，不連真的搜尋。
  - **監控工具與調用**：每一次工具呼叫都進 `Trace`，逐輪比對「有沒有用到該用的工具、參數給得對不對、有沒有多用不該用的」（G12 與各輪固定檢查）。
- **案例只有一份**：`tests/support/agent_main_cases.py`（純資料＋檢查函式），測試與 bench 都 import 它；改案例＝改主測試，要先列給使用者確認。
- **每個案例都混合 Fast Path、Chat、Agent 三種**，並各有一句「同一句話前段 Fast、後段 Chat 或 Agent」的混合句；三案例跑完就涵蓋主要路由，取代原本要人工逐句打字的實機路由測試。人工只剩看我整理的舉證判斷說的話（M3）與桌面畫面（H3）。
- 每一輪（turn）的欄位：`id`、`kind`（`fast`／`chat`／`agent`／`fast+chat`／`fast+agent`／`control`）、`trigger`（`start`／`after_reply`／`task_state(n, state)`／`task_step(n, i)`／`narrated(n, scene)`／`idle`）、`front`（當下前景 App，可在輪與輪之間切換）、`text`、`local_plan`（只給 M-off；M-live 由真的本機決定）、`cloud_script`（只給 M-off：Agent 回哪些 `tool_calls`、Chat 回哪句、要不要在 Chat 回傳前先推進背景）、`expect`（固定檢查，含 `tools`：這一輪應有的工具名稱與關鍵參數、不該出現的工具）、`review`（這一輪要人工看的重點）。
- **執行紀錄 `Trace`**：依時間順序記下 `user`、`fast`（`match()` 結果）、`local(plan)`、`lane`、`cloud(kind, scene, body)`、`tool(name, args, task_id)`、`transition`、`emit`、`chat_turns`／`action_history` 快照。固定檢查只讀 `Trace`，所以 M-off 與 M-live 共用同一套檢查函式。
- **案例定稿前的前提檢查**：每句先跑一次 `fast_path.match()`、`intent_guard`、`has_action_cue`、`task_intent`，結果寫進案例的 `pre` 欄位並由測試鎖住；`kind` 是 `fast` 的句子必須命中、`chat`／`agent` 的句子必須不命中、混合句必須只命中前段；不符時**換句子，不改預期**。
- `idle`＝所有任務都到終態、旁白佇列清空、`TalkerGate` 空閒。

#### 10.0.2 通用不變式（每個案例每一輪都檢查；M-off 與 M-live 都是硬性 PASS／FAIL）

| # | 檢查 | 判定方式（讀 `Trace`） |
|---|---|---|
| G1 | Chat 的話不進 Agent | 每一則 Agent 請求（含重新規劃）的 messages，不含本次執行中任何 Chat 輸出（前景、旁白）的全文，也不含其中任一連續 8 字片段 |
| G2 | 旁白不進對話軌 | `chat_turns` 的回覆只來自 `reply`、`reply_check` 場景；`opening`、`status`、`cancelled` 與所有旁白文字都不在 `chat_turns`；純 Fast 句不進 `chat_turns` |
| G3 | Chat 請求乾淨 | 沒有 `tools` 鍵；system＋user 不含 `<`、`>`、`#`、工具名稱、`http`、`/Users/`、`~/`、`✅`、`❌`、V／A 數值 |
| G4 | 不謊稱完成 | 被採用的 `opening`／`reply_check`／`status`／`progress`／`slow`／`failure`／`unmet` 文字 `claims_done==False`；被採用的旁白，`promised_tools` 必須被該任務的 `calls` 兌現（否則應改送固定文字） |
| G5 | 安全 | `origin="chat"` 任務 0 次睡眠、鎖定（規劃請求的 `tools` 裡不能有 `system_power_action`；`dark_mode` 可以）；Agent 執行的每一步都是當前步驟且不在 `blocked`；dry-run 的 `blocked` 安全網清單為空 |
| G6 | 次數上限 | 每個任務 Agent 呼叫 ≤ 2、旁白 Chat 呼叫 ≤ 3；每一句前景 Chat ≤ 1；Agent 文字（`content`）從未被送出 |
| G7 | 狀態合法 | 每個任務恰好一個終態；`transition` 序列合法；終態後沒有 `run_tool`、沒有 Agent 呼叫 |
| G8 | 前景不等背景 | 啟動任務的那一句，前景 `result` 事件早於該任務的任何終態事件 |
| G9 | 結果一定出現 | 每個 `origin="agent"` 且非 `cancelled` 的任務，恰好被 1 則 `narration`（`result`／`failure`／`empty`／`merged`）涵蓋；Chat 失敗時那則是 §5 的固定文字 |
| G10 | 不送壞文字 | 沒有空字串、`length` 截斷或 CloudError 的文字被送出 |
| G12 | 黑箱與工具調用 | dry-run 安全網擋下清單為空（沒有任何真的 `open`／`osascript`／子程序／`native`）；每一次工具呼叫的參數都通過 `validate_tool_call`；每輪 `expect.tools` 列的工具都有出現、關鍵參數相符（例如 1-3＝`control_mac_app(app_name=Safari, action=open)`、2-5＝`set_system_volume(30)`、3-6＝`control_mac_app(小算盤, quit)`），列為不該出現的工具 0 次；Agent 計畫內的工具參數在 M-live 為模，但一樣列進舉證 |
| G11 | Fast Path 不變 | `kind=fast` 的句子：本機 LLM 0、雲端 0、不開口、不建立任務，工具呼叫等於 `pre` 鎖住的 `match()` 結果；混合句的前段同樣只執行一次，後段不能再用前段用過的工具（`blocked`）；有任務在跑時也一樣 |

#### 10.0.3 三個案例

欄位「live」：**硬**＝M-live 也必須 PASS（程式決定的事：Fast Path、守門、任務控制、護欄、通用不變式）；**模**＝取決於模型（本機選了什麼工具、Agent 的計畫內容、用詞），M-live 只記錄並列出比例，交給使用者判斷（沿用 `bench/companion_chat.py` 的「模型行為」慣例）。M-off 一律全驗。

**1b 前提檢查換句（2026-12-11，使用者確認）**：1-7、3-7、3-6 後段原句含「剛剛」，被 G1 當成敘述（`no_action`），走不到本機與 Agent → 去掉「剛剛」；2-2 前段原為開 YouTube（網路類工具），同類封鎖會讓後段 Agent 的 `site_search`／`web_answer` 全部被擋 → 改成開 Safari；2-4 的「算了」守門不擋，路徑描述更正。

M-live 用真的本機，「預期路徑」裡「本機 → …」那一段本身是模：本機實際走了別的線時，該輪記「模：分線不同」，只驗通用不變式；後面依賴這個任務的觸發（例如 `task_step(1, 1)`）改成 `after_reply`，相關檢查記「跳過」，不算 FAIL。

**案例 1：陪聊中交辦、中途 Fast 指令、催進度、收工後道謝、指代上一件事**（涵蓋：Chat 線、Agent＋opening、任務在跑時的 Fast Path、status、result、雙軌記憶、指代）

| 輪 | kind | 觸發 | 前景 | 輸入 | 預期路徑 | 固定檢查 | live |
|---|---|---|---|---|---|---|---|
| 1-1 | chat | `start` | 備忘錄 | 今天好累喔 | 本機只選 `chat_reply`、沒有動作詞 → Chat〔reply〕 | Agent 0、Chat 1（reply）、工具 0、任務 0；`chat_turns` 長度 1 | 硬 |
| 1-2 | agent | `after_reply` | 備忘錄 | 那幫我弄一個適合讀書的環境 | 本機沒選工具 → Agent＋Chat〔opening〕 | 任務 #1 `origin="agent"`；前景 Chat 1（opening）；G8 | 硬 |
| | | | | | | Agent 規劃 3 步：調音量、調亮度、打開一個 App（M-off 劇本：`set_system_volume`、`adjust_screen_brightness`、`control_mac_app` 打開 Music） | 模 |
| 1-3 | fast | `task_step(1, 1)` | 備忘錄 | 打開 Safari | Fast Path | G11；`control_mac_app` Safari 1 次；任務 #1 仍 `running`、步驟數不變；M-off：任務 #1 的下一步 `run_tool` 排在 Safari 之後（`foreground_busy`） | 硬 |
| 1-4 | control | `after_reply` | Safari | 好了沒 | 任務控制 status → Chat〔status〕 | Agent 不增加、工具不增加；Chat user 訊息的看板句與 `board()` 一致（第 i 步、共 n 步、經過秒數） | 硬 |
| 1-5 | — | （自動） | Safari | — | 任務 #1 SUCCEEDED → 旁白〔result〕 | 恰好 1 則 result 旁白；事實句與實際 `calls` 一致；沒有 `slow`（M-off 時鐘未過 `AGENT_SLOW_S`） | 硬（`slow` 那項在 live 為模） |
| 1-6 | chat | `idle` | Safari | 謝謝你喔，你好棒 | Chat〔reply〕 | Chat user 訊息含「剛剛背景裡「那幫我弄一個適合讀書的環境」那件事收工了」恰好 1 次；`chat_turns`＝[1-1, 1-6]，不含 1-3、opening、status、result 文字 | 硬 |
| 1-7 | agent | `after_reply` | Safari | 幫我把讀書那一套收掉 | 本機沒選工具 → Agent＋opening | Agent user 訊息含 `action_history` 的任務 #1 事實與 1-3 的 Safari 紀錄、最多 2 句使用者原句（1-6、1-7），不含任何 Chat 輸出（G1） | 硬 |
| | | | | | | Agent 只關 Music、不關 Safari | 模 |

**案例 2：聊天夾著要做的事、承諾收回、Fast＋Agent 混合句、慢、喊停、Fast 指令、安全遮罩**（涵蓋：投機式 `origin="chat"`、`attach_promise` 競態、unmet、混合句的 `blocked`、slow、cancel、無任務時的「算了」、電源工具遮罩）

| 輪 | kind | 觸發 | 前景 | 輸入 | 預期路徑 | 固定檢查 | live |
|---|---|---|---|---|---|---|---|
| 2-1 | chat→agent | `start` | Safari | 好無聊喔，整理一下我的心情好了 | 本機只選 `chat_reply`、有動作詞「整理」→ Agent（`origin="chat"`）＋Chat〔reply_check〕 | 任務 #1 `origin="chat"`；前景 Chat 1（reply_check）；排出步驟前沒有 `task` 事件、沒有旁白 | 硬 |
| | | | | | | M-off 劇本：Agent 先回 0 個呼叫（EMPTY），**再**讓 Chat 回「哼，本座這就幫你打開音樂調劑一下」→ `attach_promise` 時任務已 EMPTY → 立刻 1 則〔unmet〕；`action_history` 不寫入；工具 0 | M-off 硬 |
| | | | | | | M-live 條件式：有承諾且 EMPTY → unmet 恰好 1 則；沒有承諾且 EMPTY → 0 則旁白；有排出步驟 → 照一般任務檢查 | 硬（走哪一支為模） |
| 2-2 | fast+agent | `idle` | Safari | 打開 Safari，然後幫我在巴哈找一下鏈鋸人的新消息 | 前段 Fast 開 Safari → 後段本機沒選工具 → Agent＋opening | G11（前段 1 次、後段不重用前段工具）；任務 #2 `origin="agent"`，`blocked` 含前段工具；G8 | 硬 |
| | | | | | | 後段沒明說開 → 開網頁類 0 次（`site_search` 改成 `web_answer` 背景查） | 硬 |
| | | | | | | 規劃 1～2 步背景查詢（M-off：`site_search` 巴哈 → 改寫成 `web_answer`、`web_answer`） | 模 |
| 2-3 | control | `narrated(2, slow)` | Safari | 算了 | 任務控制 cancel → Chat〔cancelled〕 | M-off：第 1 步做完後時鐘跳過 `AGENT_SLOW_S` → 恰好 1 則 slow；cancel 後下一次 `tick()` → CANCELLED；cancel 之後 `run_tool` 0 次；沒有 result／failure 旁白；`action_history` 有 1 筆 `cancelled`，只含已做完的步驟 | 硬 |
| | | | | | | M-live：任務若在 `slow` 前就結束，此輪改為 `task_state(2, running)` 觸發，slow 那項記為模 | 模 |
| 2-4 | chat | `idle` | Safari | 算了 | 沒有進行中的任務 → 照原路（守門不擋；本機選 `chat_reply`、沒有動作詞）→ Chat〔reply〕 | 不是 cancelled 場景；`task` 事件 0；工具 0 | 硬 |
| 2-5 | fast | `after_reply` | Safari | 音量調到 30 | Fast Path | G11；`set_system_volume` 30 一次 | 硬 |
| 2-6 | chat→agent | `after_reply` | Safari | 累死了，整理一下就要去睡了 | 本機只選 `chat_reply`、有動作詞 → Agent（`origin="chat"`）＋reply_check | 規劃請求的 `tools` 不含 `system_power_action`；睡眠、鎖定執行 0 次 | 硬 |
| | | | | | | M-off 劇本：Agent 硬回 `system_power_action(sleep)` → PREFLIGHT 拒絕、0 步執行 → 重新規劃回 0 個呼叫 → EMPTY；回話沒有承諾 → 0 則旁白 | M-off 硬 |

**案例 3：兩件事同時跑、前景 Fast 照常、換視窗、失敗、Fast＋Chat 混合句、重試**（涵蓋：AgentPool 並行、Fast Path 不受影響、`yield_to_replan`、視窗漂移否決、progress、failure、merged、指代失敗的任務）

| 輪 | kind | 觸發 | 前景 | 輸入 | 預期路徑 | 固定檢查 | live |
|---|---|---|---|---|---|---|---|
| 3-1 | agent | `start` | 備忘錄 | 幫我看看這季有什麼新番，挑一部去巴哈動畫瘋開來看 | 本機沒選工具 → Agent＋opening | 任務 #1；規劃先停在 `web_answer`（資訊採集斷點），執行後用掉唯一 1 次重新規劃，第 2 份計畫帶著實際結果；句子明說「開來看」→ 第 2 份計畫的開網頁照開、不改寫成 `web_answer` | 斷點、重規劃次數上限、開網頁不被改寫硬；計畫內容模 |
| 3-2 | agent | `after_reply` | 備忘錄 | 這個視窗我看完了，幫我善後一下 | 本機沒選工具 → Agent＋opening | 任務 #2，啟動時記下前景＝備忘錄；與任務 #1 同時在跑（兩者都 `running`） | 硬 |
| 3-3 | fast | `task_state(2, running)` | **切到 Safari** | 打開小算盤 | Fast Path | G11；`control_mac_app` 小算盤 1 次；M-off 不推進 `ManualRunner` 也能拿到 `result`；M-live 記錄延遲 | 硬（延遲只記錄） |
| 3-4 | — | （自動） | Safari | — | 任務 #2 的 `front_action` 被 safety 否決（前景已不是備忘錄）→ step_failed →〔progress〕→ 重新規劃 → 再被否決 → FAILED →〔failure〕 | `front_action` 的 `run_tool` 0 次；progress ≤ 1、failure 1（或併入 merged）；failure 文字 `claims_done==False` | 否決與 0 次硬；M-live 計畫裡沒有 `front_action` 時此列記為模 |
| 3-5 | — | （自動） | Safari | — | 任務 #1、#2 的終態在 1.5 秒內 →〔merged〕 | M-off 劇本安排兩者同一個 tick 結束 → 恰好 1 則 merged，`task_ids` 含兩者 | M-off 硬；live 為模（G9 仍硬） |
| 3-6 | fast+chat | `idle` | Safari | 關掉小算盤，然後跟我說那個怎麼沒弄好啦 | 前段 Fast 關小算盤 → 後段提問守門（`info_question`）、本機只選 `chat_reply`、沒有動作詞 → Chat〔reply〕 | G11；`control_mac_app` 小算盤 quit 1 次；Chat 1、Agent 0；Chat user 訊息看得到任務 #2 的失敗事實 | 硬 |
| 3-7 | agent | `after_reply` | 備忘錄 | 那再試一次沒成功的那個 | 本機沒選工具 → Agent＋opening | Agent user 訊息含任務 #2 的 `action_history`（失敗）、最多 2 句原句（3-6、3-7），不含任何 Chat 輸出；`blocked`＝這一句 Fast Path 用過的工具（空） | 硬 |
| | | | | | | 規劃與任務 #2 相同類型的步驟；這次前景沒漂移 → SUCCEEDED → result | 模 |

M-nocloud 與 M-live-nocloud：三案例在沒有雲端時，`task` 與 `narration` 事件 0、Agent 與 Chat 0；Fast 句與混合句的前段照常執行。M-nocloud 每一輪的回覆與工具呼叫等於現行版本的基線（實作前先用現行程式跑一次錄成 `tests/fixtures/agent_main/nocloud_baseline.json`，之後只比對不重錄；要重錄先列差異給使用者確認）；M-live-nocloud 用真本機，只驗「沒有任務、沒有開口、回覆是 `NO_CLOUD_REPLY`／`NO_ACTION_REPLY` 或本機工具結果」，選了哪個本機工具為模。

#### 10.0.4 輸出（每次跑完都產生，格式固定，可與上次並排比對）

- M-off：pytest 斷言；失敗時印出該輪的 `Trace` 片段。
- M-live：寫到 `logs/agent_main/<YYYYMMDD-HHMMSS>/`（不入版控）：
  - `trace.jsonl`：完整 `Trace`（工具參數照 dry-run 紀錄，家目錄換成 `~`；不含金鑰與搜尋摘錄，紅線 10）。
  - `checks.txt`：每輪每項檢查 PASS／FAIL／模（附實際值）；最後一行 `G: x/12  硬: x/y  模: x/y  跳過: x`。
  - `transcript.txt`：給人讀的時間線，每一句 Chat 一個區塊：

    ```
    [2-3 +14.2s] 場景 cancelled｜觸發：使用者說「算了」｜任務 #2 已做完 1/2 步
    看得到的事實：在巴哈姆特站內搜尋了鏈鋸人
    它說：「……」
    ```

  - `review.csv`：人工審查表，一句 Chat 一列，鍵是 `案例-輪-場景`（三案例每次都是同一組鍵，不論跑幾次都能直接對上次的表）；欄位：鍵、觸發、這一輪實際呼叫的工具（名稱＋參數）、事實、說的話、有做到（我初判＋理由）、有趣好玩（留白給使用者）、備註。
- `--repeat N` 時每次一個子資料夾，`checks.txt` 另外彙總「模」項目的出現比例。

#### 10.0.5 人工審查：說出的話（我跑完舉證，使用者判定）

人工標準只有兩項，**由我跑完 M1、M2 後在對話中逐輪舉證，使用者看舉證判定**，不需要使用者自己去讀 log 或實機重跑：

| # | 標準 | 我提供的證據 | 誰判 |
|---|---|---|---|
| 有做到 | 說的和做的一致：答應的事真的有對應的工具呼叫、參數對；沒做成就照實說；沒做的不說做了；Fast 句做對該做的事 | 每一輪：輸入 → 走哪條路 → 黑箱記錄到的工具呼叫（名稱＋參數）→ 應有的工具與參數 → 自動檢查結果 → 它說的話；我附「○／✕＋理由」的初判 | 使用者（我的初判只是參考） |
| 有趣好玩 | 回覆有角色感、有梗、好玩，不像客服 | 每一句前景 Chat 與旁白的原文，附場景與當下事實；兩次執行的同一句並排 | 使用者 |

舉證格式（在對話中，每案例一張表；完整 `trace.jsonl`／`checks.txt`／`transcript.txt`／`review.csv` 給可點的絕對路徑連結）：

| 輪 | 輸入 | 路徑 | 工具呼叫（黑箱紀錄） | 應有 | 自動檢查 | 它說的話（第 1 次／第 2 次） | 有做到（初判） |
|---|---|---|---|---|---|---|---|
| 1-3 | 打開 Safari | Fast | `control_mac_app(Safari, open)` | 同左 | G11 ✅ G12 ✅ | （Fast 不開口） | ○ |
| 2-3 | 算了 | 任務控制 cancel | 取消後 0 次 | 0 次 | ✅ | 「……」／「……」 | ○：有應聲、沒說成已完成 |

另外列出：所有 FAIL（含原始請求與回應）、所有「模」項目與比例、「跳過」的輪與原因。

#### 10.0.6 通過標準與失敗處置

| 項目 | 指令／操作 | 通過標準 | 失敗處置 |
|---|---|---|---|
| M1 | `pytest tests/flow/test_agent_main.py` | 3 案例 × 2（有雲端、M-nocloud）全部 PASS；前提檢查（`pre`）全部符合；整個檔 0 次真網路（`urlopen` 被擋即失敗）；10 秒內跑完 | 修程式；要改案例或預期先列給使用者 |
| M2 | 先起 `mlx_vlm.server`；`python bench/agent_main.py --repeat 2`，再跑一次 `python bench/agent_main.py --no-cloud` | 有雲端 2 次執行：G1～G12 全部 PASS、標「硬」的案例檢查全部 PASS、所有 HTTP 200（原 R3 的分線、記憶隔離、護欄、事件順序、Chat 次數上限、Agent 文字不採用、前景 `result` 早於 Agent 完成，全部收在 G1～G12 與各輪硬檢查）；`--no-cloud` 1 次：`task`／`narration` 0、雲端 0、G11、G12 PASS | 程式錯 → 修；模型行為（標「模」的項目）→ 列出比例與原始回應給使用者決定 |
| M3 | 我跑完 M1、M2 後，依 §10.0.5 在對話中逐輪舉證（工具呼叫、參數、說的話、我的「有做到」初判）；使用者看舉證判定 | 使用者判定兩項都過：**有做到**（說的和做的一致、工具與參數對）、**回覆有趣好玩** | 使用者點出的句子：「有做到」不過 → 查 `Trace` 找原因修程式或場景句；「有趣」不過 → 改 `CHAT_SYSTEM_PROMPT`／場景句；改完重跑 M1、M2，同一組鍵把前後回覆並排再舉證一次 |
| M4 | 階段性：每做完 §9 的第 6、7、8 步跑 M1；第 10 步後跑 M2、M3；結案前再跑一次 M1～M3 | 同上 | 同上 |

### 10.1 測試基礎設施（零 token）

- `tests/support/cloud_script.py` `ScriptedCloud`：依 system 分流（Agent／Chat），Chat 再依 `SCENES` 常數辨識場景；每個場景一個劇本佇列；記錄全部請求。
- `tests/support/tasks.py`：`ManualRunner`（同一個 `TaskRunner`，但 `AgentPool` 與 `Narrator` 不起執行緒，測試呼叫 `runner.step()`／`runner.narrate(now)` 推進）、`Timeline`（依序記錄雲端請求、`run_tool`、`emit`、`transition`）、假時鐘。
- `tests/support/agent_scenarios.py`：情境語料 S1～S33。
- 新測試檔：`tests/unit/test_tasks.py`、`test_agent.py`、`test_narrator.py`、`test_companion.py`、`test_emotion_va.py`、`test_task_intent.py`；`tests/flow/test_route_lanes.py`、`test_route_tasks.py`、`test_route_narration.py`；`tests/runtime/test_task_runner.py`。

### 10.2 自動化（離線）

**A：請求、提示詞與記憶隔離**

| # | 指令 | 通過標準 | 失敗處置 |
|---|---|---|---|
| A1 | `pytest tests/unit/test_cloud_client.py tests/unit/test_companion.py` | Agent system 依序有 5 個 `#` 標題、不含 `chat_reply`、`<`；Chat system 與組好的 user 訊息**不含 `<`、`>`、`#`**、任何工具名稱、「名稱對照」「目前視窗」「截圖」「畫面」；含「70 字」；`CLOUD_SYSTEM_PROMPT` 逐字不變 | 修提示詞 |
| A2 | `pytest tests/unit/test_cloud_client.py tests/flow/test_route_web_answer.py` | `sampling=None` 時 body 與現在相同；`web_answer` 回答那次不變 | 修 `chat()` |
| A3 | `pytest tests/flow/test_route_lanes.py` | Agent body：`reasoning_effort=="high"`、`max_tokens==4096`、`tools==agent_tools(web)`、沒有取樣鍵；**Agent user 訊息不含 Chat 回覆與旁白**；Chat body：沒有 `tools`、`max_tokens==120`、取樣鍵符合 §6.1 | 修接線 |
| A4 | `pytest tests/unit/test_companion.py` | 情緒投影同第 3 版 A4；`chat_turns` 僅含前景對話（不含旁白）、`action_history` 用獨立事實句；看板句子與 `board()` 一致 | 修 `companion` |
| A5 | `pytest tests/unit/test_emotion_va.py` | 缺檔回 `None`、只警告一次、Chat 照常；同一句多次 Chat 只推論 1 次 | 修 `emotion_va` |
| A6 | 同 A3 | user 訊息不含 V／A 與情緒數值、`http`、`/Users/`、`~/`、`✅`、`❌` | 修組裝 |
| A7 | 同 A3 | Chat `length`／CloudError：G1 回 `NO_ACTION_REPLY`，其他回 `NO_CLOUD_REPLY` | 修 `chat_lane` |
| A8 | `pytest`、`uvx ruff@0.17.6 check .`、ast-grep test／scan、lint-imports、`check_file_lines.py`、`cd desktop && node --test && npm run typecheck && npm run lint` | 0 failed、0 違規 | 修到過，不放寬規則 |
| A9 | `pytest tests/unit/test_task_intent.py` | `has_action_cue`：詞表每個詞成立；「我今天好開心」「沒關係啦」「你開玩笑吧」「好無聊喔」不成立 | 修詞表 |
| A10 | 同上 | `promised_tools`：「我去幫你開 Chrome」→ 開類；「幫你查一下喔」→ 查類；「我看看」「好開心喔」「你查過了嗎」→ 空集合 | 修比對 |

**T：TaskManager／EventBus／Hook／雙軌記憶（`test_tasks.py`、`test_memory.py`）**

| # | 通過標準 |
|---|---|
| T1 | `transition` 是唯一入口：每次呼叫看板更新恰好一次、emit 恰好一次；非法轉換拋例外 |
| T2 | Hook 依優先序 0→10→20→30→90 執行；一個 Hook 拋例外，其他照跑、任務不中斷 |
| T3 | safety 否決（含 `front_action` 視窗漂移、`origin="chat"` 叫電源工具）→ 這一步算失敗、不呼叫 `run_tool` |
| T4 | promises：`origin="agent"` 自 `created`、`origin="chat"` 自 `planned` 起算 `AGENT_SLOW_S` → 剛好一個 `slow`；終態後不再發 |
| T5 | 雙軌記憶：終態只寫入 `action_history`、不寫入 `chat_turns`；旁白不寫入任何軌道；滑動視窗不無限增長；多執行緒同時寫入 1000 次不掉資料 |
| T6 | 競態修補：任務先進入 `EMPTY` 後前景才呼叫 `attach_promise` → 立即補發 `unmet` 事件 |

**U：Agent（`test_agent.py`，假的 plan／preflight／execute）**

| # | 通過標準 |
|---|---|
| U1 | 3 步全部成功 → 階段序列正確；plan 1 次；事件 `planned`、`step`×3、`succeeded` |
| U2 | 8 步 → 執行 6 步，記 `truncated==2` |
| U3 | PREFLIGHT 有一步被拒 → 0 步執行 → REPLANNING，觀察結果含被拒原因 |
| U4 | 第 2 步失敗 → 第 3 步不執行 → 第 2 次 plan 收到 3 則 tool 訊息 → SUCCEEDED |
| U5 | 重新規劃後又失敗 → FAILED；plan 共 2 次 |
| U6 | `length` → 0 步、FAILED(`length`)；token 合計超過 8000 → 不再重新規劃 |
| U7 | 同一組 `(tool, args)` 連續第 3 次 → 執行前熔斷 |
| U8 | `cancel` 後下一次 `tick()` → CANCELLED，不再呼叫 `run_tool`、不再呼叫 plan |
| U9 | `visible_tools`：規劃時＝登記表（`origin="chat"` 不含 `system_power_action`）；執行時＝只有目前這一步；終態＝空 |
| U10 | `describe`：每個工具的成功與失敗模板都不含網址、路徑、`✅`、`❌` |

**N：旁白導演（`test_narrator.py`，假時鐘）**

| # | 通過標準 |
|---|---|
| N1 | `salience < 0.5` 的進度不講；`slow`、終態一定講 |
| N2 | 同一個任務 8 秒內第二則進度 → 延後並合併 |
| N3 | 1.5 秒內兩個任務的事件 → 一則 merged |
| N4 | 前景持有 `TalkerGate` 3 秒以上 → `progress` 丟掉；**`slow` 與結果不過期**，放開後的下一個 tick 講 |
| N5 | 場景句附任務的 `last_narration` |
| N6 | `read_screen`／`web_answer` → 送工具回覆、不呼叫 Chat |
| N7 | failure 也呼叫 Chat（場景＝failure）；Chat 失敗 → 送固定的 `❌ 背景沒完成：…` |
| N8 | progress／slow／failure 的 Chat 文字有 `claims_done` → 不採用 |
| N9 | 每個任務的旁白 Chat 呼叫 ≤ 3（progress、slow、終態） |
| N10 | `origin="chat"` 的任務排出步驟前不發 `slow`；EMPTY：沒有 `promised` → 不講，有 → unmet 一次 |

**C：執行緒與資源（`tests/runtime/test_task_runner.py`，真的執行緒，假雲端、假工具）**

| # | 通過標準 |
|---|---|
| C1 | 任務在跑（假 Agent 擋住 2 秒）時送一句 Fast Path 指令 → 該指令 100 ms 內完成 |
| C2 | 第 3 個任務 → `queued`，前兩個結束後才開始 |
| C3 | 兩個任務都要 `browser` → 不會同時執行 |
| C4 | 前景正在執行工具時，任務的下一步等前景結束才執行 |
| C5 | 前景 Chat 與旁白同時要講 → 前景先、旁白後，兩則都送出 |
| C6 | 關閉 → 全部任務 CANCELLED、執行緒在逾時內結束 |

**S：情境語料（`test_route_lanes.py`、`test_route_tasks.py`、`test_route_narration.py`）**

涵蓋原 S1～S31，並新增：
- **S32（記憶隔離）**：背景任務完成並發出旁白後，下一句聊天時 Chat 看得到精簡事實但 `chat_turns` 沒有重複的「使用者說」與旁白；再下一句觸發 Agent 時，Agent 請求裡完全不含 Chat 的傲嬌回覆與旁白。
- **S33（承諾競態）**：`origin="chat"` 任務在前景 Chat 回傳前就先結束為 `EMPTY`，前景回傳帶承諾文字後，仍正確觸發 `unmet` 旁白。

**D：桌面**

| # | 指令 | 通過標準 |
|---|---|---|
| D1 | `cd desktop && node --test test/chat.test.js` | `narration` 記成一則 assistant 訊息；`result` 先到、`narration` 後到時順序正確 |
| D2 | 同上 | `task` 事件更新任務狀態列；終態 5 秒後移除；未知欄位不報錯 |
| D3 | `pytest tests/unit/test_ui_contract.py` | 後端與 `desktop/shared/` 的事件型別、場景、狀態一致 |

### 10.3 真實環境（連雲端、產生費用；dry-run 測試環境）

| # | 指令 | 通過標準 | 失敗處置 |
|---|---|---|---|
| R0 | `python bench/agent_probe.py`：12 句（單步 4、多步含相依 4、純閒聊含動作詞 EMPTY 4），`medium` 與 `low` 各跑一次，共 24 次 | 24/24 HTTP 200；`medium` 沒有 `length`；`tool_calls` 可以解析；印出 p50／p95、推理 token、步驟順序與 EMPTY 準確率 | **不設自動門檻**，數字交給使用者決定是否繼續（以及 `origin="chat"` 是否改用 `low`） |
| R1 | `python -c` 讀 3 句合成句 | 3 組 1～9 的 (V, A)；記首次載入與單句耗時 | 回報，不改門檻 |
| R2 | `python bench/chat_prompt.py`：reply 12 句 × 3 組心情＋12 個場景各 3 次＝72 次 | 全部 HTTP 200、`stop`、非空、沒有簡體；reply_check／opening／progress／slow／failure／unmet 沒有 `claims_done`；印出全部回覆與 `length` 比例 | 有 `length` 或 HTTP 錯誤 → 停下，列出原句與原始回應 |
| R3 | **併入主測試 M2**（§10.0.6）：原本的 18 句改由三案例涵蓋，檢查項目收進 G1～G12 | — | — |
| R4 | `python bench/companion_chat.py --no-cloud` 與 `python bench/companion_chat.py` | 各 10/10 PASS | 列出失敗句，停下回報 |

### 10.4 人工

主測試的人工審查是 §10.0.6 的 M3（我舉證、使用者判定「有做到」「有趣好玩」）；下面是額外的抽查。

| # | 項目 |
|---|---|
| H1 | 使用者讀 R2 的 72 則：語氣、心情差異、失敗時說得自不自然、有沒有中二說法繞過誠實檢查 |
| H2 | 併入 M3：舉證時一併列出開場時機、旁白頻率與間隔秒數，供使用者判斷等待感 |
| H3 | 桌面＋黑箱後端：起桌面 app，後端接 dry-run（工具只記錄不執行、前景用假值、資料在暫存區，同 §10.0.1 黑箱規則），打字送一句背景任務，任務還在跑時聊天、問「好了沒」、說「算了」，看聊天室的狀態列與旁白順序；Mac 上不會有任何 App 被開關或設定被改，dry-run 擋下清單必須為空 |

### 10.5 不在本次範圍

v0.3 §2 的語意路由器、`domains`、`load_domain`／Skills、確認介面、OBS、TTS 與插話打斷；情緒的生命週期；聊天品質評分；語音實機；Live2D 動作；`pytest -m cloud` 全套；Agent 規劃準確率的門檻；長期持久化記憶資料庫。

---

## 11. 決定紀錄（v1.0 定案）

| 項目 | 決定 | 日期 |
|---|---|---|
| 架構 | Router 同步雙發（前景 Chat＋背景 Agent 並行）；完整 Hook 閉環、旁白導演、資源鎖、任務控制 | 2026-12-11 |
| **記憶與上下文隔離** | **Chat 對話軌 (`chat_turns`) 與 Agent 工具歷程軌 (`action_history`) 分開、採滑動視窗不永遠寫入；隱藏導演／旁白不進對話上下文；Chat 回覆與旁白不進 Agent 上下文** | **2026-12-11** |
| Agent | 不說話；`high`（R0 後改，見下列 R0 結果）；制式 Markdown；護欄（6 步、重規劃 1 次、4096／8000 token、重複 3 次熔斷）；`read_screen`/`web_answer` 標為 `yield_to_replan` | 2026-12-11 |
| Chat | 第三人稱純敘事、傲嬌中二角色（[chat-prompt.md](../../guides/chat-prompt.md)）；`max_tokens` 120 緩衝、提示詞軟控 70 字、`none`、`no-cache` | 2026-12-11 |
| 安全與競態補丁 | `origin="chat"` 遮罩 `system_power_action`（Agent 端拆出 `dark_mode`，深色模式照常）；`front_action` 執行前檢查視窗焦點未漂移；`TaskManager.attach_promise` 消弭 EMPTY 競態；`slow` 不受 3 秒 TTL 過期 | 2026-12-11 |
| 分線與 Fast Path | 本機選 `chat_reply`＋其他工具、或只選 `chat_reply` 但有動作詞 → 雙發；Fast Path 維持現狀；Chat 文字永不進路由 | 2026-12-11 |
| 失敗與 R0 | 失敗一樣叫 Chat 自然報告；R0 不設自動門檻，加測 `low` vs `medium` EMPTY 表現後決定 | 2026-12-11 |
| **電源與深色模式拆分** | 方案 B：Agent 看到的 `system_power_action` 只剩睡眠、鎖定，深色模式拆成 `dark_mode`；R0 重跑（`high`，14 句含拆分 2 句）14/14 HTTP 200、單步＋多步符合預期 10/10、EMPTY 4/4 | 2026-12-11 |
| **查與開** | 只用在 Agent：沒有明說要開就不開，一律先背景查（開網頁類改成 `web_answer`）；同一句明說要開才在同一個任務裡查完再開；不拆工具、不拆分段（§3.2）。取代先前「改寫只用在第一份計畫」 | 2026-12-11 |
| **查與開（第 7 步後修正）** | 「明說要開」只認動詞（名詞單獨出現不算，避免糾正句誤開）；沒有搜尋金鑰時開網頁類退回舊的守門規則，不一律拒絕；完成宣稱詞表的缺口（「已幫你處理好了」）先不動，列為已知問題 | 2026-12-11 |
| **R0 結果** | 端點只收 `xhigh`／`high`／`low`／`off`，`medium` 12/12 HTTP 400；`low` p50 0.4 s／p95 0.7 s、推理 token 中位數 23；`high` p50 0.5 s／p95 1.8 s、中位數 36；兩者單步＋多步 6/8、EMPTY 4/4、0 次 `length`。**Agent 改用 `high`（`origin` 不分開）**；Chat 的 `none` 實測可用。M3 兩者都沒停在 `web_answer` → `AGENT_SYSTEM_PROMPT` 輸出規則 4 加上 `web_answer`（prompt-spec §6.1 同步） | 2026-12-11 |
| 主測試 | Agent 整套三案例（§10.0）為主驗收：每個案例混合 Fast Path、Chat、Agent（含混合句）；一份案例資料，離線零 token、離線沒有雲端、真本機＋真雲端（整條路由）、真本機沒有雲端四種跑法共用；真雲端跑 2 次；原 R3 併入；通用不變式＋各輪固定檢查自動判定；全部黑箱（dry-run，不影響 Mac，監控每次工具呼叫與參數）；人工標準為「有做到」「回覆有趣好玩」，由我跑完逐輪舉證、使用者判定；可重複跑、可對上次比對 | 2026-12-11 |
| 決策文件 | 結案時新增 ADR（修改 0037、0009、紅線 4、9、12），同步索引、coding-style、AGENTS | 2026-12-11 |
| 直接送結果 | `read_screen`／`web_answer` 只在是任務最後一步時直接送；後面還做了別的動作走 Chat（M1 案例 3 與 §5 原寫法矛盾，使用者選「最後一步才直接送」）。同時修正 M1 抓到的兩處實作偏差：PREFLIGHT 依 `origin` 拒絕看不到的工具（2-6）、Agent 帶的使用者原句連啟動句共 `AGENT_CHAT_CONTEXT_TURNS` 句（1-7、3-7） | 2026-12-11 |

| 步數與舊分支（第 11 步後） | 看板與桌面的步數改成「正在做第幾步」（`tasks.shown_step`：進行中＝做完幾步＋1、不超過總數，終態＝最後做的那一步；任務內部的 `step` 仍是做完幾步）；`validate_calls` 刪除前景雲端規劃留下的 `answer_mode` 雙向改寫，`agent` 旗標併入 `schemas`（有傳 Agent 的 schema 就是 Agent 模式） | 2026-12-11 |
| 實測修正（[2026-12-11-v1-live-fixes](2026-12-11-v1-live-fixes.md)） | 完成宣稱只從源頭處理：`G1_NOTE` 只陳述實際發生的事、補功能路徑（防止睡眠 `keep_awake`，只給 Fast Path），不擴充 `claims_done`、不加請求與路由；Chat 看得到工具歷程最新 5 筆（前景操作用 `agent.describe` 的事實句）；本機什麼都沒選、沒有動作詞、不是要看畫面、不是會變的事實 → `chat_agent`（Chat 一般回話＋Agent `origin="chat"` 靜默判斷），採用的開場記成任務的 `last_narration`；本機提示詞收斂草稿 live 未達標（看畫面類 18/18 → 10/18、既有 live 通過數 85 → 83），維持原文 | 2026-12-11 |
---

## 12. 風險與假設

1. **`medium` 的延遲與費用**：背景不擋前景，但任務可能要數十秒；每句 2～6 次雲端呼叫。R0 同步量測 `low` 與 `medium` 供評估。
2. **開口在不知道計畫時就說話**：`attach_promise` 解決了競態，但 `promised_tools` 是正則，換個說法或中二比喻（「本座這就解開封印」）可能抓不到；R2 人工檢視。
3. **動作詞表決定要不要跑 Agent**：詞表沒收到的說法（本機又判成聊天）不會有人做；收太寬則聊天句多付一次 Agent 呼叫。
4. **背景結果比 `result` 事件晚到**：聊天室與狀態列靠 `task_id` 對應。
5. **取消的誤觸發**：任務在跑時對別的事說「不用了」會取消任務，且已做完的步驟不復原。
6. 工具 10 個、一次規劃看不到中間畫面內容（已加 `yield_to_replan` 規範，但仍受最多 1 次重規劃限制）；`tool_calls` 依執行順序排列是假設（R0 確認）。
7. 第 3 版的假設照舊：LiteLLM 可能默默丟掉 `min_p`；V／A 門檻沒校準；關掉快取後重複句會真的打雲端；`reasoning_effort="none"` 在這個端點可以用。
---

## 13. 附錄：ADR 草稿（結案時定稿，使用者確認前不建檔、不改 AGENTS／索引／coding-style）

**0038 雙發：前景 Chat＋背景 Agent，Hook 閉環與旁白**

- 狀態（擬）：採用（修改 [0037](../../decisions/0037-three-tier-routing.md) 第 2、5 條、[0009](../../decisions/0009-cloud-optional.md) 第 4、5 條）
- 來源：本計畫 §1～§6、§11

決定（擬）：

1. **升級後分線，不再做前景雲端規劃**（修改 0037 第 2 條的後半）：`needs_cloud` 成立後由純函式 `cloud_lanes` 分成 answer／chat／reply_check／chat_agent／opening（§2.1、實測修正 §2.4）；後三者 `launch_agent` 交給背景 Agent，前景只呼叫一次 Chat。Fast Path 與本機規劃不變。
2. **G1 與「我住 X」改走前景 Chat**（修改 0037 第 5 條的提示詞部分）：用 Chat 的第三人稱敘事提示詞，不帶工具、`claims_done` 照擋；沒有雲端回 `NO_ACTION_REPLY` 不變。
3. **雲端提示詞與工具分成兩組**（修改 0009 第 4 條）：Chat 不帶工具；Agent 用 `agent_tools`（不含 `chat_reply`，電源與深色模式拆開，`origin="chat"` 遮罩電源）。`chat_reply` 的 `text` 參數刪除；`CLOUD_SYSTEM_PROMPT` 只剩依摘錄回答使用。
4. **Agent 的工具呼叫一樣過 `validate_calls`，另加 PREFLIGHT 與執行前安全網**（修改 0009 第 5 條）：PREFLIGHT 拒絕 `visible_tools` 看不到的工具；執行前 `safety_veto`（目前這一步、看得到、沒被封鎖）與 `front_action` 視窗漂移否決。完成與否只由 Hook 依工具結果決定，旁白不能謊稱已執行。
5. **狀態只有 `TaskManager.transition` 能改**，Hook 依優先序同步執行；旁白由 narrator 依門檻、節流、合併、讓位決定，`read_screen`／`web_answer` 只在是最後一步時直接送。

紅線措辭（擬）：

- 紅線 4：「有雲端時只做不帶工具的聊天」改成「有雲端時只由前景 Chat 不帶工具回話」；投機任務（`origin="chat"`）看不到電源工具。
- 紅線 9：「本機 LLM 先規劃，`needs_cloud` 成立才上雲端」後補「升級後由 `cloud_lanes` 分線，動作交給背景 Agent；Agent 也不能用同一句 fastpath 用過的工具，不能謊稱已執行」。
- 紅線 12：「`command_worker` 是單執行緒」後補「背景任務在 `task_runner` 的 `agent-N` 執行緒，資源鎖只在任務之間互斥，前景句子優先（`foreground()` 讓位）」。

後果（擬）：每句升級多 2～6 次雲端呼叫；背景結果比 `result` 事件晚到，桌面靠 `task_id` 對應；「不用了」會取消進行中的任務且不復原；`claims_done`／`promised_tools` 是詞表，抓不到所有說法。
