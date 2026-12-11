# Slow Path：LLM 規劃與驗證

Fast Path 沒命中的子句（slow 段），以及找檔案 0 筆後的轉交（`local_miss`），都由 `slow_path.execute_slow_path_llm` 處理。主流程見 [main-flow.md](main-flow.md)。相關決策：[0007 G1](../decisions/0007-no-model-for-negation.md)、[0009 雲端](../decisions/0009-cloud-optional.md)、[0011 雲端工具](../decisions/0011-cloud-tools-and-site-open.md)、[0021](../decisions/0021-weather-answer.md)（`answer_mode`）、[0022 長尾回答](../decisions/0022-web-answer.md)、[0023 查詢路由](../decisions/0023-query-routing.md)（轉交走雲端、不憑記憶回答）、[0024](../decisions/0024-home-city-and-answer-timeout.md)（只聊天的一步）、[0037 三層路由](../decisions/0037-three-tier-routing.md)（本機先、需要時才上雲端、工具名稱封鎖、G1 有雲端時只聊天）。

```mermaid
flowchart TD
    Input["slow 段原句"] --> Guard{"intent_guard<br/>local_miss 時不跑"}
    Guard -- "no_action 且沒有雲端" --> NoAction["💬 NO_ACTION_REPLY<br/>不呼叫任何模型"]
    Guard -- "no_action 且有雲端" --> ChatOnly[["chat_lane（reply）<br/>G1_NOTE，不帶工具"]]
    ChatOnly -- "CloudError、length、沒有文字、claims_done 或承諾對不上" --> NoAction
    ChatOnly -- "文字回覆" --> Reply["回覆寫入 ctx.replies<br/>與 Chat 對話軌道"]
    Guard -- "一般／info_question" --> Local[["plan_slow_path<br/>SYSTEM_PROMPT＋TOOLS_SCHEMA"]]
    Local --> Validate{"validate_calls"}
    Validate -- "通過的 calls" --> LocalRun["逐個 run_tool<br/>chat_reply 只標記"]
    Validate -- "沒有 calls 而且要看畫面" --> Screen["read_screen 補救"]
    Local -- "LLMError" --> Need{"needs_cloud"}
    LocalRun --> Need
    Need -- "否" --> Done["✅／❌ 動作結果"]
    Need -- "只選 chat_reply 且有雲端" --> Lanes{"verify_query？<br/>動作詞或要看畫面？"}
    Lanes -- "會變的事實" --> WebAnswer["web_answer（U12）"]
    Lanes -- "沒有動作詞" --> ChatOnly2[["chat_lane（reply）"]]
    ChatOnly2 -- "文字回覆" --> Reply
    ChatOnly2 -- "失敗" --> NoCloud
    Lanes -- "有動作詞或要看畫面" --> Cloud
    Need -- "是且有雲端（其他）" --> Cloud[["_execute_cloud<br/>blocked＝fastpath_tools"]]
    Need -- "是且沒有雲端" --> AnyAction{"本機有執行<br/>chat_reply 以外的動作？"}
    Cloud -- "CloudError／沒有回應" --> AnyAction
    Cloud -- "回應" --> CloudRun["validate_calls（含封鎖）→ run_tool<br/>文字依採用規則"]
    CloudRun --> Reply
    AnyAction -- "是" --> Done
    AnyAction -- "否" --> NoCloud["⚠️ NO_CLOUD_REPLY<br/>local_miss 時回「找不到」"]
```

## D. execute_slow_path_llm

階段：執行階段（`command_worker` 執行緒）；`intent_guard` 擋下時不呼叫本機 LLM、不執行任何工具。決策見 [0037](../decisions/0037-three-tier-routing.md)。

- **`intent_guard`**（`local_miss` 時不跑）
  - `no_action`（任一子句是否定／敘述）→ 不呼叫本機 LLM、不執行任何工具：
    - 有雲端 → `chat_lane("reply", note＝companion.G1_NOTE, fallback＝NO_ACTION_REPLY, check_claims)`：不帶工具；回覆被 `slow_path.claims_done` 判定為完成宣稱（已（經）（幫你）打開／關／調／設定…）→ 換回 `NO_ACTION_REPLY`，記 `step["claims_blocked"]`。
    - 沒有雲端、CloudError、`length`、沒有文字 → 回 `NO_ACTION_REPLY`，不呼叫任何模型。
  - `info_question`（每個子句都是資訊提問）→ 照常規劃，但執行前丟掉 `STATE_TOOLS`（本機、雲端兩步都丟）。
