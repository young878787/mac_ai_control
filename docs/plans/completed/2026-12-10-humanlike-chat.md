# 計畫：前景 Chat＋背景 Agent（Hook 閉環、旁白、有情緒的對談）

- 日期：2026-12-10；第 5 版 2026-12-11（收斂成完整版：Agent 在背景跑、Chat 同時聊天、Hook 閉環、任務查詢與取消的新路徑；Chat 提示詞改為純敘事、不用 XML）；第 6 版 2026-12-11（Chat 角色改為傲嬌中二，提示詞全文移到 [chat-prompt.md](../../guides/chat-prompt.md)）
- 狀態：**已被 [v1.0 計畫](v1_0_chat_agent.md) 取代，隨 v1.0 結案（2026-12-12）**；留作設計背景，決策見 [ADR 0039](../../decisions/0039-chat-agent-dual-track.md)
- 參考（只讀）：`ai_vt_v0_3.md`（已刪除，最後版本在 commit `f802512`：`git show f802512:docs/plans/active/ai_vt_v0_3.md`）全文（Talker-Reasoner、ThinAgentFSM、TaskEvent／TaskManager／EventBus／Hook、旁白導演、零 token 測試）；`cmu_chat`（BERT V／A、取樣參數、提示詞規格）；`AI_VT_V2`（`mood_v1` 四情緒＋互動意願）
- 會修改的決策：[0037](../../decisions/0037-three-tier-routing.md) 第 2、5 條、[0009](../../decisions/0009-cloud-optional.md) 第 4、5 條、AGENTS 紅線 4、9、12 的措辭（結案時新增 ADR）

## 0. 目標

前景能一直聊天，背景同時跑 Agent，兩邊不互相卡住。

- **Chat（前景，Talker）**：這位助手是掌管這台電腦的角色（傲嬌可愛、中二、愛嘴炮但會認真關心），看得到背景每件事的狀態，用自己的話說出來：聊天、開場、進度、卡住、完成、失敗（電腦不爭氣也照實說）。提示詞是第三人稱的純敘事，不用 XML，不提工具，也不提讀畫面、讀前景這些輸入。
- **Agent（背景，Reasoner）**：一次規劃出可以直接執行的步驟，Python 一步一步執行，配三道護欄；thinking 用 `medium`，提示詞是制式的 Markdown；不說話。
- **Hook 閉環**：所有狀態變化只走 `TaskManager.transition()`，經 EventBus 依優先序觸發 Hook（安全、看板、承諾、記憶、旁白）。旁白再叫 Chat 開口，結果寫回對話記憶，下一句話就看得到。

沒有雲端時，行為與現在逐字相同（北極星）。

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
    LA --> C2["前景 Chat：開場，或回話兼開場"]
    LA --> Q["背景 AgentPool（最多 2 個並行）"]
    Q --> FSM["ThinAgentFSM.tick()<br/>PLANNING → PREFLIGHT → EXECUTING ⇄ REPLANNING → 終態"]
    FSM --> TM["TaskManager.transition()（唯一的狀態入口）"]
    TC --> TM
    TM --> BUS["EventBus.emit：依優先序執行 Hook"]
    BUS --> H0["safety 0：執行前否決"]
    BUS --> H1["board 10：UI task 事件＋tasks.jsonl"]
    BUS --> H2["promises 20：帳本、逾時就發 slow"]
    BUS --> H3["memory 30：終態寫進對話記憶"]
    BUS --> H4["narrate 90：交給旁白導演"]
    H2 -. "slow 事件" .-> TM
    H4 --> D["旁白導演<br/>門檻、節流、合併、TTL、讓位"]
    D --> T["Chat：旁白（背景執行緒）"]
    T --> UI["UI narration 事件"]
    H3 --> MEM["memory.STORE"]
    MEM --> U
