# 背景任務：Agent 規劃、一步一步執行、Hook 閉環與旁白

範圍：`slow_path.launch_agent` 把一句交給背景之後的事：`task_runner.TaskRunner` 的執行緒與排隊、`agent.ThinAgentFSM` 的狀態機、EventBus 的 Hook、`narrator.Narrator` 的旁白。怎麼走到背景（`cloud_lanes`）見 [slow-path.md](slow-path.md) D 章，任務控制（好了沒／算了）與前景讓位見 [main-flow.md](main-flow.md)；決策見 [0039](../decisions/0039-chat-agent-dual-track.md)，計畫見 [v1.0 前景 Chat＋背景 Agent](../plans/completed/v1_0_chat_agent.md)。

```mermaid
flowchart TD
    Launch["slow_path.launch_agent<br/>入口：cloud_lanes 分線，或 intent_guard 的 reference<br/>runner.launch → 前景 Chat 開場"]
    Pool{"進行中的任務<br/>少於 AGENT_MAX_CONCURRENT？"}
    Queued[("queued")]
    Fsm["agent.ThinAgentFSM.tick()<br/>PLANNING → PREFLIGHT → EXECUTING ⇄ REPLANNING"]
    Bus["tasks.TaskManager.transition<br/>→ EventBus 依優先序跑 Hook"]
    Narr["narrator.Narrator.tick()<br/>旁白執行緒每 NARRATE_POLL_S"]
    Ui["✅ task／narration 事件<br/>終端機印旁白、送桌面"]
    Launch --> Pool
    Pool -- "是" --> Fsm
    Pool -- "否" --> Queued
    Queued -. "前面的任務結束" .-> Fsm
    Fsm --> Bus
    Bus -. "narrate Hook 排進佇列" .-> Narr
    Narr --> Ui
```

## L. 任務的一生

階段：背景任務執行緒（`agent-N`，每個任務一條）；旁白執行緒。決策見 [0039](../decisions/0039-chat-agent-dual-track.md)

```mermaid
flowchart TD
    Plan[["slow_path.agent_plan<br/>雲端 Agent（AGENT_SYSTEM_PROMPT）"]]
    Pre{"slow_path.agent_preflight<br/>看不到的工具、validate_calls、提問守門"}
    Empty{"計畫是空的？"}
    Fallback["slow_path.agent_fallback<br/>看畫面補 read_screen／local_miss／會變的事實補 web_answer"]
    Veto{"safety Hook<br/>agent.safety_veto＋task_runner.front_veto<br/>＋動作帳（已經做過、後來改了主意 → 略過這步）"}
    Exec["slow_path.agent_execute<br/>任務自己的 ExecContext（拿資源鎖）"]
    Replan{"還能重新規劃？<br/>（最多 1 次）"}
    Ok["✅ succeeded"]
    Line{"origin=chat 的第一關，<br/>而且 Chat 的台詞有提議？"}
    Await[("awaiting<br/>TaskRunner 留著等下一句")]
    EmptyEnd["⏭️ succeeded（empty）"]
    Fail["❌ failed"]
    Cancel["⏭️ cancelled"]
    Declined["⏭️ cancelled（declined，不出聲）"]
    Plan --> Pre
    Pre -- "任一步被拒" --> Replan
    Pre -- "通過" --> Empty
    Empty -- "是" --> Fallback
    Fallback -- "還是沒有" --> Line
    Line -- "是：第二關" --> Plan
    Line -- "否" --> EmptyEnd
    Fallback -- "補了一步" --> Veto
    Empty -- "否，第二關的計畫" --> Await
    Await -- "下一句整句肯定" --> Veto
    Await -- "其他句子、逾時、關閉" --> Declined
    Empty -- "否" --> Veto
    Veto -- "否決" --> Replan
    Veto -- "通過" --> Exec
    Exec -- "失敗" --> Replan
    Exec -- "成功、還有下一步" --> Veto
    Exec -- "做完" --> Ok
    Replan -- "是" --> Plan
    Replan -- "否" --> Fail
    Exec -. "使用者說算了（下一次 tick 前生效）" .-> Cancel
```