- `targets`＝memory 裡最近 `WAKE_SESSION_S`（60 秒）內成功的對象 ∪ 本句前面步驟的對象（給「它」的對象守門用）。
- **本機先** → `plan_slow_path`：`_llm(SYSTEM_PROMPT＋build_user_message(含本機搜尋結果), PLAN_TIMEOUT_S（10 秒）, max_tokens 192)` → `validate_calls`；`step["route"]="local"`，記 `local_ms`。
  - `LLMError` → 記 `step["local_error"]`，本機什麼都沒做，往下升級。
  - 沒 calls 也沒被拒、而且原句要看畫面（`_is_look_at_screen`）→ `read_screen` 補救，結果本身就是回覆，不升級。規劃呼叫的 content 不採用。
  - 有 calls → 逐個 `run_tool`（在呼叫雲端之前就執行）。`chat_reply` 不呼叫模型，只回「需要雲端回話」的標記。
- **`slow_path.needs_cloud`**（純函式）：`LLMError`、沒有任何 call（含全部被拒、被 `info_question` 丟光）、或選了 `chat_reply` → 升級，記 `step["needs_cloud"]`；否則回本機的結果，雲端 0 次。
- **本機只選 `chat_reply`**（有雲端、沒有 `LLMError`、沒有被拒、不是 `local_miss`；計畫 v1_0_chat_agent §2.1）：
  - `verify_query(原句)` 成立、網路查詢類沒被這一句用過 → 直接 `web_answer`（U12，查詢字用原話，記 `[Route 導向] 不憑記憶回答`），不呼叫 Chat。
  - 沒有動作詞（`query_intent.has_action_cue`）、也不是要看畫面 → `chat_lane("reply", fallback＝NO_CLOUD_REPLY)`。
  - 其他（有動作詞、要看畫面）→ 照下面的雲端規劃（第 7 步改成背景 Agent）。
- **雲端**（`cloud_client.available()`）→ `_execute_cloud(blocked＝fastpath_tools(ctx))`，記 `cloud_ms`，`llm_ms`＝`local_ms`＋`cloud_ms`。
  - `slow_path.fastpath_tools`：這一句 `ctx.calls` 裡 Fast Path 與本機 LLM 呼叫過的工具名稱（成功或失敗；不含雲端自己執行的與 `chat_reply`）。本機 `LLMError` 時這一段沒有本機工具，只封鎖同句前面的 Fast Path。
  - `local_miss`（找我的 X 本機 0 筆）時：user 訊息附本機搜尋結果，網頁搜尋用原話、不導回本機；模型沒有選任何動作 → `local_miss_reply`。
  - user 訊息＝`build_user_message`（原句＋名稱對照＋目前視窗）＋最近對話（`memory.STORE.render`，最多 `MEMORY_TURNS`（25 輪），含這一句已做的事）＋「這一句本機已用過的工具：…（這些不要再呼叫）」（`web` 時最後再加「## 今天日期」，台北時間）→ `cloud_client.chat(CLOUD_SYSTEM_PROMPT, cloud_tools(web))`，逾時 `CLOUD_SAFETY_TIMEOUT_S`（60 秒）；`web`＝`search_client.available()`（有 `BRAVE_API_KEY`），沒有時工具清單就是 `CLOUD_TOOLS`。工具清單每句固定，不因封鎖縮減。
  - → `split_chat_texts`（把 `chat_reply(text)` 抽成文字）→ `validate_calls(cloud_schemas(web), blocked)`；被封鎖的記 `step["cloud_blocked"]`（模型原本的工具名稱），log `⏭️ 這一句已經用過，雲端不再執行`。
  - CloudError，或沒有工具、沒有文字、也沒有被封鎖 → `step["route"]="local"`、`cloud_fallback`，回到下面「沒有雲端」那一步（不改用本機模型聊天）。
  - 執行通過的 calls（`_run_cloud_tool`，索引記在 `ctx.cloud_calls`）。
  - **不憑記憶回答**：沒有工具、沒有被拒絕、只回文字，網路查詢類沒被封鎖，而 `query_intent.verify_query(原句)` 成立 → 不採用那段文字，改執行 `web_answer`（查詢字用原話），記 `[Route 導向] 不憑記憶回答`；沒有搜尋金鑰時照 0023 第 4 條開搜尋頁。
  - 文字回覆只在沒有被拒絕、丟棄、失敗時採用；只是被封鎖照常採用，但被封鎖的工具在 fastpath 失敗了就不採用。`read_screen`、`web_answer` 的結果本身就是回覆（同時有 content 時不採用）。