```

執行緒：

| 執行緒 | 做什麼 | 會不會等 |
|---|---|---|
| `command_worker`（既有，單執行緒） | 每句話的路由、本機工具、前景 Chat、啟動任務 | **不等背景**；前景 Chat 期間持有 `TalkerGate` |
| `AgentPool`（新，`AGENT_MAX_CONCURRENT`＝2） | 每個任務一條，跑 `tick()` 到終態；第 3 個以後排隊（`queued` 事件） | 每一步執行前：前景正在執行工具（`foreground_busy`）就先讓前景；同時要搶同一個資源鎖的就排隊 |
| `Narrator`（新，1 條） | 每 0.2 秒 `director.tick(now)`；要講就呼叫 Chat，一次只講一句 | 前景 Chat 持有 `TalkerGate` 時，進度類先等，結果類搶下一個空檔 |

## 2. 路由與意圖（現有意圖稍微擴大＋新路徑）

### 2.1 雲端分線 `cloud_lanes`（純函式，放在 `slow_path`，與 `needs_cloud` 並列）

**Fast Path 維持現狀**：命中就照現在執行，不呼叫 Chat、不啟動 Agent、不開口。下表只管升級到雲端的部分。

| 情況 | 走哪一線 |
|---|---|
| G1 `no_action`、「我住 X」 | Chat 回話（note；G1 檢查 `claims_done`） |
| 本機選了 `chat_reply`，而且是會變的事實（`verify_query` 成立） | U12：直接 `web_answer`，不啟動 Agent |
| 本機選了 `chat_reply`＋其他工具 | 本機先執行；**Agent（背景）＋Chat 回話** |
| 本機只選 `chat_reply`，句子有動作詞 | **Agent（背景）＋Chat 回話**（本機可能把要做事的句子誤判成聊天） |
| 本機只選 `chat_reply`，句子沒有動作詞 | Chat 回話 |
| 本機沒選任何工具、全部被拒、被提問守門丟光、`LLMError`、`local_miss` | Agent（背景）＋Chat 開場 |

「Agent＋Chat 回話」：

- **先啟動 Agent，再呼叫 Chat**，不等 Chat 說完。回話兼開場，只呼叫一次 Chat（`reply_check` 場景）。Agent 一樣不能再用本機用過的工具。
- 動作詞是純函式 `query_intent.has_action_cue(text)`，詞庫 `query_cues.action_cue`：打開、開啟、開一下、幫我開、關掉、關閉、查一下、查查、幫我查、搜尋、找一下、幫我找、播放、放一首、暫停、整理、調高、調低、調大、調小、切到、鎖定。不收單一個「開」「關」「查」（「開心」「沒關係」會誤中）。
- 這種任務標 `origin="chat"`：排出至少一步之前，不發旁白、不顯示在任務狀態列、不算進任務控制（§2.2）。排不出步驟（EMPTY）就**安靜結束**，不寫記憶；唯一例外是回話裡已經做了具體承諾（§6.6）。

### 2.2 新路徑：任務控制（`pipeline`，與 `sources.is_yes` 同一個位置：句首、整句、只有一個子句）

只有 `TaskManager` 有進行中的任務（`origin="chat"` 的要排出步驟後才算）時才比對；沒有任務時，這些句子照原本的路走（例如「算了」走 G1 → Chat）。

| 意圖 | 整句命中（詞庫 `query_cues` 新增 `task_status`、`task_cancel`） | 動作 |
|---|---|---|
| status | 好了沒、好了嗎、弄好了沒、查到了沒、進度呢、還要多久 | 不呼叫 Agent；Chat〔status 場景〕照看板實際狀態說 |
| cancel | 算了、不用了、取消、先不要了、別弄了、停下來 | `TaskManager.cancel(最新的進行中任務)` → 下一次 `tick()` 前生效；Chat〔cancelled 場景〕應一聲；已經做完的步驟不復原 |

- 比對是純函式 `query_intent.task_intent(text)`（不讀狀態；「有沒有任務」由 pipeline 判斷）。
- 這條路排在 G1 前面，但**只會停下任務，不會執行任何電腦操作**。會誤觸發的情況列在 §10 第 6 點。

## 3. Agent（背景）

### 3.1 統一工具登記表（v0.3 §2.3）

`agent.AGENT_TOOL_SPECS`：雲端工具去掉 `chat_reply`（有搜尋金鑰 10 個，沒有 9 個）。每個工具一筆 `{readonly, resources, display_ok, display_fail, salience}`。`TOOLS_SCHEMA` 與 `cloud_tools` 不動（紅線 2）。

| 工具 | resources | 成功／失敗的事實模板 |
|---|---|---|
| `control_mac_app` | `apps` | 打開了／關掉了 {app_name}；沒能打開／關掉 {app_name} |
| `set_system_volume`、`adjust_screen_brightness`、`system_power_action` | `system` | 把音量調到 {n}…；沒能調整音量… |
| `web_search_or_open_url`、`site_search` | `browser` | 打開了網頁搜尋；沒能打開網頁 |
| `front_action` | `screen` | 對目前的視窗做了「{label}」；沒能… |
| `open_project` | `apps` | 打開了專案 {project_name}；沒能… |
| `read_screen` | `screen` | （結果本身就是回覆） |
| `web_answer` | — | （結果本身就是回覆） |

事實不放原始結果字串、網址、路徑、搜尋摘錄；失敗不帶原因（使用者 2026-12-11：一樣叫 Chat 報告，讓它自然地說不行）。

### 3.2 ThinAgentFSM（`agent.py`，只依賴注入的 `plan`、`preflight`、`execute`、`tm`）

| 階段 | 做什麼 | LLM |
|---|---|---|
| PLANNING | `cloud_client.chat([AGENT_SYSTEM_PROMPT, user], tools=agent_tools(web), max_tokens=4096, sampling={"reasoning_effort": "medium"})`；`tool_calls` 的順序就是步驟，超過 6 步截掉；`content` 丟棄；沒有任何呼叫 → EMPTY | 1 |
| PREFLIGHT | 整份計畫過 `validate_calls(cloud_schemas(web), blocked)`＋提問守門；**任一步被拒 → 整份不執行**，帶著原因進 REPLANNING；只是被封鎖的步驟略過 | 0 |
| EXECUTING | 每次 `tick()` 只推進一步：檢查取消 → 斷路器 → safety Hook 否決 → 取得資源鎖 → `run_tool`（任務自己的 `ExecContext`）→ 以 `_FAIL_PREFIXES` 判斷成敗；失敗就停下後面的步驟 | 0 |
| REPLANNING | 第 2 次呼叫：原計畫的 `tool_calls`＋每步一則 `role: tool`（事實句、被拒原因、沒有執行）→ 剩下的計畫 → 再走 PREFLIGHT | 1（上限） |
| 終態 | SUCCEEDED、FAILED、CANCELLED、EMPTY | 0 |

**三大護欄**（使用者同意 v0.3 的預設值）：

1. 一次規劃、照計畫執行：最多 6 步，重新規劃最多 1 次。
2. 依階段遮罩工具 `visible_tools(phase)`：規劃時是 `AGENT_TOOL_SPECS`；執行時只放行目前這一步的工具（safety Hook 強制）；終態是空的。工具 10 個，多於 v0.3 的 8 個，使用者接受。
3. 斷路器：每次呼叫 4096 token，`finish_reason=length` → 這份計畫不執行；一個任務的 `completion_tokens` 合計 8000；同一組 `(tool, args)` 連續第 3 次就熔斷。

**EMPTY**：`origin="agent"`：`local_miss` → 旁白直接送 `local_miss_reply`；U12（會變的事實、網路查詢沒被封鎖）→ 補一步 `web_answer`；原句要看畫面 → 補一步 `read_screen`；其他 → Chat〔empty 場景〕回這句話。`origin="chat"`（已經回過話）：原句要看畫面 → 補一步 `read_screen`；其他 → 安靜結束，回話裡有具體承諾才送 unmet 場景（§6.6）。

**輸入**：user 與現在的 `plan_cloud` 逐字相同（`build_user_message`＋最近對話＋已用工具＋今天日期＋`local_miss`）。`blocked`＝啟動那一句 fastpath 用過的工具。

**`AGENT_SYSTEM_PROMPT`**（制式的 Markdown，逐字固定）：全文放在 [prompt-spec.md §6.1](../../guides/prompt-spec.md#61-system-提示詞整段逐字使用)，實作時逐字複製；這裡不另存一份。

### 3.3 並行與資源

- 每個任務有自己的 `ExecContext`（記 `calls`，終態時交給 memory Hook）。
- 資源鎖 `screen`、`browser`、`apps`、`system`：只在任務之間互斥。前景**不拿鎖、不等**，Fast Path 的延遲不受影響；但任務的每一步執行前，會先等前景目前這一步執行完（`foreground_busy`）。
- 跨執行緒共用的狀態：`memory.STORE` 加鎖（新）；`sources.STORE` 本來就有鎖；`cloud_client` 的熔斷全域變數同時寫入最多讓熔斷時間差一點，不影響正確性。
- 程式關閉：取消全部任務，`join`（逾時 `EXTERNAL_TIMEOUT_S`），不等雲端回應。

## 4. TaskManager、EventBus 與 Hook（`tasks.py`）

```python
@dataclass(frozen=True)
class TaskEvent:
    task_id: int
    intent: str                      # 原句
    state: Literal["created", "queued", "running", "slow", "succeeded", "failed", "cancelled"]
    kind: str                        # planned／step／step_failed／preflight_rejected／replanning／empty／…
    step: Optional[Tuple[int, int]]  # (i, n)
    tool: Optional[str]
    fact: Optional[str]              # 只放真的發生的事（§3.1 的模板）
    salience: float
    t: float                         # 注入的時鐘