1. `slow_path.launch_agent` 呼叫 `task_runner.TaskRunner.launch`：`tasks.TaskManager.create`（`origin`、啟動時的前景 App、`local_miss`、`blocked`＝這一句 fastpath 用過的工具），建立 `agent.ThinAgentFSM`；進行中的任務少於 `AGENT_MAX_CONCURRENT`（2）就起一條執行緒，否則排隊（`queued`），前面的任務結束時依序開始。關閉中（`shutdown` 之後）不建任務、回 None，`launch_agent` 回固定句 `slow_path.NO_NEW_TASK_REPLY`（不呼叫 Chat、不說已經接下）。
   同一件事還沒做完（原句去掉標點與空白相同，`TaskManager.same_request`，含規劃中的靜默任務）→ `launch_agent` 不建新任務，前景走 status 場景照看板說進度。
2. PLANNING：`slow_path.agent_plan` 呼叫雲端 Agent（`AGENT_MAX_TOKENS`、`reasoning_effort` high）。user 訊息是 `slow_path.agent_user_message`：原句、名稱對照、目前視窗、`memory.STORE.render_agent`（工具歷程＋使用者原句，連啟動這一句最多 `AGENT_CHAT_CONTEXT_TURNS`（2）句，對話軌道裡跟啟動這一句相同的不重複算；不含 Chat 的回覆與旁白）、本機已用過的工具、今天日期；重啟的任務多一段 `## 上次沒做成`（上次的原句、原本的計畫 `last_plan`、結果的事實句、當時的提議台詞）。工具是 `cloud_client.agent_tools(web, origin)`（`agent.visible_tools`：`origin="chat"` 看不到電源工具）。
   計畫裡連續相同的 (工具, 參數) 最多留 `AGENT_REPEAT_LIMIT`－1 個，多的丟掉（模型用重複呼叫加量不是迴圈，不讓斷路器把整個任務判失敗）；超過 `AGENT_MAX_STEPS`（6）的截掉。
3. PREFLIGHT：`slow_path.agent_preflight` 每一步各自過：這個任務看不到的工具 → 被拒；`slow_path.validate_calls`（傳 `agent_schemas`；查與開：沒明說要開的開網頁改成 `web_answer`）；提問句不執行會改變狀態的動作（重啟判斷除外：它只到 `awaiting`）。重啟的任務：這一句檢查不過的步驟（重啟判斷是每一步）改用上次的原句＋提議台詞再檢查一次，開 App／專案的對象還要出現在上次的話裡（`slow_path.named_in`）：只能做上次那件事。任一步被拒 → 整份不執行，帶著原因重新規劃；只是被封鎖（這一句 fastpath 用過）的步驟略過。
4. 第一份計畫是空的：`slow_path.agent_fallback` 補一步（要看畫面 → `read_screen`；`origin="agent"` 的 `local_miss` → 記下「找不到」；會變的事實 → `web_answer`），補不出來就結束成 EMPTY；`origin="chat"` 先看有沒有 Chat 的提議（第 5 點）。
5. 第二關（Chat 的提議，計畫 [2026-12-15 交接](../plans/active/2026-12-15-chat-agent-handoff.md) §3.3、§3.4）：前景 Chat 的台詞通過 `query_intent.proposal_cue` 時，`launch_agent` 交給 `tasks.TaskManager.attach_chat_line`（鎖內）：第一關還沒結束 → 記在任務上（kept），第一關 EMPTY 時 `tasks.TaskManager.close_line` 取走、同一個任務跑第二關；第一關已經 EMPTY → `task_runner.TaskRunner.launch_proposal` 另建 `origin="chat"` 任務直接跑第二關（late）；已經排出步驟 → 忽略。第二關的 user 訊息多一段 `## 它剛提議`（只有這一關看得到台詞），preflight 的原句檢查改看台詞，不補步驟。通過 → 不執行，`awaiting`（帶計畫的事實句 `agent.plan_fact`），`TaskRunner` 留著當待確認的提議（同時最多一個，新的作廢舊的）；被拒或 EMPTY → 安靜結束成 EMPTY。
   下一句開頭 `pipeline` 用 `task_runner.TaskRunner.take_proposal` 取走：整句只有一個子句而且 `sources.is_yes` → `slow_path.approve_proposal`（`TaskRunner.approve` 重新排進 AgentPool、Chat opening 應一聲），照驗過的計畫執行、不重新規劃；其他句子 → `TaskRunner.decline`（cancelled，`kind="declined"`），這一句照原路走。`PROPOSAL_TTL_S`（60 秒）沒回答由旁白執行緒作廢；關閉時一併作廢。