- **沒有雲端或雲端沒處理**：
  - 本機 `LLMError` → 拋出，由 `pipeline` 的 `_recover_slow_segment` 補救（與以前相同）。
  - 本機執行了 `chat_reply` 以外的動作 → 只回各動作的結果。
  - 本機什麼都沒做 → 回 `NO_CLOUD_REPLY`（`⚠️ 沒有雲端 AI，這句沒有處理：「…」`，同時寫進結果，狀態算失敗；本機選的全部被拒時狀態維持 `rejected`）；`local_miss` 時回 `local_miss_reply`（「找不到」）。

**前景 Chat** `slow_path.chat_lane`（pipeline 的 escalate kind＝chat：「我住 X」，[0024](../decisions/0024-home-city-and-answer-timeout.md)；上面 G1 的 `no_action`；本機只選 `chat_reply` 又沒有動作詞）：「我住 X」不跑 `intent_guard`（Fast Path 已經命中）。

- 有雲端 → `companion.build_user_message`（純敘事：Chat 對話軌道 `memory.STORE.chat_turns`、工具歷程軌道 `memory.STORE.action_history` 裡背景任務的 1～2 筆事實、使用者這句（整句 `ctx.normalized`）、note、場景句、心情與 `emotion_va.score` 的白話直覺、開場別重複、收尾）→ `cloud_client.chat(CHAT_SYSTEM_PROMPT, 不帶工具, CHAT_MAX_TOKENS, CHAT_SAMPLING, no_cache)`；`step["route"]="chat"`、`step["chat_scene"]`。
- 不採用：CloudError、`length`、空字串 → fallback；`check_claims`（G1）時 `claims_done` → fallback；`slow_path.promised_tools`（「我去／幫你／這就／馬上＋具體動作」）不在這一句的 `ctx.calls` 裡 → `unmet`（預設 `NO_ACTION_REPLY`，「我住 X」用它的固定句），記 `step["promise_unmet"]`。
- 採用的 `reply` 文字寫進 Chat 對話軌道（`memory.STORE.add_chat_turn`）；fallback 不寫。
- 沒有雲端、熔斷 → 回固定句，不呼叫本機模型（本機不聊天，[0037](../decisions/0037-three-tier-routing.md)）；fallback 是 `NO_CLOUD_REPLY` 時同時寫進結果（狀態算失敗）。

## K. validate_calls（本機、雲端共用，依序）

階段：執行階段（`command_worker` 執行緒），在規劃之後、執行之前。

`blocked`（只有雲端那一步傳）：工具名稱在這一句 fastpath 用過（網路查詢類 `web_search_or_open_url`、`site_search`／`context_search`、`federated_search`、`web_answer` 算同一個）就不執行，記在 `meta["cloud_blocked"]`，不算拒絕。檢查的是模型原本的名稱，以及改寫、本機導向之後真正要執行的名稱。

1. 格式／JSON
2. `validate_tool_call(schemas)`：唯一的信任邊界（未知工具或參數、缺必填、型別錯、enum 不符一律拒絕；App 必須在詞庫或已安裝清單；專案只從白名單解析）
3. `target_error`：句子有代名詞時，對象必須可以追溯
4. 有 `web_answer`（雲端且有搜尋金鑰）時，依原句的 `answer_mode` 改寫：`web_answer` 但原句要看畫面 → `web_search_or_open_url`；`web_search_or_open_url`／`site_search` 但原句是在問事情 → `web_answer`（query 沿用）；之後的守門用改寫後的工具
   `web_search_or_open_url`：`_search_intent_error`；被拒時，`site_open_home` 可以放寬成網站首頁
5. `front_action`：句子說關閉時不得是 `minimize`
6. `site_search`：`_search_intent_error`
7. `local_miss` 時，query 換成原話
8. 沒有 `local_miss` 的搜尋：`_local_reroute`（本機優先導向）
9. `CLOUD_TOOL_TARGETS`（`site_search` → `context_search`）