```

- `TaskManager.transition(task, **event)` 是**唯一**能改任務狀態的地方：先更新看板，再 `bus.emit(event)`。`cancel(task_id)`、`board()`（快照）、`active()` 都有鎖。
- `EventBus`：Hook 依優先序同步執行；一個 Hook 拋例外只記 log，不影響其他 Hook 和任務。

| Hook | 收哪些事件 | 優先序 | 職責 |
|---|---|---|---|
| `safety` | `before_run`（同步，可以否決） | 0 | 最後一道白名單：工具必須是目前這一步、在 `visible_tools` 裡、不在 `blocked` 裡；否決 → 這一步算失敗 |
| `board` | 全部 | 10 | 送 UI 的 `task` 事件（id、原句、狀態、步驟、事實、經過秒數）；寫 `logs/tasks.jsonl`（家目錄換成 `~`） |
| `promises` | 全部 | 20 | `created` 記帳；終態結清；過了 `AGENT_SLOW_S` 還沒結清 → `transition(slow)`（每個任務最多 1 次） |
| `memory` | 終態（`origin="chat"` 的 EMPTY 除外） | 30 | `memory.STORE.add(原句, task.calls, [結果旁白或工具回覆], source="task")` → 下一句的 Chat、Agent、「它」都看得到 |
| `narrate` | 全部 | 90 | 交給旁白導演（§5） |

## 5. 旁白導演（`narrator.py`，純邏輯，時鐘注入）

v0.3 §6.2 全套：

| 規則 | 值 |
|---|---|
| 門檻 | `salience ≥ 0.5` 才講進度；`slow`、終態一定講 |
| 節流 | 同一個任務兩則旁白至少隔 `NARRATE_TASK_GAP_S`＝8 秒（前景開場也算一則），期間的進度合併 |
| 合併 | 1.5 秒內不同任務的事件合成一則（merged 場景） |
| TTL | 進度類等了 3 秒還講不出來（前景在說話）就丟掉；結果、失敗、取消不過期 |
| 讓位 | 前景 Chat 持有 `TalkerGate` 時，旁白排隊；結果類搶下一個空檔 |
| 不重複 | 場景裡附上這個任務上一則說過的話 |

| 事件 | salience | 場景 |
|---|---|---|
| `created`、`planned`、`step` | 0.1～0.2 | 不講 |
| `queued` | 0.3 | 不講（看板有顯示） |
| `step_failed`→要重新規劃、`preflight_rejected` | 0.8 | progress |
| `slow` | 0.6 | slow |
| `succeeded` | 終態 | result；計畫裡有 `read_screen`／`web_answer` 時直接送工具回覆，不呼叫 Chat |
| `failed` | 終態 | failure（一樣呼叫 Chat，讓它自然地說不行） |
| `cancelled` | 終態 | 已經由前景的 cancelled 場景講過，不再講 |
| `empty`（`origin="agent"`） | 終態 | empty |
| `empty`（`origin="chat"`） | 終態 | 不講；回話裡有具體承諾 → unmet |

旁白的 Chat 失敗（CloudError、`length`、空字串、`claims_done` 出現在 progress／slow／failure／unmet、承諾對不上 §6.6）→ 不送，記 log；終態事件改送一行固定文字（`✅ 背景完成：{事實}`／`❌ 背景沒完成：{事實}`），保證結果一定會出現。

## 6. Chat（前景與旁白共用）

### 6.1 請求（第 3 版沿用）

不帶 `tools`；`temperature` 0.8、`min_p` 0.06、`presence_penalty` 0.4、`repetition_penalty` 1.0、`max_tokens` 80、`reasoning_effort` `"none"`、`no-cache`；`length` → 不採用。`cloud_client.chat()` 加 `sampling`（白名單鍵；`None` 時 body 逐字不變）。四情緒固定 `COMPANION_MOOD`；BERT 每句原句只推論一次（`lru_cache`）。

### 6.2 `CHAT_SYSTEM_PROMPT`（傲嬌中二角色；第三人稱純敘事、沒有 XML、不提工具與輸入來源）

全文放在 [chat-prompt.md §1](../../guides/chat-prompt.md#1-黃金範例system-提示詞)，實作時逐字複製；這裡不另存一份。場景句（§6.4）與心情句照同一份的寫法規範。

### 6.3 user 訊息（同樣是純敘事，依序組成）

```
稍早，使用者說「打開 Chrome」，那時打開了 Google Chrome，它回了「哼，開好了。」。      ← 最近對話，舊到新，事實用 §3.1 的模板
現在背景裡，「幫我整理巴哈熱門」那件事做到第 2 步（共 3 步），已經過了 6 秒。      ← 看板，沒有任務就不寫
使用者剛剛說：「好無聊喔」。                                                    ← 前景才有
{場景句}
它現在心情不好不壞，有力氣鬥嘴，但沒打算沒完沒了。它直覺對方這句聽起來有點悶，這種事放在心裡就好。前兩次它都用「哼」「欸你」開場，同一招再用就遜了。
開口前它心裡清楚：沒看到的結果不能吹，而且只有一行、70 字以內的空間。
```

- **不放**：名稱對照、目前視窗（讀前景）、截圖或畫面內容、工具名稱與參數、`this_sentence_done`、V／A 與情緒數值。
- 最近對話：`memory.STORE.recent()` 的最近 `CHAT_HISTORY_TURNS`（6 輪）轉成敘事，回覆取前 `REPLY_MAX_CHARS`。

### 6.4 場景句（`companion.SCENES`，常數；測試用它辨識場景）

| 場景 | 誰觸發 | 句子（{} 由程式填入） |
|---|---|---|
| reply | 前景 | 使用者正在跟它搭話，輪到它接招。 |
| reply_check | 前景（回話＋啟動任務） | 使用者正在跟它搭話{，這句裡有件事它已經辦妥：事實}。背景的小幫手同時在看還有沒有要動手的地方，結果還沒回來，它頂多能說一聲正在幫忙看。 |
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

Chat 的文字只拿來顯示，**永遠不進路由**：Fast Path、本機 LLM、Agent 都不讀 Chat 說的話（否則會無限循環、重複執行、讓沒有工具權限的 Chat 繞過守門）。「說的和做的一致」靠反向檢查：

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
| 任務剛啟動、計畫還沒出來 | 先放行，任務記下 `promised`；結果是 EMPTY → 旁白〔unmet〕更正一句 |
| 計畫出來了，但做的是別的事 | 不另外處理：結果旁白只說實際做了什麼 |
| 旁白（任務已經是終態） | 承諾的動作要在任務的 `calls` 裡，否則不採用，改送 §5 的固定文字 |

## 7. 檔案與分層

| 檔案 | 內容 | 分層 |
|---|---|---|
| `router/tasks.py`（新） | `TaskEvent`、`TaskManager`、`EventBus`、Hook 登記 | C3 |
| `router/agent.py`（新） | `AGENT_TOOL_SPECS`、`describe`、`visible_tools`、`Breaker`、`ThinAgentFSM.tick()` | C3 |
| `router/narrator.py`（新） | 旁白導演（門檻、節流、合併、TTL、讓位） | C3 |
| `router/companion.py`（新） | 情緒、BERT 白話、敘事組裝、`SCENES` | C3 |
| `router/emotion_va.py`（新） | BERT 推論 | C3；加進 C4 `forbidden_modules` |
| `router/task_runner.py`（新） | `TaskRunner`（`AgentPool`、`Narrator` 執行緒、資源鎖、`TalkerGate`、`foreground_busy`）；把 `slow_path.validate_calls`、`actions.run_tool`、`cloud_client.chat` 接進 FSM；Hook 的實作 | C2，放在 `pipeline` 與 `slow_path` 之間 |
| `router/slow_path.py` | `cloud_lanes`、`chat_lane(scene, …)`、`promised_tools`；Agent 線只設 `ctx.launch`；刪掉 `plan_cloud`、`_execute_cloud` | C2 |
| `router/pipeline.py` | 任務控制路徑；`ctx.launch` → `task_runner.launch` → opening；包 `foreground_busy` | C2 |
| `router/cloud_client.py` | `chat(sampling)`、`AGENT_SYSTEM_PROMPT`、`CHAT_SYSTEM_PROMPT`、`agent_tools`；刪掉 `split_chat_texts` 與 `chat_reply(text)` 的覆寫；`CLOUD_SYSTEM_PROMPT` 不動（只剩 `web_answer` 用） | C3 |
| `router/memory.py` | 加鎖；`add(source=)` | C3 |
| `router/query_intent.py`、`vocab/lexicon.json` | `task_intent`、`has_action_cue`；`task_status`、`task_cancel`、`action_cue` 詞表 | C4（純函式） |
| `mac_ai/assistant.py`、`main.py` | 啟動與關閉 `TaskRunner`、注入 `emit`；BERT 暖機；`_LOGGED_STEP_KEYS` 加 `task_id` | — |
| `mac_ai/config.py` | `AGENT_*`、`CHAT_*`、`NARRATE_*`、`COMPANION_MOOD`、BERT 路徑、`TASK_LOG` | — |
| `desktop/domain/chat-log.js`、`desktop/renderer/chat/` | `narration`、`task` | `domain/`、畫面 |

每個新檔預估 ≤ 300 行；`slow_path.py` 刪掉 `plan_cloud`、`_execute_cloud` 後約 520 行。

## 8. 影響範圍

| 面向 | 變化 |
|---|---|
| 前景延遲 | Chat 線：1 次 Chat（`none`、80 token）。Agent 線與「回話＋Agent」：前景只付一次 Chat，**不等 Agent**；`command_worker` 最差卡住約 70 秒（本機 10＋Chat 60），與現在一樣 |
| 背景延遲 | `medium` 規劃，未量測（R0）；每個任務 1～2 次 Agent＋0～3 次旁白 |
| 雲端費用 | Agent 線每句 2～6 次呼叫（現在 1 次）；本機判成聊天但有動作詞、或聊天＋動作的句子，多 1 次 `medium` 的 Agent 呼叫 |
| 行為 | G1、我住 X 改走 Chat（不帶工具，`chat_dropped` 不會再出現）；部分合法的計畫改成重新規劃；有任務時「算了」會取消任務；背景結果會晚於 `result` 事件出現；Chat 的空頭承諾會被擋下或更正 |
| 不變 | Fast Path（命中時不開口）、`match()`、`completeness`、端點偵測、本機規劃、`validate_tool_call`、工具名稱封鎖、`web_answer` 回答那次、看圖、沒有雲端時的行為 |
| 既有測試（改之前逐條列給使用者看） | `tests/flow/test_route_cloud.py`、`test_route_guard.py`、`test_route_web_answer.py`、`test_route_weather.py`、`tests/unit/test_cloud_client.py`、`test_memory.py`、`test_dry_run.py`、`tests/unit/test_ui_contract.py`、`bench/companion_chat.py` |
| 文件 | `docs/flows/slow-path.md`（重畫）、`main-flow.md`（任務控制路徑、背景）、新增 `docs/flows/agent-tasks.md`（§1 的閉環）、`module-deps.md`、`ARCHITECTURE.md`（行程、執行緒、模組、延遲）、`testing.md`、README（`tokenizers`）、AGENTS 紅線 4、9、12、新 ADR＋索引＋coding-style |

## 9. 實作步驟

| # | 步驟 | 驗證 |
|---|---|---|
| 1 | `config`；`cloud_client.chat(sampling)`；`bench/agent_probe.py` | A2；**R0（閘門：數字交給使用者決定是否繼續）** |
| 2 | `emotion_va`、`companion`（敘事組裝、`SCENES`）、`CHAT_SYSTEM_PROMPT`、`chat_lane`、`promised_tools`；G1、我住 X、`chat_reply` 改走 Chat | A1、A3～A7、A10、R1 |
| 3 | `tasks.py`（TaskManager、EventBus、Hook 登記） | T1～T5 |
| 4 | `agent.py`（登記表、FSM、護欄） | U1～U10 |
| 5 | `narrator.py` | N1～N9 |
| 6 | `task_runner.py`（執行緒、鎖、讓位、Hook 實作）；`memory` 加鎖 | C1～C6 |
| 7 | `cloud_lanes`、`has_action_cue`＋詞表、`pipeline` 的啟動與任務控制路徑、`task_intent`＋詞表；刪掉舊的雲端規劃 | A9、S1～S31 |
| 8 | `assistant`／`main` 接線；桌面 `narration`、`task` | D1～D3 |
| 9 | 改 §8 列的既有測試（先列給使用者看）；`.importlinter`、`module-deps.md` | A8 |
| 10 | `bench/chat_prompt.py`、`bench/agent_lanes.py`；更新 `bench/companion_chat.py` | R2～R4 |
| 11 | 文件、ADR 草稿 | `pytest tests/unit/test_docs_flows.py` |

## 10. 驗收計畫

不評聊天品質，只驗「組得對、路由對、護欄對、閉環對、旁白時機與內容來源對、最後結果對」。

### 10.1 測試基礎設施（零 token）

- `tests/support/cloud_script.py` `ScriptedCloud`：依 system 分流（Agent／Chat），Chat 再依 `SCENES` 常數辨識場景；每個場景一個劇本佇列；記錄全部請求。
- `tests/support/tasks.py`：`ManualRunner`（同一個 `TaskRunner`，但 `AgentPool` 與 `Narrator` 不起執行緒，測試呼叫 `runner.step()`／`runner.narrate(now)` 推進）、`Timeline`（依序記錄雲端請求、`run_tool`、`emit`、`transition`）、假時鐘（conftest 的 `clock`）。
- `tests/support/agent_scenarios.py`：情境語料 S1～S31。
- 新測試檔：`tests/unit/test_tasks.py`、`test_agent.py`、`test_narrator.py`、`test_companion.py`、`test_emotion_va.py`、`test_task_intent.py`；`tests/flow/test_route_lanes.py`、`test_route_tasks.py`（閉環、控制路徑）、`test_route_narration.py`；`tests/runtime/test_task_runner.py`（真的執行緒）。

### 10.2 自動化（離線）

**A：請求與提示詞**

| # | 指令 | 通過標準 | 失敗處置 |
|---|---|---|---|
| A1 | `pytest tests/unit/test_cloud_client.py tests/unit/test_companion.py` | Agent system 依序有 5 個 `#` 標題、不含 `chat_reply`、`<`；Chat system 與組好的 user 訊息**不含 `<`、`>`、`#`**、任何工具名稱、「名稱對照」「目前視窗」「截圖」「畫面」；含「70 個字」；`CLOUD_SYSTEM_PROMPT` 逐字不變 | 修提示詞 |
| A2 | `pytest tests/unit/test_cloud_client.py tests/flow/test_route_web_answer.py` | `sampling=None` 時 body 與現在相同；`web_answer` 回答那次不變 | 修 `chat()` |
| A3 | `pytest tests/flow/test_route_lanes.py` | Agent body：`reasoning_effort=="medium"`、`max_tokens==4096`、`tools==agent_tools(web)`、沒有取樣鍵；Chat body：沒有 `tools`、取樣鍵與值符合 §6.1 | 修接線 |
| A4 | `pytest tests/unit/test_companion.py` | 情緒投影同第 3 版 A4；敘事歷史 6 輪、舊到新、事實用模板；看板句子與 `board()` 一致 | 修 `companion` |
| A5 | `pytest tests/unit/test_emotion_va.py` | 缺檔回 `None`、只警告一次、Chat 照常；同一句多次 Chat 只推論 1 次 | 修 `emotion_va` |
| A6 | 同 A3 | user 訊息不含 V／A 與情緒數值、`http`、`/Users/`、`~/`、`✅`、`❌` | 修組裝 |
| A7 | 同 A3 | Chat `length`／CloudError：G1 回 `NO_ACTION_REPLY`，其他回 `NO_CLOUD_REPLY`（同現在） | 修 `chat_lane` |
| A8 | `pytest`、`uvx ruff@0.17.6 check .`、ast-grep test／scan、lint-imports、`check_file_lines.py`、`cd desktop && node --test && npm run typecheck && npm run lint` | 0 failed、0 違規 | 修到過，不放寬規則 |
| A9 | `pytest tests/unit/test_task_intent.py` | `has_action_cue`：詞表每個詞成立；「我今天好開心」「沒關係啦」「你開玩笑吧」「好無聊喔」不成立 | 修詞表 |
| A10 | 同上 | `promised_tools`：「我去幫你開 Chrome」→ 開類；「幫你查一下喔」→ 查類；「我看看」「好開心喔」「你查過了嗎」→ 空集合 | 修比對 |

