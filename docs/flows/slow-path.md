# Slow Path：LLM 規劃與驗證

Fast Path 沒命中的子句（slow 段），以及找檔案 0 筆後的轉交（`local_miss`），都由 `slow_path.execute_slow_path_llm` 處理。主流程見 [main-flow.md](main-flow.md)。相關決策：[0007 G1](../decisions/0007-no-model-for-negation.md)、[0038 否定範圍](../decisions/0038-negation-scope.md)、[0039 雙發](../decisions/0039-chat-agent-dual-track.md)、[0009 雲端](../decisions/0009-cloud-optional.md)、[0011 雲端工具](../decisions/0011-cloud-tools-and-site-open.md)、[0021](../decisions/0021-weather-answer.md)（`answer_mode`）、[0022 長尾回答](../decisions/0022-web-answer.md)、[0023 查詢路由](../decisions/0023-query-routing.md)（轉交走雲端、不憑記憶回答）、[0024](../decisions/0024-home-city-and-answer-timeout.md)（只聊天的一步）、[0037 三層路由](../decisions/0037-three-tier-routing.md)（本機先、需要時才上雲端、工具名稱封鎖、G1 有雲端時只聊天）。

```mermaid
flowchart TD
    Input["slow 段原句"] --> Guard{"intent_guard<br/>逐子句 negation_blocked；local_miss 時不跑"}
    Guard -- "no_action／reference 且沒有雲端" --> NoAction["💬 NO_ACTION_REPLY<br/>不呼叫任何模型"]
    Guard -- "no_action 且有雲端，或 reference 有雲端但沒有 runner" --> ChatOnly[["chat_lane（reply）<br/>G1_NOTE，不帶工具"]]
    Guard -- "reference 且有雲端＋runner" --> RefAgent[["launch_agent（opening）<br/>不呼叫本機 LLM"]]
    ChatOnly -- "CloudError、length、沒有文字、claims_done 或承諾對不上" --> NoAction
    ChatOnly -- "文字回覆" --> Reply["回覆寫入 ctx.replies<br/>與 Chat 對話軌道"]
    Guard -- "一般／info_question" --> Local[["plan_slow_path<br/>SYSTEM_PROMPT＋TOOLS_SCHEMA"]]
    Local --> Validate{"validate_calls"}
    Validate -- "通過的 calls" --> LocalRun["逐個 run_tool<br/>chat_reply 只標記"]
    Validate -- "沒有 calls 而且要看畫面" --> Screen["read_screen 補救"]
    Local -- "LLMError" --> Need{"needs_cloud"}
    LocalRun --> Need
    Need -- "否" --> Done["✅／❌ 動作結果"]
    Need -- "是且有雲端" --> Lanes{"cloud_lanes"}
    Lanes -- "answer：只選 chat_reply＋會變的事實" --> WebAnswer["web_answer（U12）"]
    Lanes -- "chat：只選 chat_reply、沒有動作詞" --> ChatOnly2[["chat_lane（reply）"]]
    ChatOnly2 -- "文字回覆" --> Reply
    ChatOnly2 -- "失敗" --> NoCloud
    Lanes -- "reply_check／chat_agent／opening<br/>且有 ctx.runner" --> Launch[["launch_agent<br/>runner.launch → chat_lane（回話或開場）→ attach_promise"]]
    Launch --> Reply
    Lanes -- "reply_check／chat_agent／opening<br/>沒有 ctx.runner" --> AnyAction
    Need -- "是且沒有雲端" --> AnyAction{"本機 LLMError？<br/>有執行 chat_reply 以外的動作？"}
    AnyAction -- "LLMError" --> Raise["拋出 LLMError<br/>pipeline._recover_slow_segment 補救"]
    AnyAction -- "有動作" --> Done
    AnyAction -- "都沒有" --> NoCloud["⚠️ NO_CLOUD_REPLY<br/>local_miss 時回「找不到」"]
```

## D. execute_slow_path_llm

