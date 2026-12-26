# Slow Path：前景 Chat 回話與計畫驗證

Fast Path 沒命中的子句（slow 段），以及找檔案 0 筆後的轉交（`local_miss`），有雲端時都由 `slow_path.execute_slow_path` 處理：前景 Chat 先回話，再把原句與這次的回話交給背景 Agent 判斷要不要動手。沒有雲端時走 `pipeline._no_cloud`。主流程見 [main-flow.md](main-flow.md)，背景任務見 [agent-tasks.md](agent-tasks.md)。相關決策：[0038 否定範圍](../decisions/0038-negation-scope.md)、[0039 雙發](../decisions/0039-chat-agent-dual-track.md)、[0009 雲端](../decisions/0009-cloud-optional.md)、[0011 雲端工具](../decisions/0011-cloud-tools-and-site-open.md)、[0022 長尾回答](../decisions/0022-web-answer.md)、[0023 查詢路由](../decisions/0023-query-routing.md)、[0024](../decisions/0024-home-city-and-answer-timeout.md)（只聊天的一步）。

```mermaid
flowchart TD
    Input["slow 段原句，或 local_miss 轉交"] --> HasCloud{"cloud_client.available"}
    HasCloud -- "有雲端" --> Chat[["chat_lane（reply）<br/>前景 Chat 一次，不帶工具"]]
    HasCloud -- "沒有，slow 段" --> Cand{"逐子句<br/>match(candidates=True, answer=False)"}
    HasCloud -- "沒有，local_miss" --> Miss["⚠️ local_miss_reply：找不到"]
    Cand -- "有候選" --> RunCand["✅ 執行候選（status＝fallback）"]
    Cand -- "沒有" --> NoCloud["⚠️ NO_CLOUD_REPLY<br/>沒處理的子句合成一則"]
    Chat -- "採用" --> Reply["回覆寫入 ctx.replies<br/>與 Chat 對話軌道"]
    Chat -- "claims_done" --> NoAction["💬 NO_ACTION_REPLY"]
    Chat -- "CloudError、length、沒有文字" --> Fixed["⚠️ NO_CLOUD_REPLY"]
    Reply --> CanLaunch{"有 ctx.runner，<br/>而且雲端還能用？"}
    NoAction --> CanLaunch
    Fixed --> CanLaunch
    CanLaunch -- "是" --> Launch["runner.launch<br/>原句＋front_reply → 背景 Agent"]
    CanLaunch -- "否" --> Done["只有回話，不啟動任務"]
    Launch --> Promise["attach_promise、note_spoken<br/>承諾與節流交給背景"]
```

## D. slow 段

階段：執行階段（`command_worker` 執行緒）；前景只等 Chat 一次，背景任務在 `agent-N` 執行緒。決策見 [0038](../decisions/0038-negation-scope.md)、[0039](../decisions/0039-chat-agent-dual-track.md)。

只有一條路線，沒有前置分流：否定、敘述、提問、閒聊、要做的事都一樣。否定守門（`fast_path.negation_blocked`）只決定 Fast Path 要不要命中；slow 段的否定、敘述由 Agent 判斷（提示詞規則 8：不呼叫任何工具）。

- **有雲端** → `slow_path.execute_slow_path`：
  1. `slow_path.chat_lane("reply", check_claims=True, launched=True)`：前景 Chat 回話一次、不帶工具。採用的文字記在 `step["chat_text"]`。
  2. Chat 失敗（逾時、`length`、空字串、格式錯）前景回 `NO_CLOUD_REPLY`，任務照樣啟動，只是沒有回話可以附。雲端因此變成不能用（熔斷、金鑰被拒）就不啟動，Agent 也連不上；沒有 `ctx.runner` 時也只聊天。
  3. `ctx.runner.launch`（立刻回來）：帶原句、`front_reply`＝Chat 這次採用的回話、目前視窗、這一句做過的 `ctx.calls`、`blocked`＝`slow_path.fastpath_tools`（這一句 Fast Path 用過的工具，成功或失敗都算）、可以指代的對象（最近 `WAKE_SESSION_S`（60 秒）內成功的＋本句前面步驟的）、`web`、啟動時的前景 App、這一句的原話 `said`。
     - 一般 slow 段是 `origin="chat"`：排出步驟前看板不顯示，空計畫安靜結束，看不到電源工具。
     - `local_miss` 是 `origin="agent"`：看板立刻顯示，空計畫由旁白直接送「找不到」。
  4. 回話裡的承諾（`step["promised"]`）交給 `TaskManager.attach_promise`；採用的回話算這個任務的一則旁白（`Narrator.note_spoken`），文字記成任務的 `last_narration`。`step["route"]="agent"`、`step["task_id"]`。
- **沒有雲端**：
  - slow 段 → `pipeline._no_cloud`：每個子句用 `match(candidates=True, answer=False)` 再看一次，有 Fast 候選（歧義而被擋下的第 1 名）就執行；其餘合成一則 `NO_CLOUD_REPLY`（同時寫進結果，狀態算失敗）。被否定守門擋下的句子沒有候選，不會執行。
  - `local_miss` → `slow_path.local_miss_reply`（「找不到」並說明原因）。