**T：TaskManager／EventBus／Hook（`test_tasks.py`）**

| # | 通過標準 |
|---|---|
| T1 | `transition` 是唯一入口：每次呼叫看板更新恰好一次、emit 恰好一次；非法轉換（終態之後再轉）拋例外 |
| T2 | Hook 依優先序 0→10→20→30→90 執行；一個 Hook 拋例外，其他照跑、任務不中斷 |
| T3 | safety 否決 → 這一步算失敗、不呼叫 `run_tool` |
| T4 | promises：假時鐘推進 `AGENT_SLOW_S` → 剛好一個 `slow`；終態之後不再發 |
| T5 | memory：終態寫入一輪（`source="task"`、`calls`、結果文字）；`targets()` 含任務打開的 App；多執行緒同時 `add` 1000 次不掉資料 |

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
| U9 | `visible_tools`：規劃時＝登記表；執行時＝只有目前這一步；終態＝空 |
| U10 | `describe`：每個工具的成功與失敗模板都不含網址、路徑、`✅`、`❌` |

**N：旁白導演（`test_narrator.py`，假時鐘）**

| # | 通過標準 |
|---|---|
| N1 | `salience < 0.5` 的進度不講；`slow`、終態一定講 |
| N2 | 同一個任務 8 秒內第二則進度 → 延後並合併 |
| N3 | 1.5 秒內兩個任務的事件 → 一則 merged |
| N4 | 前景持有 `TalkerGate` 3 秒以上 → 進度丟掉；結果在放開後的下一個 tick 講 |
| N5 | 場景句附上一則原文 |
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