階段：執行階段（`command_worker` 執行緒）；`intent_guard` 擋下時不呼叫本機 LLM、不執行任何工具（`reference` 有雲端時改交給背景 Agent）。決策見 [0037](../decisions/0037-three-tier-routing.md)、[0038](../decisions/0038-negation-scope.md)、[0039](../decisions/0039-chat-agent-dual-track.md)。

- **`intent_guard`**（`local_miss` 時不跑）
  - 逐子句 `fast_path.negation_blocked`（否定詞要管到動作才算：「不／沒」直接接動作動詞、「甭」、整句「免了」；先排除假觸發詞；Fast Path 命中的子句不會到這裡，見 main-flow C）。被擋的子句不全是指稱句 → `no_action`。
  - `no_action`（任一子句是否定／敘述）→ 不呼叫本機 LLM、不執行任何工具：
    - 有雲端 → `chat_lane("reply", note＝companion.G1_NOTE, fallback＝NO_ACTION_REPLY, check_claims)`：不帶工具；回覆被 `slow_path.claims_done` 判定為完成宣稱（已（經）（幫你）打開／關／調／設定…）→ 換回 `NO_ACTION_REPLY`，記 `step["claims_blocked"]`。
    - 沒有雲端、CloudError、`length`、沒有文字 → 回 `NO_ACTION_REPLY`，不呼叫任何模型。
  - `reference`（被擋的子句都是用時間詞指稱對象的請求，`fast_path.time_reference`：「把剛剛關掉的 Safari 打開」）→ 不呼叫本機 LLM：有雲端且有 `ctx.runner` → `step["lane"]="opening"`、`slow_path.launch_agent("opening")`（origin=agent，不遮工具）；否則與 `no_action` 相同。
  - `info_question`（每個子句都是資訊提問）→ 照常規劃，但執行前丟掉 `STATE_TOOLS`（本機、雲端兩步都丟）。
- `targets`＝memory 裡最近 `WAKE_SESSION_S`（60 秒）內成功的對象 ∪ 本句前面步驟的對象（給「它」的對象守門用）。
- **本機先** → `plan_slow_path`：`_llm(SYSTEM_PROMPT＋build_user_message(原句、名稱對照、本機搜尋結果、前景 App), PLAN_TIMEOUT_S（10 秒）, max_tokens 192)` → `validate_calls`；`step["route"]="local"`，記 `local_ms`。
  - `LLMError` → 記 `step["local_error"]`，本機什麼都沒做，往下升級。
  - 沒 calls 也沒被拒、而且原句要看畫面（`_is_look_at_screen`）→ `read_screen` 補救，結果本身就是回覆，不升級。規劃呼叫的 content 不採用。
  - 有 calls → 逐個 `run_tool`（在呼叫雲端之前就執行）。`chat_reply` 不呼叫模型，只回「需要雲端回話」的標記。
- **`slow_path.needs_cloud`**（純函式）：`LLMError`、沒有任何 call（含全部被拒、被 `info_question` 丟光）、或選了 `chat_reply` → 升級，記 `step["needs_cloud"]`；否則回本機的結果，雲端 0 次。
- **雲端分線** `slow_path.cloud_lanes`（純函式，有雲端才跑；記 `step["lane"]`；[0039](../decisions/0039-chat-agent-dual-track.md)）：
  - `answer`：本機只選 `chat_reply`、`verify_query(原句)` 成立、網路查詢類沒被這一句用過 → 直接 `web_answer`（U12，查詢字用原話，記 `[Route 導向] 不憑記憶回答`），不呼叫 Chat。
  - `chat`：本機只選 `chat_reply`、沒有動作詞（`query_intent.has_action_cue`）、也不是要看畫面 → `chat_lane("reply", fallback＝NO_CLOUD_REPLY)`。
  - `reply_check`：`chat_reply`＋其他工具或被拒的呼叫，或只選 `chat_reply` 但有動作詞／要看畫面 → 背景任務 `origin="chat"`＋Chat 回話兼開場（附本機這一句做好的事實）。
  - `chat_agent`：本機什麼都沒選（不是 `LLMError`、不是 `local_miss`、沒有被拒的呼叫、沒被 `info_question` 丟光），而且沒有動作詞、不是要看畫面、`verify_query(原句)` 不成立 → 背景任務 `origin="chat"`＋Chat 一般回話（`reply` 場景，不提小幫手；採用的回話照舊寫進 Chat 對話軌道）。Agent 排出步驟才開始做、才有旁白；EMPTY 安靜結束、不寫記憶。
  - `opening`：其他沒有任何 call 的（`LLMError`、`local_miss`、全部被拒、被 `info_question` 丟光、有動作詞、要看畫面、會變的事實）→ 背景任務 `origin="agent"`＋Chat 開場。