- **背景 Agent 的實作**（`slow_path.agent_plan`、`slow_path.agent_preflight`、`slow_path.agent_fallback`、`slow_path.agent_execute`、`slow_path.narration_text`，由 `task_runner` 注入 `agent.ThinAgentFSM`）：見 [agent-tasks.md](agent-tasks.md) L、M。

**前景 Chat** `slow_path.chat_lane`：不帶工具呼叫雲端一次，文字只拿來顯示、不進路由。呼叫端與場景：

| 呼叫端 | 場景 | 失敗時的固定句 |
|---|---|---|
| `execute_slow_path`（`check_claims`、`launched`） | reply | `NO_CLOUD_REPLY`；`local_miss` 而且雲端已經不能用時是「找不到」 |
| pipeline 的 escalate kind＝chat（「我住 X」，[0024](../decisions/0024-home-city-and-answer-timeout.md)；Fast Path 已經命中） | reply | 「我住 X」的固定句 |
| pipeline 的任務控制（main-flow C 步驟 4 的 task） | status／cancelled | `TASK_STATUS_REPLY`／`TASK_CANCEL_REPLY` |

- 有雲端 → `companion.build_user_message`（純敘事：Chat 對話軌道 `memory.STORE.chat_turns`、工具歷程軌道 `memory.STORE.action_history` 最新 5 筆的事實句（前景操作寫成「使用者說…時，它…」，背景任務寫成收工／沒成／被喊停）、看板、使用者這句（整句 `ctx.normalized`）、note、fact、場景句、心情與 `emotion_va.score` 的白話直覺、開場別重複、收尾）→ `cloud_client.chat(CHAT_SYSTEM_PROMPT, 不帶工具, CHAT_MAX_TOKENS, CHAT_SAMPLING, no_cache)`；`step["route"]="chat"`（啟動任務後改成 agent）、`step["chat_scene"]`。
- 不採用，改回固定句：
  - CloudError、`length`、空字串（記 `step["chat_dropped"]`）。
  - `check_claims` 或場景在 `slow_path.CLAIM_SCENES`（status 與旁白的 progress、slow、failure、unmet）時，`slow_path.claims_done` 判定為完成宣稱（記 `step["claims_blocked"]`）：`check_claims` 換成 `NO_ACTION_REPLY`，其他換成該場景的固定句。
  - `slow_path.promised_tools`（「我去／幫你／這就／馬上＋具體動作」）的承諾：`launched`（接著會啟動背景任務）→ 記在 `step["promised"]`；否則承諾的工具不在這一句的 `ctx.calls` 裡 → 換成 `unmet` 參數的固定句（預設 `NO_ACTION_REPLY`），記 `step["promise_unmet"]`。
- 採用的文字放進 `ctx.replies`、`ctx.ai_reply=True`；場景在 `companion.CHAT_TRACK_SCENES`（reply）時寫進 Chat 對話軌道（`memory.STORE.add_chat_turn`）。固定句不寫。
- 沒有雲端、熔斷 → 回固定句；固定句是失敗前綴（`NO_CLOUD_REPLY`）時同時寫進結果（狀態算失敗）。

## K. validate_calls（背景 Agent 的計畫，依序）

階段：背景任務執行緒（`agent-N`），PREFLIGHT，在規劃之後、執行之前。

`blocked`：工具名稱在這一句 Fast Path 用過（網路查詢類 `web_search_or_open_url`、`site_search`／`context_search`、`federated_search`、`web_answer` 算同一個）就不執行，記在 `meta["cloud_blocked"]`，不算拒絕。檢查的是模型原本的名稱，以及改寫之後真正要執行的名稱。

1. 格式／JSON
2. `validate_tool_call(schemas)`：唯一的信任邊界（未知工具或參數、缺必填、型別錯、enum 不符一律拒絕；App 必須在詞庫或已安裝清單；專案只從白名單解析）
3. `target_error`：句子有代名詞時，對象必須可以追溯
4. 查與開：`web_answer` 照用；開網頁類只有原句明說要開（`query_intent.explicit_open`，只認動詞）才開，網址只放行原句字面出現的與說到的詞庫網站首頁；沒明說 → 有 `web_answer` 就改成它，沒有就照下面的規則
5. `web_search_or_open_url`（沒明說要開、也沒有 `web_answer`）：`_search_intent_error`；被拒時，`site_open_home` 可以放寬成網站首頁
6. `front_action`：句子說關閉時不得是 `minimize`
7. `site_search`：同 5 的 `_search_intent_error`
8. `local_miss` 時，query 換成原話
9. 工具名稱封鎖（`CLOUD_TOOL_TARGETS` 的本機名稱也算）；回傳模型的名稱，Agent 的別名（`site_search` → `context_search`、`dark_mode` → `system_power_action`）在 `agent_execute` 才換