**S：情境語料（閉環、規劃、旁白、最後結果；`test_route_lanes.py`、`test_route_tasks.py`、`test_route_narration.py`）**

每個情境檢查：分線、Agent 次數、各場景的 Chat 次數、執行的工具序列、`Timeline` 順序、前景 `replies`、背景 `narration`、記憶、status。

| # | 情境 | 重點 |
|---|---|---|
| S1 | 純聊天（本機只選 `chat_reply`、沒有動作詞） | Agent 0；Chat reply 1 |
| S2 | 本機選了 `chat_reply`＋動作 | 本機執行；Agent 1（`blocked` 含本機用過的工具）；Chat reply_check 1，user 訊息含本機做好的事實；Agent EMPTY → 沒有 `narration`、記憶沒有多一輪 task |
| S3 | 本機沒選 → 1 步成功 | `result` 事件（replies＝opening）在 Agent 規劃完成**之前**送出；之後 `task` running → succeeded → `narration(result)`；記憶多一輪 task |
| S4 | 多步驟含 `read_screen` | 依序執行；終態直接送 `read_screen` 回覆 |
| S5 | EMPTY | Chat empty 1 次 |
| S6 | EMPTY＋會變的事實 | 補一步 `web_answer`，不呼叫 Chat |
| S7 | 失敗 → 重新規劃成功 | progress 1、result 1，事實含失敗與後來的成功 |
| S8 | 重新規劃後仍失敗 | failure 1（Chat 自然地說不行）；任務 status `failed` |
| S9 | PREFLIGHT 被拒 | 第 1 份計畫 0 步執行；Agent 2 |
| S10～S12 | 重複、超過 6 步、`length` | 同 U7、U2、U6，經過真的 `validate_calls`、`run_tool` |
| S13 | 封鎖 | 啟動那一句本機用過的工具 → 不執行、記 `cloud_blocked` |
| S14 | 提問守門 | `STATE_TOOLS` 被丟 |
| S15 | G1 | 只有 Chat reply、body 沒有 tools、`claims_done` 擋住 |
| S16 | 我住 X | Chat reply＋note |
| S17 | `local_miss` | Agent EMPTY → 送「找不到」 |
| S18 | 任務在跑時聊天 | 前景 Chat 的 user 訊息含看板句子；前景不等任務 |
| S19 | 任務在跑時問「好了沒」 | 不呼叫 Agent；Chat status 1 次；看板句子與實際步驟一致 |
| S20 | 任務在跑時說「算了」 | 任務 CANCELLED、後面的步驟不執行；Chat cancelled 1 次；終態旁白不重講 |
| S21 | 沒有任務時說「算了」 | 照舊走 G1 → Chat reply（與現在相同） |
| S22 | 兩個任務 1.5 秒內都完成 | 一則 merged |
| S23 | 任務慢 | 開場 8 秒後才出現 `slow`（節流）；之後完成 → result |
| S24 | 沒有金鑰 | 既有「沒有金鑰＝現狀」測試全過；雲端 0 次、沒有任何任務 |
| S25 | 只有 `chat_reply`＋有動作詞，Agent 排出 1 步 | Chat reply_check 1；`result` 事件在 Agent 規劃完成前送出；之後 `narration(result)` |
| S26 | 同 S25，但 Agent EMPTY、回話沒有承諾 | 沒有 `narration`、沒有 task 記憶 |
| S27 | 同 S25，但回話有承諾（「我去幫你開」）、Agent EMPTY | Chat unmet 1 |
| S28 | 只走 Chat，回話承諾了沒執行的動作 | `replies` 是 `NO_ACTION_REPLY` |
| S29 | Fast Path 命中 | Chat 0、Agent 0 |
| S30 | Chat 回話文字含「打開 Chrome」 | 沒有任何工具因這段文字被執行 |
| S31 | `origin="chat"` 的任務還沒排出步驟時說「算了」 | 照沒有任務處理（同 S21） |