- **`slow_path.launch_agent`**（`reply_check`、`chat_agent`、`opening`，而且 `ctx.runner` 不是 None）：先 `ctx.runner.launch`（立刻回來；帶 `local_miss`、目前視窗、這一句做過的 `ctx.calls`、`blocked＝fastpath_tools(ctx)`、對象、`web`、守門結果、啟動時的前景 App、這一句的原話 `said`），再 `chat_lane(場景, fallback＝NO_CLOUD_REPLY, launched=True)`（`chat_agent` 用 `reply` 場景）；回覆的承諾交給 `TaskManager.attach_promise`，採用的開場算這個任務的一則旁白（`Narrator.note_spoken`），文字記成任務的 `last_narration`（之後的旁白記得說過什麼）。`step["route"]="agent"`、`step["task_id"]`。關閉中 `launch` 回 None → 回固定句 `NO_NEW_TASK_REPLY`，不呼叫 Chat。前景不執行任何雲端規劃的工具；背景怎麼規劃、執行、講旁白見 [agent-tasks.md](agent-tasks.md) L、M。
  - `slow_path.fastpath_tools`：這一句 `ctx.calls` 裡 Fast Path 與本機 LLM 呼叫過的工具名稱（成功或失敗；不含雲端自己執行的與 `chat_reply`）。
- **背景 Agent 的實作**（`slow_path.agent_plan`、`agent_preflight`、`agent_fallback`、`agent_execute`、`narration_text`，由 `task_runner` 注入 `agent.ThinAgentFSM`）：見 [agent-tasks.md](agent-tasks.md) L、M。
- **沒有雲端或雲端沒處理**：
  - 本機 `LLMError` → 拋出，由 `pipeline` 的 `_recover_slow_segment` 補救（與以前相同）。
  - 本機執行了 `chat_reply` 以外的動作 → 只回各動作的結果。
  - 本機什麼都沒做 → 回 `NO_CLOUD_REPLY`（`⚠️ 沒有雲端 AI，這句沒有處理：「…」`，同時寫進結果，狀態算失敗；本機選的全部被拒時狀態維持 `rejected`）；`local_miss` 時回 `local_miss_reply`（「找不到」）。

**前景 Chat** `slow_path.chat_lane`：不帶工具呼叫雲端一次，文字只拿來顯示、不進路由。呼叫端與場景：

| 呼叫端 | 場景 | 失敗時的固定句 |
|---|---|---|
| `intent_guard` 的 `no_action`（G1，`check_claims`、`note＝companion.G1_NOTE`） | reply | `NO_ACTION_REPLY` |
| `cloud_lanes` 的 chat 線 | reply | `NO_CLOUD_REPLY` |
| `launch_agent`（`launched=True`） | opening／reply_check；chat_agent 用 reply | `NO_CLOUD_REPLY` |
| pipeline 的 escalate kind＝chat（「我住 X」，[0024](../decisions/0024-home-city-and-answer-timeout.md)；不跑 `intent_guard`，Fast Path 已經命中） | reply | 「我住 X」的固定句 |
| pipeline 的任務控制（main-flow C 步驟 4 的 task） | status／cancelled | `TASK_STATUS_REPLY`／`TASK_CANCEL_REPLY` |