6. EXECUTING：每一步執行前先讓前景（`TaskRunner.foreground_busy`，前景這句做完才繼續），再過 safety Hook：`agent.safety_veto`（必須是目前這一步、這個階段看得到、不在 `blocked`）與 `task_runner.front_veto`（`front_action` 執行前前景 App 必須和啟動時一樣，換了就否決，不對換過的視窗動手）。通過後再查 `TaskRunner` 的動作帳（計畫 2026-12-15 交接 §3.5；前景每段做完 `TaskRunner.note_foreground` 記下成功的動作，任務每步成功也記，各帶下令順序）：比這個任務晚下的指令（前景、或比它晚建立的任務）做了相反動作（`agent.opposite_action`：開／關同一個 App、深／淺色、靜音／解除、亮度上／下）→ 這步不做，事實句 `agent.changed_fact`「使用者後來改了主意」；任務建立（或核准）後前景做過同一個動作（`agent.same_action`）→ 這步不重做，事實句 `agent.done_fact`。略過的步驟不算失敗、不進 calls，接著做下一步。都沒有才 `slow_path.agent_execute`（拿該工具的資源鎖，只在任務之間互斥），每一步重設任務自己的 `ExecContext`。
7. 一步失敗或被否決 → REPLANNING：原計畫的 `tool_calls`＋每步一則 `role: tool`（事實句、被拒原因、沒有執行）再問一次 Agent；最多 1 次，用完就 FAILED。計畫停在資訊採集（`web_answer`、`read_screen` 等 `yield_to_replan` 的工具）時，帶著結果用掉這一次重新規劃。提議的任務不重新規劃（新排出的步驟沒經過同意）。
8. 使用者說「算了」（`pipeline` 的任務控制）→ `tasks.TaskManager.cancel`，下一次 tick 前生效，做完的步驟不復原。
9. 期限：旁白執行緒每一輪先看開始執行（排隊、`awaiting` 的時間不算，提議從核准起算）超過 `AGENT_TASK_DEADLINE_S`（90 秒）還沒結束的任務 → 取消、`fail_reason=deadline`、強制 FAILED（終態旁白照常講失敗），並放掉 AgentPool 的位置讓排隊的開始；卡在雲端或工具裡的執行緒回來時，FSM 看到任務已結束就收工（做完的那一步只記進 calls）。
10. 生命週期與重啟（計畫 2026-12-15 交接 §3.6）：`TaskManager.forget_done` 只留最新結束的一件。`TaskManager.restartable`：沒有進行中的任務（含 `awaiting` 與規劃中的靜默任務）、最新結束的那件在 `RETRY_WINDOW_S`（120 秒）內、它是 Chat 提議過的 EMPTY 或 failed、這條鏈還沒重啟過（作廢的重啟判斷不算）→ 下一句走到複雜路線時任務帶 `retry_of`（建立即可見），Agent 看「上次沒做成」自己判斷要重做、做新的事、還是不用做；請求句照計畫直接做，提問句與 G1 句（`slow_path.launch_retry_judge`）是重啟判斷（`judge`，同提議：只到 `awaiting` 或 EMPTY，規劃失敗也安靜結束），下一句點頭才執行。每條鏈最多重啟一次；不設追問詞表。
11. `task_runner.stop`（關閉服務）取消全部任務，執行緒最多等 `EXTERNAL_TIMEOUT_S`；`--text` 一次性模式先 `TaskRunner.drain` 等背景做完再收。

## M. Hook 閉環與旁白

階段：背景任務執行緒（Hook 同步執行）；旁白執行緒（`NARRATE_POLL_S`（0.2 秒）一輪）。決策見 [0039](../decisions/0039-chat-agent-dual-track.md)