**D：桌面**

| # | 指令 | 通過標準 |
|---|---|---|
| D1 | `cd desktop && node --test test/chat.test.js` | `narration` 記成一則 assistant 訊息；`result` 先到、`narration` 後到時順序正確 |
| D2 | 同上 | `task` 事件更新任務狀態列；終態 5 秒後移除；未知欄位不報錯 |
| D3 | `pytest tests/unit/test_ui_contract.py` | 後端與 `desktop/shared/` 的事件型別、場景、狀態一致 |

### 10.3 真實環境（連雲端、產生費用；dry-run 測試環境，工具只記錄不執行；不用 `main.py --text`）

| # | 指令 | 通過標準 | 失敗處置 |
|---|---|---|---|
| R0 | `python bench/agent_probe.py`：10 句（單步 4、多步 4、EMPTY 2），`medium` 與 `low` 各跑一次，共 20 次 | 20/20 HTTP 200；`medium` 沒有 `length`；`tool_calls` 可以解析；印出 p50／p95、推理 token、步驟 | **不設自動門檻**，數字交給使用者決定是否繼續第 2 步以後；`medium` 不被接受就停下回報 |
| R1 | `python -c` 讀 3 句合成句 | 3 組 1～9 的 (V, A)；記首次載入與單句耗時 | 回報，不改門檻 |
| R2 | `python bench/chat_prompt.py`：reply 12 句 × 3 組心情＋12 個場景各 3 次＝72 次 | 全部 HTTP 200、`stop`、非空、沒有簡體；reply_check／opening／progress／slow／failure／unmet 沒有 `claims_done`；印出全部回覆，不打分 | 有 `length` 或 HTTP 錯誤 → 停下，列出原句與原始回應 |
| R3 | `python bench/agent_lanes.py`：真的執行緒、真的雲端；18 句，涵蓋 S1～S9、S18～S20、S22、S25～S27、S29；S7、S8 讓指定工具回 ❌ | 每句的分線、護欄、事件順序、Chat 次數上限都符合；Agent 文字從沒被採用；前景 `result` 在 Agent 完成前送出。印出時間線與每次呼叫的延遲。Agent 選了別的工具標成「模型行為」交給使用者決定 | 程式錯 → 修；模型行為 → 列給使用者 |
| R4 | `python bench/companion_chat.py --no-cloud` 與 `python bench/companion_chat.py` | 各 10/10 PASS（預期改成新的呼叫次數） | 列出失敗句，停下回報 |