- 有雲端 → `companion.build_user_message`（純敘事：Chat 對話軌道 `memory.STORE.chat_turns`、工具歷程軌道 `memory.STORE.action_history` 最新 5 筆的事實句（前景操作寫成「使用者說…時，它…」，背景任務寫成收工／沒成／被喊停）、看板、使用者這句（整句 `ctx.normalized`）、note、fact、場景句、心情與 `emotion_va.score` 的白話直覺、開場別重複、收尾）→ `cloud_client.chat(CHAT_SYSTEM_PROMPT, 不帶工具, CHAT_MAX_TOKENS, CHAT_SAMPLING, no_cache)`；`step["route"]="chat"`、`step["chat_scene"]`。
- 不採用，改回固定句：
  - CloudError、`length`、空字串（記 `step["chat_dropped"]`）。
  - `check_claims`（G1）或場景在 `slow_path.CLAIM_SCENES`（opening、reply_check、status 與旁白的 progress、slow、failure、unmet）時，`claims_done` 判定為完成宣稱（記 `step["claims_blocked"]`）。
  - `slow_path.promised_tools`（「我去／幫你／這就／馬上＋具體動作」）的承諾：`launched`（背景任務剛啟動）→ 記在 `step["promised"]`，由 `launch_agent` 交給 `TaskManager.attach_promise`（見 agent-tasks.md M）；否則承諾的工具不在這一句的 `ctx.calls` 裡 → 換成 `unmet` 參數的固定句（預設 `NO_ACTION_REPLY`），記 `step["promise_unmet"]`。
- 採用的文字放進 `ctx.replies`、`ctx.ai_reply=True`；場景在 `companion.CHAT_TRACK_SCENES`（reply、reply_check）時寫進 Chat 對話軌道（`memory.STORE.add_chat_turn`）。固定句不寫。
- 沒有雲端、熔斷 → 回固定句，不呼叫本機模型（本機不聊天，[0037](../decisions/0037-three-tier-routing.md)）；固定句是失敗前綴（`NO_CLOUD_REPLY`）時同時寫進結果（狀態算失敗）。

## K. validate_calls（本機規劃與背景 Agent 共用，依序）

階段：執行階段（`command_worker` 執行緒），在規劃之後、執行之前。

`blocked`（只有背景 Agent 傳）：工具名稱在這一句 fastpath 用過（網路查詢類 `web_search_or_open_url`、`site_search`／`context_search`、`federated_search`、`web_answer` 算同一個）就不執行，記在 `meta["cloud_blocked"]`，不算拒絕。檢查的是模型原本的名稱，以及改寫、本機導向之後真正要執行的名稱。

兩個呼叫端：本機規劃（`schemas` 不傳，用本機 `TOOLS_SCHEMA`）與背景 Agent 的 PREFLIGHT（傳 `agent_schemas`，有傳就是 Agent 模式）。Agent 模式不導回本機；查與開：`web_answer` 照用，開網頁類只有原句明說要開（`query_intent.explicit_open`，只認動詞）才開（網址只放行原句字面出現的與說到的詞庫網站首頁），沒明說 → 有 `web_answer` 就改成它，沒有就照下面的舊規則（搜尋意圖守門、網站首頁、轉交用原話）；回傳 Agent 的工具名稱。

1. 格式／JSON
2. `validate_tool_call(schemas)`：唯一的信任邊界（未知工具或參數、缺必填、型別錯、enum 不符一律拒絕；App 必須在詞庫或已安裝清單；專案只從白名單解析）
3. `target_error`：句子有代名詞時，對象必須可以追溯
4. （Agent）查與開，見上；之後的守門用改寫後的工具
   `web_search_or_open_url`：`_search_intent_error`；被拒時，`site_open_home` 可以放寬成網站首頁
5. `front_action`：句子說關閉時不得是 `minimize`
6. `site_search`：`_search_intent_error`
7. `local_miss` 時，query 換成原話
8. （本機）沒有 `local_miss` 的搜尋：`_local_reroute`（本機優先導向）
9. 工具名稱封鎖（`CLOUD_TOOL_TARGETS` 的本機名稱也算）；回傳模型的名稱，Agent 的別名（`site_search` → `context_search`、`dark_mode` → `system_power_action`）在 `agent_execute` 才換