```mermaid
flowchart TD
    Trans["tasks.TaskManager.transition<br/>唯一能改狀態的入口"]
    Board["tasks.board_hook<br/>送 UI 的 task 事件＋logs/runtime/tasks.jsonl"]
    Promise["tasks.Promises<br/>slow 計時（awaiting 不計）"]
    Mem[("memory.STORE.add_action<br/>終態寫進工具歷程軌道")]
    Queue[("narrator.Narrator 佇列")]
    Gate{"narrator.TalkerGate<br/>前景正在講？"}
    Direct{"最後一步是 read_screen／web_answer？"}
    Chat[["slow_path.narration_text<br/>雲端 Chat（不帶工具）"]]
    Fixed["⚠️ 固定文字<br/>narrator.FIXED_OK／FIXED_FAIL／FIXED_EMPTY"]
    Send["✅ narration 事件"]
    Trans --> Board
    Board --> Promise
    Promise --> Mem
    Mem --> Queue
    Queue -. "旁白執行緒" .-> Gate
    Gate -- "是：等（progress 超過 NARRATE_TTL_S 丟掉）" --> Queue
    Gate -- "否" --> Direct
    Direct -- "是" --> Send
    Direct -- "否" --> Chat
    Chat -- "有文字、沒有完成宣稱、承諾有兌現" --> Send
    Chat -- "失敗或不採用（終態）" --> Fixed
    Fixed --> Send
```

1. Hook 依優先序：safety（0，否決權）、front（1，否決權）、board（10）、promises（20）、memory（30）、narrate（90）。一個 Hook 拋例外只記 log，其他照跑、任務不中斷。
2. board：`origin="chat"` 的任務排出步驟（或停在 `awaiting`）前不送 UI（還不知道要不要做事）；送出的 `task` 事件帶 `task_id`、原句、狀態、`step`（`tasks.shown_step`：進行中是正在做第幾步，終態是最後做的那一步；共幾步）、經過秒數、事實句（`awaiting` 時是計畫，`agent.plan_fact`）。桌面狀態列對 `awaiting` 顯示「等你點頭：計畫」，不顯示步數。
3. promises：`origin="agent"` 從建立、`origin="chat"` 從排出步驟、提議從核准起算，過了 `AGENT_SLOW_S`（4 秒）還沒結束發一次 slow；`awaiting` 期間不計時。
4. memory：終態（succeeded／failed／cancelled；EMPTY 寫成 `status="empty"`，Chat 看到「小幫手看過，沒找到能動手的地方」）寫進工具歷程軌道（`origin="task"`），Agent 與 Chat 下一次都看得到；一直看不到的任務（`origin="chat"` 沒排出步驟就結束：EMPTY、靜默取消）不寫，但 Chat 提議過的 EMPTY 要寫；作廢的提議（declined）不寫；旁白不寫進任何記憶軌道。
5. narrate：門檻（progress 的 salience ≥ 0.5；每個任務 progress／slow／終態各一則）、節流 `NARRATE_TASK_GAP_S`（8 秒，含前景開場；終態不等）、同一個任務一輪最多一則進度類、不同任務 `NARRATE_MERGE_S`（1.5 秒）內的合成一則 merged。
6. 講之前看 `narrator.TalkerGate`：前景正在講就等；progress 等超過 `NARRATE_TTL_S`（3 秒）丟掉，slow、終態不過期；`origin="chat"` 的 EMPTY、`awaiting`、declined 不講（Chat 已經回過話）。
7. `read_screen`／`web_answer` 是任務最後一步時，結果本身就是回覆，直接送；後面還做了別的動作就走 Chat。「找不到」（`local_miss`）直接送。
8. 其餘呼叫 `slow_path.narration_text`（場景句＋看板＋事實）；Chat 失敗、`length`、有完成宣稱（失敗類場景）或承諾的動作不在任務的 calls 裡 → 終態送固定文字（`origin="agent"` 的 empty 也送 `FIXED_EMPTY`：使用者只聽過開場，不能之後沉默），進度類不送。