### 10.4 人工

| # | 項目 |
|---|---|
| H1 | 使用者讀 R2 的 72 則：語氣、心情差異、失敗時說得自不自然 |
| H2 | 使用者讀 R3 的時間線：開場會不會太早承諾、旁白頻率、等待感 |
| H3 | 桌面實機：起 app，打字送一句背景任務，任務還在跑時聊天、問「好了沒」、說「算了」，看聊天室的狀態列與旁白順序（STT 語音不在範圍） |

### 10.5 不在本次範圍

v0.3 §2 的語意路由器、`domains`、`load_domain`／Skills、確認介面、OBS、TTS 與插話打斷；情緒的生命週期；聊天品質評分；語音實機；Live2D 動作；`pytest -m cloud` 全套；Agent 規劃準確率的門檻。

## 11. 決定紀錄

### 11.1 已決定

| 項目 | 決定 | 日期 |
|---|---|---|
| 架構 | 前景 Chat＋背景 Agent，同時運作；做完整版（Hook 閉環、旁白導演全套、並行、資源鎖、任務控制） | 2026-12-11 |
| Agent | 不說話；`medium`；制式 Markdown；護欄照 v0.3 預設（6 步、重新規劃 1 次、4096／8000 token、重複 3 次熔斷）；工具 10 個不切 domain | 2026-12-11 |
| Chat | 第三人稱純敘事、不用 XML；不提工具與輸入來源；請求參數、70 字、`max_tokens` 80、`none`、`no-cache` 沿用第 3 版 | 2026-12-10、12-11 |
| Chat 角色 | 傲嬌可愛的虛擬人物，性格豐富、中二口癖、會嘴炮但認真關心，說法靈活多變；取代原本的親切朋友口吻與「不反駁」。黃金範例與寫法規範在 [chat-prompt.md](../../guides/chat-prompt.md) | 2026-12-11 |
| 情緒、BERT | 固定中性 `COMPANION_MOOD`；BERT 單句、固定門檻轉白話；`tokenizers` 進 README、模型檔放 `AI_models/`、啟動時暖機 | 2026-12-10 |
| 分線 | 本機選了 `chat_reply`＋其他工具，或只選 `chat_reply` 但有動作詞 → Chat 回話同時啟動背景 Agent；沒有動作詞才只走 Chat（取代原本的「選了 `chat_reply` 就只走 Chat」） | 2026-12-11 |
| Fast Path | 維持現狀；命中時 Chat 不開口；Chat 的文字不進路由 | 2026-12-11 |
| 說做一致 | 不讓 Fast Path 執行 Chat 說的話；改檢查「承諾要對得上計畫」（§6.6） | 2026-12-11 |
| 跑前驗證 | 任一步被拒 → 整份不執行，重新規劃 1 次 | 2026-12-11 |
| 確認介面 | 不做；睡眠、鎖定照現在可以直接執行 | 2026-12-11 |
| 失敗 | 一樣呼叫 Chat 報告，讓它自然地說不行（可以怪電腦）；事實不帶原因 | 2026-12-11 |
| R0 | 不設自動門檻，看數字再決定 | 2026-12-11 |
| `web_answer` 回答那次 | `CLOUD_SYSTEM_PROMPT` 不動 | 2026-12-11 |
| 決策文件 | 結案時新增 ADR（修改 0037、0009、紅線 4、9、12），同步索引、coding-style、AGENTS | 2026-12-11 |

### 11.2 第 5 版的理解（使用者 2026-12-11 同意）

| # | 內容 | 決定 |
|---|---|---|
| K1 | 「當主人掌控電腦」 | 「主人」是 Chat 這個角色自己：它掌管這台電腦，背景的 Agent 是替它跑腿的小幫手；使用者仍稱「你」（§6.2） |
| K2 | 「刪除讀取背景、工具、截取、上下文輸入的句子」 | Chat 的 system 不寫這些說明；user 訊息不放名稱對照、目前視窗、畫面內容、工具名稱與參數；**保留**最近 6 輪對話與背景看板，都改寫成敘事句（§6.3） |
| K3 | 「現有意圖稍微擴大、新增路徑」 | `cloud_lanes` 分線＋有任務時才生效的 status／cancel 兩個整句意圖（§2.2）。誤觸發：任務在跑時，對別的事說「不用了」也會取消任務 |
| K4 | 旁白與並行的數值 | 照 v0.3：節流 8 秒、合併 1.5 秒、TTL 3 秒、`AGENT_SLOW_S`＝4 秒（受節流影響，實際最早在開場後 8 秒）、最多 2 個任務並行 |
| K5 | 前景與背景搶電腦 | 前景永遠優先、不等；背景每一步讓前景先做完；任務之間用資源鎖互斥 |

## 12. 風險與假設

1. **`medium` 的延遲與費用**：背景不擋前景，但任務可能要數十秒；每句 2～6 次雲端呼叫。R0 只量 10 句。
2. **前景與背景同時動電腦**：背景會等前景目前這一步執行完，但在兩步之間，使用者可能已經切換視窗（例如背景的 `front_action` 打到使用者剛切過去的 App）。
3. **開場在不知道計畫時就說話**：承諾先放行，只有結果是 EMPTY 時事後更正；`promised_tools` 是正則，換個說法的承諾抓不到。
4. **動作詞表決定要不要跑 Agent**：詞表沒收到的說法（本機又判成聊天）不會有人做；收太寬則聊天句多付一次 Agent 呼叫。
5. **背景結果比 `result` 事件晚到**：聊天室與記憶的順序要靠 `task_id` 對應；下一句如果在任務完成前說，記憶裡還沒有那個結果（看板句子會說明還在跑）。
6. **取消的誤觸發**（K3），以及已經做完的步驟不復原。
7. 工具 10 個、一次規劃看不到中間的畫面內容；`tool_calls` 依執行順序排列是假設（R0 印出來確認）。
8. 第 3 版的假設照舊：LiteLLM 可能默默丟掉 `min_p`；V／A 門檻沒校準；關掉快取後重複句會真的打雲端；`reasoning_effort="none"` 在這個端點可以用。
9. **中二說法繞過誠實檢查**：`claims_done`、`promised_tools` 只認固定詞，「封印完畢」「本座這就召喚」抓不到。目前靠提示詞要求事實用大白話、旁白終態有固定文字可退；R2 要人工看有沒有這種句子。
10. **角色話比較多**：`max_tokens` 80 與 70 字不變，`length`（不採用）的比例可能上升；R2 一併看。
