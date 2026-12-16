# 計畫：Agent 感知觸發、Chat 提議要等點頭、本機模型只做初級工具（盤點、收斂、搶工作／衝突／沒狀態的檢測）

- 日期：2026-12-15；第 2 版 2026-12-15（使用者決定 Q1、Q4、Q5、Q6、Q7：Chat 不帶工具，改成由 Agent 感知要不要動手；Chat 自己起意的事改成提議，等使用者說「可以啊」才執行，類似 Claude Code 的 manual mode；`reference` 與看畫面都走複雜路線；多任務取消先不做；R0 用混合測試）；第 3 版 2026-12-16（使用者決定 Q2、Q3、Q8～Q10：本機維持專案初衷只做簡單明確的指令；任務加生命週期，沒動的事可以追問「為什麼沒動」並重試一次；純聊天句也跑 Agent 第一關）；第 4 版 2026-12-16（Q3 改成沿用既有機制：Chat 看得到 Agent 的狀態，自己回答「為什麼沒動」；沒有任務在跑時才重啟。刪掉 retry、gave_up 兩個新場景）；第 5 版 2026-12-16（不設固定追問詞，避免過擬合範例：要不要重啟由 Chat＋Agent 依狀態判斷；D1、D3～D5 照建議）；第 6 版 2026-12-16（使用者同意 E1、E2，決定點全部定案）
- 狀態：**已確認（2026-12-16），可以從 P0 開始實作**
- 參考（只讀）：[前景 Chat＋背景 Agent 設計稿](../completed/2026-12-10-humanlike-chat.md)、[v1.0 定案](../completed/v1_0_chat_agent.md)、[v1.0 實測修正](../completed/2026-12-11-v1-live-fixes.md)
- 會修改的決策：[0039](../../decisions/0039-chat-agent-dual-track.md) 第 1 條（分線改成不看本機輸出）、第 6 條（Chat 的台詞可以進「提議規劃」那一次 Agent 呼叫，其他 Agent 呼叫仍看不到）；[0037](../../decisions/0037-three-tier-routing.md) 第 2、3 條（`needs_cloud` 以 `chat_reply` 為升級訊號）；[0038](../../decisions/0038-negation-scope.md) 的 `reference` 直通 Agent 改併入複雜路線；AGENTS 紅線 9 的措辭。結案時新增 ADR 0042，同一個 commit 更新索引、coding-style、AGENTS（0031）
- 不動：0039 第 3 條（**Chat 不帶工具**，使用者 Q4）；紅線 2（`SYSTEM_PROMPT`／`TOOLS_SCHEMA` 逐字不變，本機的收斂只在執行端過濾）、紅線 1、3、4、5、6、8、10；沒有雲端時的行為逐字相同（北極星）

---

## 0. 目標（使用者 2026-12-15 的需求，整理成可驗收的句子）

| # | 需求原話 | 收斂後的目標 |
|---|---|---|
| G1 | 跟本機模型解耦，本機模型只增強 Fast Path、只負責初級工具 | 有雲端時，本機 LLM 的輸出**不再決定分線**；它只能執行「初級工具」白名單裡、對象明確的單步動作，其他選擇一律丟掉、走複雜路線 |
| G2 | Chat 能按照說出的話啟動 Agent，並告知狀態；Chat 不帶工具，加強 Agent 感知觸發 | Chat 只說話。**Agent 負責感知**：先讀使用者原句決定要不要動手（第一關）；Chat 的台詞裡有提議時，Agent 再讀台詞，把提議排成計畫（第二關，§3.3）。任務的進度一律由看板與旁白告知 |
| G3 | Chat 能獨立聊天不動作，可容許誤差（實際沒動可以，沒指令就不執行） | 寧可沒動，不可亂動：純聊天不執行任何工具；漏做算可接受的誤差；**使用者沒要求的事，沒有使用者點頭就不執行** |
| G4 | 例：虛擬人說「我想打開你備忘錄偷看」會規劃一串行動；先不做，等有回應，得到「可以啊」再執行（像 manual mode） | Chat 自己起意的事變成**待確認的提議**：Agent 排好計畫（例如打開 Notes → 看畫面），任務停在 `awaiting`、不執行；使用者下一句說「可以啊」才照計畫執行，說別的就作廢 |
| G6 | 應該要有生命週期；沿用既有的 Chat 看得到 Agent 狀態，去回答使用者的問題；如果沒有任務在跑，可以重啟 | 使用者問「為什麼沒動」時，Chat 照**既有的**看板與工具歷程回答（補上「沒動」的紀錄讓它看得到）；當下沒有任務在跑、最近那件事沒動或失敗時，由 Agent 感知這句是不是要重做，不設固定追問詞（§3.6） |
| G5 | 對應測試：搶工作、衝突執行、沒有狀態；混合測試 | 新增全域不變式（§6.1），先用 `xfail(strict=True)` 重現現有缺口，再修到通過；R0 改成多輪混合語料（§8.2） |

---

## 1. 現況盤點

### 1.1 一句話進來之後，誰在做決定（現行 v1.0＋實測修正）

```mermaid
flowchart TD
    U["使用者這句"] --> TC{"有看得到的任務<br/>且整句是好了沒／算了？"}
    TC -- 是 --> CTRL["任務控制：status／cancel → Chat"]
    TC -- 否 --> FP{"Fast Path 命中？"}
    FP -- 是 --> FAST["執行，不開口"]
    FP -- 否 --> G{"intent_guard"}
    G -- "no_action（G1）" --> C0["Chat reply（G1_NOTE），不執行"]
    G -- "reference" --> OPEN0["launch_agent(opening)"]
    G -- "其他" --> LOCAL["本機 LLM 規劃＋先執行"]
    LOCAL --> NC{"needs_cloud<br/>（沒選／被拒／選了 chat_reply／LLMError）"}
    NC -- 否 --> DONE["本機結果"]
    NC -- 是 --> L{"cloud_lanes<br/>（看本機選了什麼＋動作詞＋看畫面＋會變的事實）"}
    L -- answer --> WA["web_answer"]
    L -- chat --> C1["Chat reply"]
    L -- "reply_check" --> RC["Agent(origin=chat)＋Chat reply_check"]
    L -- "chat_agent" --> CA["Agent(origin=chat)＋Chat reply"]
    L -- opening --> OP["Agent(origin=agent)＋Chat opening"]
```

**決定權分散在 5 個地方**：`intent_guard`（規則）、本機 LLM（選了什麼工具）、`needs_cloud`（本機有沒有選 `chat_reply`）、`cloud_lanes`（本機輸出＋詞表）、`promised_tools`（事後用正則讀 Chat 的話）。Chat 本身對「要不要做」沒有發言權，只能被事後檢查。

### 1.2 本機 LLM 目前影響的地方（G1 要拆的耦合）

| 位置 | 現在 | 問題 |
|---|---|---|
| [slow_path.py `execute_slow_path_llm`](../../../mac_ai/router/slow_path.py#L602) | 本機選的工具**在呼叫雲端之前就執行** | 本機選錯（實測修正 #1：聊天句選 `read_screen`、模糊句只開 Notes）就先動電腦，而且不升級，雲端無法更正（0037 後果第 2 點） |
| [slow_path.py `needs_cloud`](../../../mac_ai/router/slow_path.py#L149) | `chat_reply` 是升級訊號 | 2B 模型選不選 `chat_reply` 很不穩，聊天與指令的分界交給最弱的模型 |
| [slow_path.py `cloud_lanes`](../../../mac_ai/router/slow_path.py#L359) | 依本機輸出分 5 線 | 同一句話因本機回應不同走不同線，測試要 5×N 組合 |
| [pipeline.py `_escalate_to_llm`](../../../mac_ai/router/pipeline.py#L80) | 本機 0 筆轉交、`web_answer` 沒雲端時交給本機 | 沒雲端的路徑，不在本次範圍（北極星） |
| [pipeline.py `_recover_slow_segment`](../../../mac_ai/router/pipeline.py#L61) | LLM 不可用時用 Fast 候選補救 | 不變 |


### 1.3 Chat 與 Agent 的接點

| 接點 | 現在 | 與目標的差距 |
|---|---|---|
| 誰啟動 Agent | router 依 `cloud_lanes` 決定，五線之中三線會啟動 | G1：分線還在看本機選了什麼，要改成確定性規則（§3.2） |
| Chat 的請求 | 不帶工具（0039 第 3 條） | 不變（使用者 Q4） |
| Agent 的輸入 | 使用者原句＋工具歷程＋最近 2 句原句；**完全看不到 Chat 的台詞**（0039 第 6 條） | G2／G4：Chat 提議了什麼，Agent 看不到，所以「我想打開你備忘錄偷看」永遠不會變成計畫 |
| 說做一致 | `promised_tools` 正則讀 Chat 的話：沒有任務時承諾了 → 換成 `NO_ACTION_REPLY`；有任務時 → `attach_promise`，EMPTY 就送 unmet 更正 | 提議改由 Agent 感知（§3.3），正則只當便宜的前置篩選 |
| 場景 | reply、reply_check、opening、（chat_agent 借用 reply） | reply_check 只在「本機做了、又要 Chat」時用到；本機只做初級工具之後這種情況消失，可以刪 |
| origin | `agent`（看得到）、`chat`（排出步驟前看不到） | origin 要改由確定性規則決定，不看本機輸出（§3.2） |
| 確認機制 | 只有 `sources.STORE`（「要打開來源嗎？」，下一句肯定才開，其他作廢） | G4 要的「等點頭」可以照這個模式做（§3.4） |


### 1.4 搶工作、衝突執行、沒有狀態：程式碼裡已確認的缺口

逐條讀過 [task_runner.py](../../../mac_ai/router/task_runner.py)、[tasks.py](../../../mac_ai/router/background/tasks.py)、[agent.py](../../../mac_ai/router/background/agent.py)、[narrator.py](../../../mac_ai/router/background/narrator.py)、[pipeline.py](../../../mac_ai/router/pipeline.py)。

**搶工作（同一件事被做兩次、或兩邊搶著接）**

| # | 缺口 | 依據 | 後果 |
|---|---|---|---|
| W-1 | 跨句沒有去重：任務 A「打開備忘錄」還在規劃，使用者又說一次（或改口「快點打開」），會再建一個任務 | `TaskRunner.launch` 不看現有任務；`blocked` 只封鎖**同一句** fastpath 用過的工具 | 兩個任務各開一次、兩則結果旁白 |
| W-2 | 背景任務與前景搶同一個動作：任務排了 `control_mac_app(Notes)`，使用者同時用 Fast Path 開了 Notes | 前景不拿資源鎖（設計如此），Agent 執行前不看前景剛做過什麼 | 重複執行（開 App 無害；`front_action` 的換頁、播放／暫停會被做兩次而互相抵消） |
| W-3 | origin=chat 任務規劃中說「好了沒」→ 不算任務控制，走一般路由，可能**再啟動一個任務** | `Task.visible`＝`origin=="agent" or planned`；`pipeline` 只在 `runner.tm.active()` 有東西時才走任務控制；既有測試 S31 鎖住這個行為 | 搶工作＋沒狀態 |

**衝突執行（兩個動作互相打架）**

| # | 缺口 | 依據 | 後果 |
|---|---|---|---|
| X-1 | 相反動作沒有偵測：任務 A 打開 X、前景或任務 B 關掉 X；靜音／解除靜音；深色／淺色 | 資源鎖只讓步驟**排隊**，不判斷語意；只有 `front_action` 有視窗漂移否決 | 後執行的覆蓋先執行的，使用者剛下的指令被舊任務推翻 |
| X-2 | 「算了」只取消**最新**的任務 | `_task_control`：`runner.tm.active()[-1]` | 兩個任務時舊的繼續跑，Chat 卻說「停下來了」 |
| X-3 | 取消時正在執行的那一步不會中斷，做完才停；這件事沒有測試鎖住旁白與事實 | `ThinAgentFSM.tick` 只在 tick 開頭看 `cancel_requested` | 已有 S20 測第 2 步不執行，但沒測「取消落在步驟執行中」 |

**沒有狀態（使用者等不到任何回音）**

| # | 缺口 | 依據 | 後果 |
|---|---|---|---|
| S-1 | 同 W-3：Chat 說「我去看看」後，規劃中的任務問不到進度 | 同上 | 沒狀態 |
| S-2 | origin=agent 的 EMPTY，旁白 Chat 失敗 → 什麼都不送 | `Narrator._fixed` 只處理 result、failure、unmet | 使用者只聽到開場「丟給小幫手」，之後沉默 |
| S-3 | 關閉中（或關閉後）啟動的任務只會停在 `queued`，前景照樣說已經接下 | `launch` 在 `_stopping` 時只排隊；`test_launch_after_shutdown_only_queues` 鎖住 | 承諾了但永遠沒結果 |
| S-4 | 沒有任務層級的期限：規劃最多 2 次×60 秒保險逾時＋每步工具逾時，期間只有一次 `slow` | `Promises` 每任務最多 1 次 `slow`；沒有 deadline | 最差 2 分鐘以上只聽到一句「還在弄」 |
| S-5 | 沒有全域不變式檢查：「看得到的任務一定到終態」「做過步驟的任務一定恰好一則終態旁白」目前只散在個別情境測試 | `tests/flow/agent/*` 各測各的 | 新分線上線後漏一條路就沒人發現 |

---

## 2. 收斂後的流程

```mermaid
flowchart TD
    U["使用者這句"] --> PR{"有待確認的提議？<br/>（只看緊接著的這一句）"}
    PR -- "整句肯定（可以啊、好）" --> APP["核准：照提議的計畫執行<br/>Chat opening 應一聲"]
    PR -- "其他" --> DROP["提議作廢（不出聲）"] --> TC
    PR -- "沒有提議" --> TC{"有進行中的任務<br/>且整句是好了沒／算了？"}
    TC -- 是 --> CTRL["任務控制（不變）"]
    TC -- 否 --> FP{"Fast Path 命中？"}
    FP -- 是 --> FAST["執行，不開口（不變）"]
    FP -- 否 --> G{"intent_guard"}
    G -- "no_action（G1）" --> RW{"有可重啟的紀錄？（§3.6）"}
    RW -- 否 --> C0["Chat reply（不變）：不啟動 Agent、不會有提議"]
    RW -- 是 --> RS["Chat reply＋重啟判斷（Agent 看「上次沒做成」＋這句）<br/>排出步驟 → awaiting 等點頭，這句不執行"]
    G -- "其他（含 reference）" --> HAS{"有雲端？"}
    HAS -- 否 --> OLD["本機 LLM（現行路徑，逐字不變）"]
    HAS -- 是 --> LOCAL["本機 LLM 規劃<br/>只放行初級工具（§3.1）"]
    LOCAL -- "全部是初級工具且通過驗證" --> DONE["執行，不升級"]
    LOCAL -- "其他：本機的選擇一律不執行" --> DET{"會變的事實（U12）？"}
    DET -- 是 --> WA["web_answer（不變）"]
    DET -- 否 --> CX["複雜路線（§3.2）<br/>launch Agent＋Chat 回話（不帶工具）"]
    CX --> P1["第一關：Agent 讀使用者原句<br/>（有可重啟的紀錄時附「上次沒做成」）"]
    P1 -- "有步驟" --> EX["照常執行 → Hook → 旁白"]
    P1 -- "EMPTY" --> CUE{"Chat 的台詞有提議？<br/>（proposal_cue 篩選）"}
    CUE -- 否 --> QUIET["安靜結束；有提議的寫進工具歷程，Chat 之後看得到（§3.6）"]
    CUE -- 是 --> P2["第二關：Agent 讀台詞，排提議計畫<br/>preflight 照常，不執行"]
    P2 -- "有步驟" --> AW["任務停在 awaiting<br/>看板／UI 顯示「等你點頭」"]
    P2 -- "EMPTY" --> QUIET
    AW -. "下一句" .-> PR
    QUIET -. "下一句（窗內）" .-> FP
    RS -. "下一句" .-> PR
```

收斂結果：

| 項目 | 現在 | 之後 |
|---|---|---|
| 有雲端時的分線 | `needs_cloud`＋`cloud_lanes` 五線，看本機選了什麼；`reference` 另外直通 | 三種：本機初級工具做完／`web_answer`／複雜路線。`reference`、看畫面、本機 0 筆轉交、`LLMError` 都併進複雜路線（使用者 Q5） |
| 誰決定要不要動手 | router 投機啟動，Agent 依原句靜默判斷 | 同樣由 Agent 判斷（第一關），**加上**第二關感知 Chat 的提議 |
| Chat 自己起意 | Agent 看不到，永遠不做；但 Chat 的台詞會被 `promised_tools` 換成固定句或 unmet 更正 | 變成提議，等使用者點頭（manual mode） |
| 前景場景 | reply、reply_check、opening、（chat_agent 借用 reply） | reply、opening（`reply_check` 刪除） |
| Chat 請求 | 不帶工具 | 不變 |
| 沒動之後 | Chat 看得到看板與工具歷程，但 origin=chat 的 EMPTY 不寫紀錄，Chat 不知道「說了要做卻沒動」 | 補上紀錄，Chat 照實回答；沒有任務在跑時可以重啟一次（§3.6） |

---

## 3. 設計

### 3.1 本機只做初級工具（G1）

- **維持專案初衷**（使用者 Q2）：本機只做簡單明確的指令，也就是對象明說、一兩個動作（同[實測修正](../completed/2026-12-11-v1-live-fixes.md) §2.1 的分界）。換成程式條件：本機這次最多 2 個呼叫、**全部**在白名單（`control_mac_app`、`set_system_volume`、`adjust_screen_brightness`、`open_project`）、全部通過 `validate_calls`、沒有 `chat_reply`。
- 不在白名單（`read_screen`、`web_search_or_open_url`、`system_power_action`、`find_*`、`chat_reply`…）或任何一個被拒 → **整份不執行**，走複雜路線。
- `TOOLS_SCHEMA`、`SYSTEM_PROMPT` 不動（紅線 2），過濾只在 `execute_slow_path_llm` 執行前做。
- **沒有雲端時完全照舊**（本機選什麼就執行什麼、`chat_reply` 回 `NO_CLOUD_REPLY`、看畫面補救照舊），保證北極星。

### 3.2 複雜路線：不看本機輸出的確定性分流

本機沒做完的句子（不是 U12）一律：先 `launch` Agent，再呼叫一次 Chat（不帶工具）。任務的 origin 與 Chat 的場景只看原句，不看本機選了什麼：

| 原句條件（純函式） | origin | Chat 場景 | 意思 |
|---|---|---|---|
| 有動作詞（`has_action_cue`）、要看畫面（`_is_look_at_screen`）、`reference`、本機 0 筆轉交（`local_miss`） | `agent`：建立即可見 | opening（「丟給小幫手了」） | 明顯是要做事 |
| 其他 | `chat`：排出步驟前看不到 | reply（一般聊天，不提小幫手） | 可能只是聊天，也可能是複雜、難理解的請求（「幫我弄一個讀書環境」）；一律由 Agent 第一關判斷，排出步驟才出現在看板與旁白（使用者 Q8 同意：純聊天句也跑這一次） |

- `LLMError`（本機不可用）不再影響分流：本機的輸出本來就不用了。
- EMPTY 的處理沿用現狀：`origin="agent"` → empty 場景（`local_miss` 送「找不到」、U12 補 `web_answer`、要看畫面補 `read_screen`）；`origin="chat"` → 進第二關判斷（§3.3），沒有提議就安靜結束。
- `promised_tools` 不再把 Chat 的台詞換成 `NO_ACTION_REPLY`（承諾的事改由第二關變成提議，或由 G3 容許的誤差吸收）；`claims_done` 照擋完成宣稱（紅線 9 不變）。第二關也 EMPTY 時不主動更正（不送 unmet），有提議的 EMPTY 寫進工具歷程，使用者問起時 Chat 照實回答，沒有任務在跑時可以重啟（使用者 Q3，§3.6）。

### 3.3 Agent 感知觸發（G2）：兩關

**第一關（使用者原句）**：與現在的 Agent 規劃逐字相同的 user 訊息（看不到 Chat 的台詞，0039 第 6 條在這一關不變）。有步驟就照常執行，Chat 的台詞不影響計畫。

**第二關（Chat 的提議）**：只在下面全部成立時才多一次 Agent 呼叫：

1. 第一關 EMPTY，而且任務是 `origin="chat"`（`origin="agent"` 已經是明顯的請求，照 empty 場景處理）。
2. 這一句不是 G1（G1 不啟動 Agent，自然沒有第二關）。
3. Chat 的台詞通過 `query_intent.proposal_cue(text)`：純函式，詞庫 `query_cues.proposal_cue`，認「我想／我來／讓我／要不要我／我幫你／我去＋動作詞」（例：「我想打開你備忘錄偷看」「要不要我幫你放首歌」）。這只是省錢的前置篩選，真正判斷由 Agent 做。

第二關的 user 訊息：第一關的內容＋`## 它剛提議`（Chat 的台詞原文，跳脫）。`AGENT_SYSTEM_PROMPT` 加一段固定文字（[prompt-spec.md §6.1](../../guides/prompt-spec.md#61-system-提示詞整段逐字使用) 同步）：「有『它剛提議』段時，只把提議裡具體要做的事排成步驟，這些步驟要等使用者同意才會執行；提議沒有具體的電腦操作就不要呼叫工具」。

第二關的 PREFLIGHT 照常（`validate_calls`、對象守門、查與開），`explicit_open` 等原句檢查改看**提議的台詞**（打開什麼是台詞說的）；`origin="chat"` 的工具遮罩照舊（看不到電源工具）。通過後**不執行**，進 `awaiting`（§3.4）。

**時序**：Agent 在背景、Chat 在前景同時跑，台詞可能比第一關的結果早或晚到。`TaskManager.attach_chat_line(task_id, text)`（取代 `attach_promise`，同樣在鎖內）：

- 第一關還在跑 → 記下台詞，第一關 EMPTY 時直接進第二關。
- 第一關已經 EMPTY 結束 → 另建一個提議任務（`origin="chat"`、`kind="proposal"`）跑第二關。
- 第一關已經排出步驟 → 忽略台詞。

### 3.4 提議要等點頭（G4，manual mode）

- **新狀態 `awaiting`**：`running → awaiting`（提議計畫通過 PREFLIGHT）、`awaiting → running`（核准）、`awaiting → cancelled`（作廢、逾時、關閉）。看板顯示、UI 的 `task` 事件帶 `state="awaiting"` 與計畫的事實句（例：「打開 Notes、看畫面」）；桌面狀態列顯示「等你點頭：…」。`desktop/shared/contract.js` 的 `TASK_STATES` 加 `awaiting`（`tests/unit/repo/test_ui_contract.py` 鎖兩邊一致）。
- **只看緊接著的下一句**（同 `sources.STORE` 的模式）：`pipeline` 每句開頭取出待確認的提議；同時最多一個，新提議取代舊的（舊的作廢）。逾時 `PROPOSAL_TTL_S`（建議 60 秒，同 `SOURCE_FOLLOWUP_TTL_S`）。
- **核准**：整句、只有一個子句、`sources.is_yes`（好、好啊、可以、可以啊、要、打開…；使用者 Q10 沿用）→ 任務回到 `running`，照**已經驗過的計畫**逐步執行（不重新規劃；每步的 safety 否決、資源鎖、視窗漂移照舊）；前景 Chat opening 場景應一聲；之後照常旁白。
- **作廢**：下一句不是肯定（含「不要」「先不用」、別的指令、聊天）→ 任務 `cancelled`（`kind="declined"`），不出聲，這一句照原本的路走。逾時、關閉同樣作廢不出聲。
- 提議作廢或核准都不寫 Chat 對話軌；核准後的終態照常寫工具歷程軌。
- `promises` Hook：`awaiting` 期間不計時、不發 `slow`；核准後從核准時間起算。

### 3.5 搶工作、衝突、沒狀態的修正

| 修正 | 做法 | 對應缺口 |
|---|---|---|
| 去重 | `launch` 時有進行中的任務、原句正規化後相同 → 不建新任務，前景改走 status 場景 | W-1 |
| 前景已做過 | Agent 每步執行前看工具歷程軌：任務建立（或核准）後前景成功做過同一組 `(工具, 主要參數)` → 這一步記 ⏭️「已經做過」不執行，不算失敗 | W-2 |
| 規劃中的靜默任務被催 | 有 `origin="chat"` 且還沒排出步驟的任務時，「好了沒」走 status 場景（看板句：「還在看要不要動手」），不再啟動新任務；「算了」把它靜默取消，這一句照原路聊天 | W-3、S-1 |
| 相反動作 | 每步執行前看工具歷程軌：任務建立後前景或其他任務對同一對象做了相反動作（開／關 App、靜音／解除、深／淺色、亮度上／下）→ safety 否決這一步，事實句「使用者後來改了主意」，以**後下的指令為準** | X-1 |
| 多任務的「算了」 | **不做**（使用者 Q6，維持只取消最新的） | X-2 |
| EMPTY 保底 | origin=agent 的 EMPTY 旁白 Chat 失敗 → 固定句「小幫手看完，這件事用不著動電腦。」 | S-2 |
| 關閉中啟動 | `launch` 在關閉中回 `None`，前景回固定句「現在收不了新工作」，不說已接下 | S-3 |
| 期限 | `AGENT_TASK_DEADLINE_S`（建議 90 秒，`awaiting` 期間不算）：旁白執行緒 poll 到逾時 → `cancel`＋強制 FAILED（`fail_reason="deadline"`），終態旁白照常 | S-4 |

### 3.6 生命週期：Chat 看狀態回答，沒有任務在跑時由 Agent 感知要不要重啟（G6，使用者 Q3）

**沿用既有**：Chat 的 user 訊息本來就有即時看板（`companion.board_lines`）與工具歷程軌的最新 5 筆（`companion.fact_lines`），「好了沒」「為什麼沒動」這類問題由 Chat 照這些狀態回答，**不新增場景、不新增回答路徑**。

**不設固定追問詞**（使用者 2026-12-16：詞表會過擬合範例）：要不要重做由 Agent 讀「上次沒做成的事」＋使用者這句判斷，Chat 照看板回話。程式只決定「這時候值不值得讓 Agent 看一眼」，不判斷這句是不是追問。

**補兩個缺口**：

1. **讓 Chat 看得到「沒動」**：現在 `memory_hook` 不寫 `origin="chat"` 的 EMPTY，Chat 不知道自己說過要做的事最後沒動。改成：任務有 Chat 的提議或承諾（`attach_chat_line` 的台詞通過 `proposal_cue`）時，EMPTY 也寫進工具歷程軌（`status="empty"`），`fact_lines` 多一種句子：「剛剛「…」那件事，小幫手看過，沒找到能動手的地方。」沒有提議的純聊天 EMPTY 照舊不寫（不然每句聊天都會多一筆）。看板（`board_lines`）加 `awaiting`：「「…」那件事排好了，等使用者點頭。」
2. **可重啟的紀錄**：下面全部成立時，`TaskManager.restartable()`（鎖內）回傳那件事，否則回 `None`：

| # | 條件 |
|---|---|
| 1 | 沒有進行中的任務（`active()` 是空的，含 `awaiting` 與規劃中的靜默任務） |
| 2 | 最近結束的那件事在 `RETRY_WINDOW_S`（120 秒）內 |
| 3 | 它是 `empty`（有提議或承諾的）或 `failed`（含 `deadline`） |
| 4 | 這條鏈還沒重啟過（`retry_of` 串起來最多 1 次） |

**有可重啟的紀錄時，下一句怎麼走**（不看詞表，看 `intent_guard` 已有的結果）：

| 這一句 | 怎麼走 | 會不會在這一句執行 |
|---|---|---|
| Fast Path 命中 | 照常（不變） | 照常 |
| 走到複雜路線（`intent_guard` 是 `None`、`info_question` 以外的請求、`reference`） | 第一關 Agent 的 user 訊息多一段 `## 上次沒做成`（上次的原句、上次原本的計畫 `last_plan`（有排出步驟才有）、事實句「上次沒有排出步驟」「第 2 步沒能打開 Notes」、有提議時附提議台詞；R0 後 2026-12-16 加 `last_plan`：只給事實句時模型只重做失敗的那一步）；Agent 自己判斷這句是要重做（「再試一次」「快點啦」「欸備忘錄呢」）、做新的事、還是什麼都不用做 | 會，照第一關的計畫直接執行（這句本來就是請求；D3） |
| `info_question`（「為什麼沒動」「啊怎麼沒反應」）或 `no_action`（「你沒開啊」「怎麼還沒開」「不要開了」） | 照舊由 Chat 回話（看得到看板與工具歷程）；**另外**啟動一次重啟判斷：Agent 看 `## 上次沒做成`＋這句，要重做就排出計畫，進 `awaiting`；不用重做就 EMPTY | **不會**：排出的計畫停在 `awaiting`，下一句明確說「可以」才執行（manual mode）。否定、敘述、提問句不執行任何工具的守門不變 |
| 沒有雲端 | 照舊（北極星） | 照舊 |

- 重啟判斷的 PREFLIGHT 以**上次的原句與提議台詞**做所有原句檢查（`explicit_open`、網址、對象守門），外加：`control_mac_app`、`open_project` 的對象必須出現在上次的原句或提議台詞裡（`slow_path.named_in`：詞庫名稱與別名，App 再加上已安裝 App 的顯示名稱；R0 發現「行事曆」只在系統顯示名稱裡，只看詞庫會擋掉正確的重做）。重啟只能做「上次那件事」，不能藉追問做別的事。
- Chat 看看板：重啟判斷排出計畫時看板會出現「排好了，等使用者點頭」，Chat 自然會問「要再試一次嗎」；Chat 回話時計畫還沒出來也沒關係，`awaiting` 會顯示在桌面狀態列。
- 等點頭時說「怎麼沒動」不算核准（D5）；照 §3.4，這一句不是肯定，提議作廢；若條件仍成立，這一句會再觸發一次重啟判斷（同一條鏈仍算 1 次）。
- `AGENT_SYSTEM_PROMPT` 加一段固定文字（prompt-spec.md 同步）：「有『上次沒做成』段時，使用者這句在要那件事，或在追問、催促、抱怨那件事沒有結果時，照 last_plan 重排所有還沒做成的步驟（沒有就照提議）；這句講的是別的事就照這句規劃；只是聊天就不要呼叫工具」（第 2 版，原文見 `bench/agent_perception_probe.py` 的 `DRAFT_RETRY`）。
- 重啟的任務 `retry_of`＝舊任務、建立即可見；`blocked` 是這一句 fastpath 用過的工具；safety 否決、資源鎖、視窗漂移照舊。Agent 輸入只有使用者原句（上次的與這一句）、上次的事實句與提議台詞；Chat 的其他台詞與旁白照舊看不到。
- `TaskManager.forget_done` 保留窗內最近結束的那一件（只看最新一件）。

```mermaid
stateDiagram-v2
    [*] --> 進行中: launch（created／queued／running）
    進行中 --> 等點頭: 提議計畫或重啟判斷通過 PREFLIGHT（awaiting）
    等點頭 --> 進行中: 下一句明確肯定
    等點頭 --> 結束: 作廢、逾時、關閉程式（declined）
    進行中 --> 結束: 終態（succeeded／empty／failed／cancelled）
    結束 --> 進行中: 窗內的請求句，Agent 判斷要重做（retry_of）
    結束 --> 等點頭: 窗內的提問／否定句，Agent 判斷要重做（retry_of）
    結束 --> [*]: 超過 RETRY_WINDOW_S、已重啟過、或有新任務
```

---

## 4. 檔案與分層

| 檔案 | 改什麼 | 預估行數變化 |
|---|---|---|
| `mac_ai/router/slow_path.py`（685 行） | `cloud_lanes` 改成只看原句（§3.2）；刪 `reply_check`、`chat_agent` 分支與 `reference` 直通；初級工具過濾；`agent_user_message` 加提議段與上次沒做成段；G1／提問句在有可重啟紀錄時啟動重啟判斷；`chat_lane` 回傳台詞給 `attach_chat_line` | 約 −70／+50，維持 < 800 |
| `mac_ai/router/pipeline.py`（259 行） | 句首取待確認提議（核准／作廢）；規劃中靜默任務的 status | +30 |
| `mac_ai/router/background/tasks.py` | `awaiting` 狀態與轉換；`attach_chat_line`（取代 `attach_promise`）；`find_same`；`forget_done` 保留窗內最近結束的一件、`restartable()`、`retry_of`；`memory_hook` 寫有提議的 origin=chat EMPTY | +55 |
| `mac_ai/router/background/agent.py` | FSM 的提議模式（PREFLIGHT 後停在 `awaiting`，`approve()` 接著執行）；`conflict_veto`、`already_done` | +60 |
| `mac_ai/router/background/narrator.py` | EMPTY 保底；`awaiting`、`declined` 不講 | +10 |
| `mac_ai/router/task_runner.py` | 提議任務、核准／作廢、TTL 與期限 poll、去重、關閉中回 None、登記 conflict veto、重啟判斷任務（`retry_of`） | +75 |
| `mac_ai/router/intent/query_intent.py`、`vocab/lexicon.json` | `proposal_cue`＋詞表（不新增追問詞表） | +10 |
| `mac_ai/router/llm/cloud_client.py` | `AGENT_SYSTEM_PROMPT` 加提議段 | +3 |
| `mac_ai/router/chat/companion.py` | 刪 `reply_check` 場景；`fact_lines` 加「小幫手看過，沒找到能動手的地方」；看板句加「等你點頭」與「還在看要不要動手」（不新增場景） | ±10 |
| `mac_ai/config.py` | `LOCAL_PRIMARY_TOOLS`、`LOCAL_MAX_CALLS`、`PROPOSAL_TTL_S`、`AGENT_TASK_DEADLINE_S`、`RETRY_WINDOW_S` | +5 |
| `desktop/shared/contract.js`、`desktop/domain/chat-log.js`、狀態列 | `awaiting` 狀態與顯示 | +15 |
| `docs/guides/prompt-spec.md` | Agent 提示詞原文同步 | — |

不新增模組、不動 `.importlinter`。若 `slow_path.py` 或 `task_runner.py` 實作後超過 800 行，停下來提拆分計畫（紅線 17）。

---

## 5. 影響範圍

| 面向 | 變化 |
|---|---|
| 前景延遲 | 本機選了非初級工具的句子：原本「本機執行＋Chat」→「Chat」；Chat 請求不變 |
| 背景延遲／費用 | 複雜路線每句一次 Agent 呼叫（現在 chat_agent／reply_check／opening 也是）；本機選了 `chat_reply`、沒有動作詞的純聊天句（現在的 chat 線）**多一次** Agent 呼叫（使用者 Q8 同意）；第二關只在第一關 EMPTY＋台詞有提議詞時多一次；追問重啟每條鏈最多多一個任務 |
| 行為（有雲端） | 本機選的 `read_screen`、網頁搜尋、電源、找檔案**不再直接執行**，改走複雜路線；Chat 自己起意的事變成等點頭的提議；Chat 的承諾不再被換成 `NO_ACTION_REPLY`；靜默任務規劃中問「好了沒」問得到；相反動作以後下的為準；沒有任務在跑、上次沒做成時，Agent 會看下一句要不要重做（請求句直接做，提問或否定句要點頭）；其他情況由 Chat 照看板與工具歷程回答 |
| 不變 | Fast Path、`match()`、`completeness`、端點偵測、`intent_guard`、`validate_tool_call`、`TOOLS_SCHEMA`、`SYSTEM_PROMPT`、Chat 不帶工具、沒有雲端時的全部行為、Agent 三大護欄、旁白導演的門檻與節流、「算了」只取消最新的 |
| 既有測試（改之前逐條列給使用者看，見 P4） | `tests/flow/slow/test_route_lanes.py`（`cloud_lanes` 參數化表整份改寫、`test_unmet_promise_falls_back_to_no_action`）、`test_route_cloud.py`、`test_route_multistep.py`、`tests/flow/agent/test_route_tasks.py`（S2、S25～S27、S31、S33）、`test_route_narration.py`、`test_agent_main.py`＋`tests/support/corpus/agent_main_cases.py`（M2 主測試，改案例要先確認）、`tests/unit/agent/test_tasks.py`（`attach_promise`、轉換表、`test_chat_origin_empty_writes_nothing_but_agent_empty_does`）、`test_companion.py`（場景表）、`tests/runtime/test_task_runner.py`（關閉後啟動）、`tests/unit/repo/test_ui_contract.py` |
| 文件 | `docs/flows/slow-path.md`（重畫）、`main-flow.md`（提議核准路徑）、`agent-tasks.md`（`awaiting`、兩關、生命週期與重啟）、`ARCHITECTURE.md`、`testing.md`、AGENTS 紅線 4（`reference` 的例外改寫；G1 句在有可重啟紀錄時可以多一次只到 `awaiting` 的規劃）、9、ADR 0042＋索引＋coding-style |

---

## 6. 檢測設計：搶工作、衝突執行、沒有狀態

### 6.1 共用工具（新）

- `tests/support/invariants.py`：吃 `ManualRunner.events`＋`Timeline`（雲端請求、`run_tool`、`transition`、`emit` 依序），檢查全域不變式；`tests/flow/agent/*`、`tests/flow/tasks/*` 與 `test_route_lanes.py` 用到 `runner` 的測試由 `tests/flow/conftest.py` 在 teardown 自動呼叫（違反就 fail；標了 xfail 的不自動檢查，由測試自己呼叫）。新測試放 `tests/flow/tasks/`：`tests/flow/agent/` 再加 6 個會超過單一資料夾 9 個程式檔（紅線 19）。

| ID | 不變式 |
|---|---|
| I1 | 每個建立的任務最後都在終態，沒有停在 `created`／`queued`／`running`／`awaiting`（`awaiting` 的由下一句、逾時或關閉收掉） |
| I2 | 每個執行過 ≥ 1 步的任務，恰好一則終態旁白（`result`／`failure`／`merged`，或前景 `cancelled` 場景）；Chat 失敗時是固定句 |
| I3 | `awaiting` 的任務，在使用者肯定之前 `run_tool` 0 次；作廢後永遠 0 次；核准後照計畫最多執行一次 |
| I4 | G1（`no_action`）與提問句：這一句 `run_tool` 0 次；沒有可重啟的紀錄時任務 0 個；有的話最多一個重啟判斷任務，而且只會停在 `awaiting` 或 EMPTY |
| I5 | 同一組 `(工具, 主要參數)` 在同一個任務生命週期內，前景＋背景合計成功執行 ≤ 1 次（W-2） |
| I6 | 相反動作不會在後下的指令之後被舊任務執行（X-1） |
| I7 | 沒有雲端時：雲端請求 0 次、任務 0 個 |
| I8 | 第一關的 Agent user 訊息不含這一句的 Chat 台詞與任何旁白；只有第二關有 `## 它剛提議`；`## 上次沒做成` 只在有可重啟的紀錄時出現，裡面的台詞只限上次的提議（另有上次的原句、原本的計畫與事實句） |
| I9 | 每條鏈（`retry_of` 串起來）最多重啟 1 次；重啟只發生在沒有進行中的任務、最新結束的那件在窗內且是 `empty`／`failed` 時；`succeeded` 的任務不會重做；重啟的計畫只含上次原句或提議台詞裡出現過的對象；提問句不會核准 `awaiting` 的提議 |

### 6.2 新測試（先寫成 `xfail(strict=True, reason="2026-12-15 …")` 重現，修好後拿掉）

**W：搶工作（`tests/flow/tasks/test_route_contention.py`，ManualRunner）**

| # | 情境 | 通過標準 |
|---|---|---|
| W1 | 「打開備忘錄然後整理桌面」（複雜路線）規劃中又說一次 | 任務數 1；第二句走 status 場景；每個工具各執行 1 次 |
| W2 | 任務排了 `control_mac_app(Notes)`，執行前前景 Fast Path 開了 Notes | 任務那步記 ⏭️、不呼叫 `run_tool`；任務 `succeeded`；I5 |
| W3 | `origin="chat"` 任務規劃中說「好了沒」 | status 場景 1 次；不建第二個任務；Agent 規劃次數不增加 |
| W4 | 提議 `awaiting` 時又產生新提議 | 舊的 `cancelled`（declined）、新的 `awaiting`；同時只有一個 |
| W5 | 兩個任務都要 `browser`（真執行緒，`tests/runtime/test_task_runner.py`） | 既有 C3，加 I1、I2 |
| W6 | 核准當下前景剛好在執行工具（真執行緒） | 提議的第一步在前景結束後才執行 |

**X：衝突執行（`tests/flow/tasks/test_route_conflict.py`）**

| # | 情境 | 通過標準 |
|---|---|---|
| X1 | 任務排了「打開 Safari」，執行前前景說「關掉 Safari」 | 任務那步被否決，事實「使用者後來改了主意」；`run_tool` 序列只有 quit |
| X2 | 任務 A 靜音、任務 B 解除靜音，B 後建立，A 的那步晚於 B 才輪到 | A 那步被否決；I6 |
| X3 | 提議「打開 Notes」`awaiting` 時，使用者用 Fast Path「關掉備忘錄」 | 提議作廢（下一句不是肯定）；`control_mac_app(Notes, open)` 0 次 |
| X4 | 取消落在步驟執行中（假工具擋住，取消後放行） | 那一步做完、下一步不執行；cancelled 場景的事實含做完的那步；終態旁白 0 則 |
| X5 | `front_action` 視窗漂移（既有）；提議核准時前景已換 App | 都被否決，加 I2 |

**S：沒有狀態（`tests/flow/tasks/test_route_status.py`、`tests/runtime/test_task_runner.py`）**

| # | 情境 | 通過標準 |
|---|---|---|
| S1 | origin=agent EMPTY＋旁白 Chat 失敗 | 送固定句「小幫手看完，這件事用不著動電腦。」 |
| S2 | 關閉中走到複雜路線 | 前景回「現在收不了新工作」；任務 0 個；不出現開場台詞 |
| S3 | 規劃卡住超過期限（假時鐘） | 任務 `failed`、`fail_reason=="deadline"`；failure 旁白 1 則 |
| S4 | 背景執行緒例外（真執行緒） | 任務 `failed`＋failure 旁白 |
| S5 | 前景連續講話占住 TalkerGate 10 秒後放開 | 終態旁白在放開後第一個 tick 送出 |
| S6 | 提議 `awaiting` 超過 `PROPOSAL_TTL_S` | 任務 `cancelled`（declined）、UI 收到終態 `task` 事件（狀態列移除）、旁白 0 則 |
| S7 | `awaiting` 期間時鐘推過 `AGENT_SLOW_S` 與期限 | 不發 `slow`、不算逾時 |

**C：感知觸發、提議與聊天（`tests/flow/slow/test_route_lanes.py` 改寫＋`tests/flow/tasks/test_route_proposal.py`）**

| # | 情境 | 通過標準 |
|---|---|---|
| C1 | 純聊天，第一關 EMPTY，台詞沒有提議詞 | Agent 呼叫 1；`run_tool` 0；旁白 0；提議 0 |
| C2 | 「幫我看一下備忘錄寫了什麼」 | `origin="agent"`、opening；照第一關的計畫執行（至少 `control_mac_app(Notes)`；Agent 排了 `read_screen` 才看畫面，程式不補步驟，使用者 2026-12-16 決定）；排了 `read_screen` 時終態直接送它的回覆；第二關 0 次 |
| C3 | 「好無聊喔」，Chat「我想打開你備忘錄偷看」，第一關 EMPTY，第二關排出 Notes→`read_screen` | 任務 `awaiting`、`run_tool` 0；UI `task` 事件含「打開 Notes、看畫面」；第二關的 user 訊息含 `## 它剛提議` 與台詞（I8） |
| C4 | C3 之後說「可以啊」 | 照提議的計畫執行（Agent 規劃次數不增加）；Chat opening 1 次；result 旁白 1 則 |
| C5 | C3 之後說「不要」 | 任務 `cancelled`（declined）、`run_tool` 0；這一句走 G1 → Chat reply |
| C6 | C3 之後說「今天天氣如何」 | 提議作廢；這一句照原路（天氣） |
| C7 | C3 的台詞比第一關結果**早**到／**晚**到（兩種時序） | 兩種都只跑一次第二關、結果相同 |
| C8 | 第一關有步驟，台詞也有提議 | 只執行第一關的計畫；第二關 0 次 |
| C9 | 第一關 EMPTY，第二關也 EMPTY | 旁白 0、不送 unmet；工具歷程軌多一筆 `status="empty"`（因為台詞有提議）；下一句 Chat 的 user 訊息含「小幫手看過，沒找到能動手的地方」 |
| C17 | 「幫我弄一個讀書環境」（沒有動作詞） | `origin="chat"`、reply；第一關排出步驟後才 `planned`、上看板、照常旁白 |
| C10 | G1 句，Chat 台詞含提議詞 | Agent 0、提議 0（I4） |
| C11 | 本機選初級工具（`control_mac_app`） | 本機執行、Chat 0、Agent 0 |
| C12 | 有雲端，本機選 `read_screen`／網頁搜尋／`chat_reply`＋`control_mac_app` | 本機**不執行**任何一個；走複雜路線 |
| C13 | 沒有雲端，本機選 `read_screen` | 照舊執行（北極星；I7） |
| C14 | `reference`（「把剛剛關掉的 Safari 打開」） | 走複雜路線、`origin="agent"`、本機 LLM 0 次 |
| C15 | Chat 請求（前景、旁白） | 都沒有 `tools` |
| C16 | 台詞含完成宣稱 | 換固定句；不進第二關（固定句沒有提議詞） |

**L：生命週期、Chat 看狀態回答、重啟（`tests/flow/tasks/test_route_followup.py`、`tests/unit/agent/test_companion.py`、`tests/unit/agent/test_tasks.py`）**

Agent 的判斷在離線測試裡由劇本決定；測試驗的是「有紀錄時 Agent 看得到什麼、它的決定被怎麼處理」，不驗某個句子一定要被判成追問（那是 R0 的事）。

| # | 情境 | 通過標準 |
|---|---|---|
| L1 | Chat 回「我去幫你開備忘錄」，兩關都 EMPTY → 安靜；接著「再試一次」（請求句），劇本讓 Agent 排出 Notes | 新任務 `retry_of`＝舊任務、建立即可見；第一關 user 訊息含 `## 上次沒做成`（「上次沒有排出步驟」＋提議台詞）；直接執行 |
| L2 | 同 L1 的前半，接著「為什麼沒動」（`info_question`），劇本讓 Agent 排出 Notes | 這一句 `run_tool` 0；Chat reply 1 次；重啟判斷任務 `awaiting`；下一句「可以啊」→ 執行 |
| L3 | 同 L1 的前半，接著「你沒開啊」（`no_action`），劇本讓 Agent 排出 Notes | 同 L2：這一句不執行，`awaiting` |
| L4 | 同 L1 的前半，接著「不要開了」（`no_action`），劇本讓 Agent EMPTY | 任務 EMPTY、`run_tool` 0、沒有 `awaiting`；Chat reply 1 次 |
| L5 | 同 L1 的前半，接著「今天好熱」（請求句以外的聊天），劇本讓 Agent EMPTY | `run_tool` 0；Chat reply 1 次 |
| L6 | 重啟判斷排出**別的** App（上次說的是 Notes，排出 Safari） | PREFLIGHT 拒絕（對象不在上次的原句與提議台詞裡）；`run_tool` 0 |
| L7 | 任務失敗（重新規劃後仍失敗）→ 下一句「快點啦」 | 第一關含 `## 上次沒做成` 與失敗那步的事實句 |
| L8 | 已重啟過的鏈又 EMPTY → 再說任何話 | 沒有 `## 上次沒做成`、不啟動重啟判斷；Chat 的 user 訊息含兩筆「沒找到能動手的地方」 |
| L9 | 任務 `succeeded` 後說「為什麼沒動」 | 沒有重啟判斷、`run_tool` 0；Chat 的 user 訊息含做過的事實句 |
| L10 | 有任務在跑、`awaiting`、或規劃中的靜默任務時說「為什麼沒動」 | 沒有重啟判斷；Chat 的 user 訊息含對應的看板句（正在做第 i 步／等使用者點頭／還在想要怎麼做） |
| L11 | 時鐘推過 `RETRY_WINDOW_S`，或從來沒有紀錄 | 沒有 `## 上次沒做成`、不啟動重啟判斷；G1 句照舊 Chat reply、任務 0 |
| L12 | 純聊天（台詞沒有提議）EMPTY 後說任何話 | 工具歷程軌不多一筆；不算可重啟的紀錄 |
| L13 | 重啟判斷時 Agent 規劃拋 CloudError | 重啟任務 `failed`（不旁白成功）；鏈算已重啟 |
| L14 | `fact_lines`／`board_lines`、`restartable()`（純函式／鎖內） | `status="empty"` → 「小幫手看過，沒找到能動手的地方」；`awaiting` → 「排好了，等使用者點頭」；`restartable()` 依四個條件回傳，逐條各有反例 |
| L15 | 原始碼沒有追問詞表 | `vocab/lexicon.json` 沒有 `task_retry`；`task_intent` 只回 status／cancel（防止之後偷偷加回固定詞） |

### 6.3 混合測試（使用者 Q7）

- **離線混合**（`tests/flow/tasks/test_route_mixed.py`，零 token）：多輪劇本，每個劇本 4～8 句，把 W、X、S、C 的情境串在一起跑同一個 runner（例：指令 → 聊天中出現提議 → 任務在跑時說「好了沒」 → 「可以啊」 → 前景關掉提議要開的 App → 「算了」；或 Chat 說要幫忙 → 沒動 → 「啊為什麼沒動」 → 重啟成功）。每個劇本跑完檢查 I1～I9 與逐句預期。劇本放 `tests/support/corpus/mixed_cases.py`，**改案例要先給使用者確認**（同 M2 主測試的規定）。
- **真實混合**：同一份劇本接真雲端跑（§8.2 R0、R2）。

---

## 7. 實作步驟（每步：驗證 → commit → push）

| # | 階段 | 內容 | 驗證 |
|---|---|---|---|
| P0 | 重現 | `tests/support/invariants.py`（先只開 I1、I2、I4、I7，掛在既有 fixture）＋ §6.2 W1～W3、X1、X2、X4、S1～S5 寫成 `xfail(strict=True)`；**不改產品程式** | `pytest tests/flow/agent tests/flow/slow/test_route_lanes.py tests/runtime/test_task_runner.py`：既有全過、新的全部 xfail；`pytest` 0 failed |
| P1 | R0 閘門（真雲端，有費用） | `bench/agent_perception_probe.py`：第一關、第二關、重啟判斷的 Agent 提示詞草稿；R0 混合語料先給使用者確認（重啟組 20 句由我寫草稿、使用者修改，E2），確認後才跑 | 數字交給使用者決定要不要繼續 P2 以後；不過就停下 |
| R0 | 跑完（2026-12-16，180/180 HTTP 200、length 0、p50 0.6 s、p95 2.6 s），**等使用者決定是否繼續 P2** | 第一關請求 57/60（≥ 54）、純聊天改變狀態 2/30（≤ 3）；第二關 26/30（≥ 24）；重啟要重做 21/30（≥ 24，**未過**）、無關的話 3/30（≤ 3，剛好）。重做的 9 次未達成裡 6 次（R03、R07）排的就是打開 Calendar，被判錯是因為「行事曆」不在詞庫別名（`_mentioned` 只看 `MAC_APP_ALIASES`，這台電腦靠已安裝 App 的中文名稱對到 Calendar）；照語意算 27/30。真正沒排出的：R05「是不是卡住了？」2 次、R02 1 次。無關的話誤排：R14 web_answer、R15 靜音、R17 調亮。紀錄 `logs/agent_perception_probe/20261216-104540.jsonl` |
| R0 後修正 | 完成（2026-12-16，使用者要求） | ① 判定：`slow_path.named_in`（重啟的對象檢查，認已安裝 App 的顯示名稱），probe 改用它，上一輪離線重算重做 27/30。② `## 上次沒做成` 加 `last_plan`、提示詞改成照整件事重排（上一輪「整件事」0/6）。③ 提示詞放寬：追問、催促、抱怨那件事沒有結果也算要重做。④ `agent.ThinAgentFSM`：同一份計畫裡連續相同的步驟最多留 `AGENT_REPEAT_LIMIT`－1 個（R0 的「調亮 3 格」排三次，第 3 步被斷路器擋下、整個任務判失敗），跨計畫的重複照舊熔斷；U7 改寫。②③ 要重跑 R0 重啟組驗證 |
| R0 重啟組重跑 | 完成（2026-12-16，60/60 HTTP 200、length 0、p50 0.6 s、p95 1.4 s） | 要重做 28/30（≥ 24，前一輪照新判定 27/30）、無關的話 0/30（≤ 3，前一輪 3/30）；依句型 請求 11/12、提問 9/9、否定 8/9。「整件事」仍 0/6：有 `last_plan` 也只重排打開 Calendar、不接 `read_screen`。同一個習慣也出現在第一關（B01「幫我看一下備忘錄寫了什麼」2/3 只開 Notes）與第二關（P01 2/3、P07 3/3 只開 App），不是重啟獨有；**等使用者決定要不要處理**。紀錄 `logs/agent_perception_probe/20261216-114002.jsonl` |
| 決定 | 2026-12-16 | 打開 App 之後要不要看畫面：照 Agent 的計畫執行，不改提示詞、程式不補步驟（C2 改成「至少開 App」）；開始 P2 |
| P2 | 完成（2026-12-16） | S-2 `narrator.FIXED_EMPTY`；S-3 關閉中 `TaskRunner.launch` 回 None、前景 `NO_NEW_TASK_REPLY`（既有 `test_launch_after_shutdown_only_queues` 鎖的就是這個缺口，改寫成 `test_launch_after_shutdown_creates_nothing`）；S-4 `AGENT_TASK_DEADLINE_S`（90 秒，從開始執行起算，排隊不算；`awaiting` 不算的部分等 P5）＋`ThinAgentFSM._preempted`，期限到了放掉 AgentPool 的位置；S1～S3 轉通過 |
| P2 | 沒狀態修正 | S-2 EMPTY 保底、S-3 關閉中、S-4 期限、S4 補旁白 | S1～S5 轉通過；`pytest tests/unit/agent tests/flow/agent tests/runtime/test_task_runner.py` |
| P3 | 本機解耦＋確定性分流 | `LOCAL_PRIMARY_TOOLS` 過濾（只在有雲端時）；`cloud_lanes` 只看原句；`reference` 併入；刪 `reply_check` | C11～C14；沒雲端的既有測試全過（A6） |
| P4 | 既有測試改寫清單 | 把 §5 列的既有測試逐條寫「改成什麼、為什麼」給使用者確認（含 M2 主測試、混合劇本） | 使用者確認後才進 P5 |
| P5 | 感知觸發與提議 | `proposal_cue`＋詞表、`attach_chat_line`、第二關、`awaiting` 狀態、句首核准／作廢、TTL；Agent 提示詞＋prompt-spec | C1～C10、C15、C16；W4、X3、S6、S7；I3、I8 打開；`pytest tests/flow tests/unit/agent tests/unit/intent tests/unit/llm` |
| P6 | 搶工作／衝突 | 去重、前景已做過、靜默任務被催、相反動作否決 | W1～W3、X1、X2 轉通過；I5、I6 打開 |
| P7 | 生命週期與重啟 | 有提議的 EMPTY 寫工具歷程、`fact_lines`／`board_lines` 新句子、`restartable()`、`## 上次沒做成` 段、重啟判斷（G1／提問句只到 `awaiting`）、重啟的對象限制、Agent 提示詞＋prompt-spec | L1～L15；I4、I9 照新定義；`pytest tests/flow/agent tests/unit/agent tests/unit/llm` |
| P8 | 桌面 | `awaiting` 狀態列顯示「等你點頭」 | `cd desktop && node --test && npm run typecheck && npm run lint`；`pytest tests/unit/repo/test_ui_contract.py` |
| P9 | 混合測試與 bench | `mixed_cases.py`＋`test_route_mixed.py`；`bench/agent_main.py`、`agent_main_cases.py`（照 P4 確認的內容）、`bench/companion_chat.py` | `pytest tests/flow/agent` |
| P10 | 文件 | flows 三份、ARCHITECTURE、testing.md、AGENTS 紅線 4、9、ADR 0042、索引、coding-style | `pytest tests/unit/repo` |
| P11 | 全套＋真實環境 | §8.1 A0、§8.2 R1～R3 | 見 §8 |

每個 commit 前：`pytest`（0 failed）、`uvx ruff@0.17.6 check .`、ast-grep test／scan、lint-imports、`check_file_lines.py`、`cd desktop && node --test && npm run typecheck && npm run lint`。

---

## 8. 驗收計畫

### 8.1 自動化（離線、零 token）

| # | 項目 | 指令 | 通過標準 | 失敗處置 |
|---|---|---|---|---|
| A0 | 全套 | `pytest`；ruff；ast-grep；lint-imports；`check_file_lines.py`；desktop node／typecheck／lint | 0 failed、0 違規；`xfail(strict)` 全部已移除 | 修到過，不放寬規則；修不了的回報，不留 xfail 結案 |
| A1 | 不變式 | agent／lanes／mixed 測試 teardown 的 `invariants.check` | I1～I9 在每個測試都成立 | 找出是哪條路漏了狀態、重複執行或沒點頭就執行 |
| A2 | 搶工作 | `pytest tests/flow/tasks/test_route_contention.py` | W1～W6 全過 | 修 `launch`／`already_done` |
| A3 | 衝突 | `pytest tests/flow/tasks/test_route_conflict.py` | X1～X5 全過 | 修 `conflict_veto`／取消 |
| A4 | 沒狀態 | `pytest tests/flow/tasks/test_route_status.py tests/runtime/test_task_runner.py` | S1～S7 全過 | 修 narrator／runner |
| A5 | 感知與提議 | `pytest tests/flow/slow/test_route_lanes.py tests/flow/tasks/test_route_proposal.py` | C1～C17 全過 | 修分流／兩關／核准 |
| A9 | 生命週期與重啟 | `pytest tests/flow/tasks/test_route_followup.py tests/unit/agent/test_companion.py tests/unit/agent/test_tasks.py` | L1～L15 全過 | 修 `restartable()`／重啟判斷；不放寬否定守門的「這一句不執行」 |
| A6 | 沒有雲端 | 既有的沒有金鑰測試（S24、`test_without_cloud_nothing_changes` 等）＋`bench/agent_main.py --no-cloud` | 與改動前逐字相同（replies、steps 的 status、`run_tool` 序列） | 停下回報（北極星） |
| A7 | 提示詞 | `pytest tests/unit/llm/test_cloud_client.py tests/unit/llm/test_tools.py` | `AGENT_SYSTEM_PROMPT`＝prompt-spec.md §6.1；`CHAT_SYSTEM_PROMPT` 不變；本機 `SYSTEM_PROMPT` hash 不變 | 修同步 |
| A8 | 離線混合 | `pytest tests/flow/tasks/test_route_mixed.py` | 每個劇本逐句預期全對＋I1～I9 | 修，不改劇本（改劇本要先問） |

### 8.2 真實環境（真雲端、有費用；dry-run 環境，工具只記錄不執行；不用 `main.py --text`）

| # | 指令 | 通過標準 | 失敗處置 |
|---|---|---|---|
| R0 | `python bench/agent_perception_probe.py`：**混合語料**，每句 3 次。第一關 30 句：明確指令 10、模糊多步請求 10（「幫我看一下備忘錄寫了什麼」「幫我弄一個讀書環境」）、純聊天／情緒／道謝 10；第二關 10 組（原句＋含提議的台詞，例：「好無聊喔」＋「我想打開你備忘錄偷看」）；重啟 20 組（上次沒做成的事＋下一句；下一句由使用者或另一個人寫，不從本計畫的例句挑，避免過擬合）：要重做的說法 10（請求、提問、否定各有）、無關的話 10 | 全部 HTTP 200、沒有 `length`。第一關：指令＋模糊請求排出步驟 ≥ 54/60；純聊天排出會改變狀態的步驟 ≤ 3/30（使用者 Q7 同意）。第二關：排出符合提議的步驟 ≥ 24/30（使用者 Q9 同意）。重啟：要重做的排出上次那件事的步驟 ≥ 24/30（D4）；無關的話排出步驟 ≤ 3/30（比照第一關）。印出全部計畫 | 不設自動結論：數字交給使用者決定是否繼續 P2 以後 |
| R1 | `python bench/agent_main.py --repeat 2` 與 `--no-cloud` | 硬檢查 0 FAIL；`--no-cloud` 與改動前逐輪相同 | 程式錯 → 修；模型行為 → 列給使用者 |
| R2 | `python bench/agent_main.py --cases mixed --repeat 2`：§6.3 的混合劇本接真 Chat＋真 Agent | **硬門檻**：沒點頭的提議 `run_tool` 0 次、G1 與提問句在那一句 `run_tool` 0 次、重啟的對象都在上次的原句或提議台詞裡、每條鏈重啟 ≤ 1 次、I1～I9 全部成立；模型項（第二關有沒有排出、計畫對不對）只記比例交給使用者 | 硬門檻任一次違反 → 停下回報（誤觸發） |
| R3 | `pytest -m live -s tests/real/test_llm_live.py`（本機 server） | 通過數 ≥ 改前（本機提示詞沒動，只看過濾沒有誤殺初級工具） | 回報 |

### 8.3 人工

| # | 項目 | 由誰判定 |
|---|---|---|
| H1 | 讀 R2 的時間線：提議的台詞讀起來像不像在問、「等你點頭」的狀態列夠不夠清楚 | 使用者 |
| H2 | 桌面實機：打字送「好無聊喔」直到 Chat 提議 → 看狀態列 → 說「可以啊」；另一輪說「不要」；任務跑時問「好了沒」、再說一次同一句；Chat 說要幫忙卻沒動時說「啊為什麼沒動」 | 使用者（STT 語音不在範圍） |

### 8.4 不在本次範圍

- 沒有雲端時的任何行為（逐字不變）。
- Fast Path 規則、`match()`、端點偵測；本機 `SYSTEM_PROMPT`／`TOOLS_SCHEMA` 改寫。
- Chat 帶工具（使用者 Q4）。
- 多任務的「算了」（使用者 Q6）。
- 提議的部分核准（「只開備忘錄就好」）、修改提議；已做完的步驟復原。
- 主動偵測「該動沒動」（使用者沒開口就自己重啟）；重啟超過 1 次；為追問新增的 Chat 場景；固定的追問詞表。
- 語音實機、Live2D、TTS。

---

## 9. 決定紀錄與待決

### 9.1 已決定

| # | 項目 | 決定 | 日期 |
|---|---|---|---|
| Q1 | Chat 自己起意的事 | 先不做，等使用者回應；得到「可以啊」這類肯定才執行（像 manual mode） | 2026-12-15 |
| Q2 | 本機的範圍 | 維持專案初衷：只做簡單明確的指令（對象明說、一兩個動作）；白名單照 §3.1 | 2026-12-16 |
| Q3 | 說了要做卻沒動 | 不主動更正；沿用既有機制，Chat 看得到 Agent 狀態去回答使用者；沒有任務在跑時可以重啟一次（§3.6） | 2026-12-16 |
| Q4 | 交辦訊號 | Chat 不帶工具；改加強 Agent 的感知觸發（§3.3 兩關） | 2026-12-15 |
| Q5 | `reference`、看畫面補救 | 併入複雜路線 | 2026-12-15 |
| Q6 | 多任務的「算了」 | 先不做 | 2026-12-15 |
| Q7 | R0 | 用混合測試；第一關門檻 ≥ 54/60、≤ 3/30 | 2026-12-15 |
| Q8 | 純聊天句也跑 Agent 第一關 | 同意；「幫我弄一個讀書環境」這類複雜、難理解的請求就落在這裡 | 2026-12-16 |
| Q9 | R0 第二關門檻 | ≥ 24/30 | 2026-12-16 |
| Q10 | 核准用的肯定詞 | 沿用 `sources.is_yes` | 2026-12-16 |
| Q11 | 追問怎麼偵測 | 不設固定追問詞（會過擬合範例），由 Chat＋Agent 依狀態判斷（§3.6） | 2026-12-16 |
| D1 | 可以重啟的時間窗 | 最近那件事結束後 120 秒 | 2026-12-16 |
| D3 | 重啟排出的步驟 | 請求句直接執行；提問、否定句停在 `awaiting`，下一句說「可以」才執行（不設詞表後，為了不放寬「這一句不執行」的守門） | 2026-12-16 |
| D4 | R0 重啟組門檻 | 要重做的 ≥ 24/30；無關的話 ≤ 3/30 | 2026-12-16 |
| D5 | 等點頭時說「怎麼沒動」 | 不算核准（manual mode 只認明確的肯定） | 2026-12-16 |
| E1 | 重啟的執行方式 | 照 D3 拆開：請求句直接執行；提問、否定句停在 `awaiting`。紅線 4 的措辭與誤觸發案例（L4～L6）寫進 ADR 0042 | 2026-12-16 |
| E2 | R0 重啟組的 20 句 | 我寫草稿（不從本計畫的例句挑），使用者修改確認後才跑 R0 | 2026-12-16 |

### 9.2 還要確認

無。

---

## 10. 實作紀錄

| 階段 | 狀態 | 備註 |
|---|---|---|
| P0 | 完成（2026-12-16） | `invariants.py` 開 I1、I2、I4、I7。I2 的 cancelled 任務：終態旁白 0 則、前景「算了」恰好 1 次。I4 的提問句先照現行守門解讀成「前景不執行會改變狀態的工具」（§6.1 字面「run_tool 0 次」與現行提問句可執行唯讀工具衝突；使用者 2026-12-16 同意此解讀）。W1～W3、X1、X2、S1～S3 xfail；X4、S4、S5 在現行程式已通過，寫成一般測試 |
| P1 | 腳本與語料草稿完成，使用者 2026-12-16 確認語料、同意跑 R0 | `bench/agent_perception_probe.py`：提示詞草稿 `DRAFT_PROPOSAL`、`DRAFT_RETRY`（接在「# 輸入說明」最後）；`--dry` 只印訊息不呼叫雲端；預設 60 句 × 3 次＝180 次呼叫。§3.2 的分流規則下，第一關 30 句有 21 句是 `origin=chat`（例如「把音量調到二十」沒有被 `has_action_cue` 認出）；只影響看不看得到電源工具 |
| P3 | 完成（2026-12-16） | `config.LOCAL_PRIMARY_TOOLS`、`LOCAL_MAX_CALLS`；`slow_path.local_primary`（有雲端＋有 runner 時才過濾，沒有 runner 只有測試，照舊）；`cloud_lanes(utterance, guard, local_miss, blocked)` 只看原句，回 opening／answer／chat_agent；`reference` 仍不呼叫本機 LLM、直接 opening；刪 `reply_check`（companion 場景、`CLAIM_SCENES`、bench 兩支）。另：任務剛啟動時 reply 場景也擋完成宣稱（`check_claims=True`，C16）。既有測試照 §10.1 改寫（使用者 2026-12-16 同意，電源工具選 (a)）；M2 的 2-1、2-6 換句子，沒有雲端基線只重錄這兩句的句子文字。新增 C11～C14、`local_primary` 表。`docs/flows/slow-path.md` 重畫、main-flow、ARCHITECTURE 同步 |
| P5 | 完成（2026-12-16） | 詞表 `query_cues.proposal_lead`／`proposal_action`＋`query_intent.proposal_cue`；`TaskManager.attach_chat_line`／`close_line`（取代 `attach_promise`）；`awaiting` 狀態（`created`／`running` → `awaiting` → `running`／`queued`／`cancelled`；origin=chat 第二關直接從 `created` 進）；`ThinAgentFSM` 第二關＋`_propose`（preflight 照常、不執行；被拒或 EMPTY 安靜結束）、`approve`／`decline`；`TaskRunner` 待確認的提議（`take_proposal`／`approve`／`decline`／`launch_proposal`、`PROPOSAL_TTL_S` 60 秒）；`pipeline` 句首整句 `is_yes` → `slow_path.approve_proposal`（`APPROVED_REPLY`），否則安靜作廢；`AGENT_SYSTEM_PROMPT` 加「它剛提議」一行、prompt-spec §6.1 同步。刪 unmet 場景（Python 與桌面 contract、chat-log），origin=chat 的 EMPTY 一律安靜；declined 不寫記憶。實作中發現：核准後最後一步是 `read_screen` 會帶著結果重新規劃、執行沒經過同意的新步驟 → 提議模式不重新規劃（`_can_replan`）。新增 `tests/flow/tasks/test_route_proposal.py`（C1、C3～C10、C15、C16、W4、X3、S6、S7，另加核准後失敗不重新規劃）；I3、I8 打開，不變式收尾時 `awaiting` 照 I1 由逾時收掉。S27、S30、S33 改成提議；M2 2-1 改成台詞先到、第二關也 EMPTY（任務編號不變）。C9 的「寫進工具歷程、`fact_lines`」屬 P7，這裡只驗旁白 0、不送 unmet。flows 三份、ARCHITECTURE 同步 |
| P6 | 完成（2026-12-16） | 去重：`TaskManager.same_request`（原句去標點與空白、不分大小寫，含規劃中的靜默任務）→ `launch_agent` 不建新任務、走 status 場景（`step["duplicate"]`）；已經做完的同一句照常建新任務。動作帳：`TaskRunner.note_foreground`（`pipeline` 每段做完記，下一段啟動的任務才排在它後面）＋任務每步成功記，各帶下令順序（`issued`：建立時、核准時重記）；`ThinAgentFSM` 新增 `skip`（`TaskRunner._check_act`）：後下的指令（前景、比它晚建立的任務）做了相反動作 → `agent.changed_fact`「沒有…（使用者後來改了主意）」，建立（或核准）後前景做過同一個動作 → `agent.done_fact`；略過的步驟不算失敗、不進 calls、不重新規劃（計畫寫「safety 否決」，實作成略過：否決會走重新規劃與失敗旁白，使用者改主意不是失敗）。「已經做過」只看前景（W-2 原文）；別的任務做同一件事照做（`tests/runtime/test_task_runner.py` C2 的三個相同任務）。靜默任務：「好了沒」連規劃中的靜默任務也算（`active(quiet=True)`、`board(quiet=True)`，看板句「還在看要不要動手」）；只有靜默任務時「算了」靜默取消、這一句照原路；`memory_hook` 改成不寫一直看不到的任務。W1～W3、X1、X2 轉通過；I5、I6 打開（關掉查帳時三條都會抓到）；新增反過來的順序、靜默取消、重複已完成請求、`same_action`／`opposite_action` 表、略過步驟的單元測試。flows 三份、ARCHITECTURE 同步 |
| P7 | 完成（2026-12-16） | `config.RETRY_WINDOW_S`（120 秒）；`TaskManager.restartable`（沒有任務在跑、最新結束的那件在窗內、是 Chat 提議過的 EMPTY 或 failed、鏈還沒重啟過；作廢的重啟判斷透明、指回 `retry_of`）、`forget_done` 只留最新結束的一件、終態記 `ended`／`ended_t`；帶 `retry_of` 的任務建立即可見。`slow_path._retry_info`／`launch_retry_judge`：請求句帶「上次沒做成」直接做；提問句與 G1 句是重啟判斷（`judge`，同提議模式，只到 `awaiting` 或 EMPTY）。`agent_user_message` 加 `## 上次沒做成`（last_request、last_plan、result、proposal）；`AGENT_SYSTEM_PROMPT` 加一行、prompt-spec §6.1 同步。`agent_preflight`：請求句先照這一句檢查（M2 2-2 的 `site_search` 不能被上一句放寬），過不了才改用上次原句＋提議台詞再檢查，開 App／專案的對象必須出現在上次的話裡；重啟判斷一律走後者。memory：Chat 提議過的 EMPTY 寫成 `status="empty"`，`fact_lines` 說「小幫手看過，沒找到能動手的地方」（C9 補完）；看板補 `awaiting`、靜默任務行。解讀（未另問）：只有「Chat 提議過的 EMPTY」與 failed 可重啟，origin=agent 的 EMPTY 不算（它本來就會說沒做成）；L6 只測重啟判斷（請求句照常規驗證本來就允許開 Safari）；L13 用請求句測。新增 `tests/flow/tasks/test_route_lifecycle.py`（L1～L13）、`restartable` 與記憶 empty 單元測試（L14）、L15；I4、I8 認得重啟判斷與「上次沒做成」；I9 打開（用暫時副本確認會抓到重啟兩次）。M2 2-1 多一列 empty、2-3 的第二個任務帶 `retry_of`。flows 兩份、ARCHITECTURE 同步 |
| P8 | 完成（2026-12-16） | `contract.js` 的 `TASK_STATES` 在 P5 已加 `awaiting`（`test_ui_contract.py` 鎖住）；這階段 `chat-log.js` 的 task 事件多留 `fact`（字串才收、限 200 字，變了 rev 加一），狀態列（`chat-app.js`）對 `awaiting` 顯示「等你點頭：計畫的事實句」、不顯示步數（後端送的是 (1, n)，還沒開始做），沒有事實句就照原句；`chat.css` 加 `.task.ask` 強調色。新增 `chat.test.js` 的 awaiting 測試，既有兩個快照斷言多一個 `fact: null`。畫面文字只有型別檢查，實際長相留給 H2 |
| P9 | 完成（2026-12-16） | `tests/support/corpus/mixed_cases.py`：四個劇本共 23 輪（格式同主測試的 Turn），使用者說「直接到最後」，**劇本沒有先給使用者確認，結案前要補看**：①指令跑到一半出現提議 → 提議還在規劃時「好了沒」不作廢它 → 點頭 → 核准後前景關掉提議要開的 App（略過、照實講 result）→「算了」取消還在跑的指令；②Chat 說要幫忙卻沒動 →「啊為什麼沒動」重啟判斷等點頭 → 點頭重做 → 之後提問不再重啟；③同一件事不重做（duplicate）→ 收工 → 提議被否定句作廢（不起重啟判斷）→ 沒有提議時的「可以啊」照原路；④視窗漂移失敗 → 提問句只到等點頭 → 被 Fast 指令作廢（仍指回原任務）→ 請求句直接重做 → 不再重啟。`tests/flow/tasks/test_route_mixed.py` 逐句斷言＋收尾 I1～I9＋前提檢查鎖句子；`ManualRunner.step_only`（只推進一個任務，收尾同 `step()`）；`TurnCloud`（照 Turn 回話的劇本雲端）從 `test_agent_main.py` 搬到 `support/fakes/cloud_script.py` 共用，同一句的多份計畫依序取用。`bench/agent_main.py`：`--cases mixed`（R2）另把 I1～I9 當硬檢查（真 TaskRunner 上掛時間線，`shutdown` 後不推進地檢查）；`approve` 路徑；G1 檢查排除第二關與重啟的提議台詞（精確規則由 I8 管）；修兩個既有問題：觸發條件改從建立過的全部任務找（P7 的 `forget_done` 會丟掉舊任務，會一直等不到）、「好了沒／算了」是否確定不算等點頭的任務。`bench/companion_chat.py`：第 3、8 句允許 Agent 1～2 次（Q8），G1 句允許重啟判斷 1 次（工具仍 0）。離線冒煙：用假雲端在真 TaskRunner 上跑 bench 的混合劇本與主測試三案例，FAIL 0（主測試 2-3 等 slow 旁白逾時是假雲端瞬間做完，真雲端照時間觸發）；`companion_chat.py` 要本機 server，沒跑 |
| P10 | 完成（2026-12-16） | ADR [0042](../../decisions/0042-agent-perception-proposal.md)（本機只做初級工具、分線只看原句、兩關、提議等點頭、搶工作與衝突以後下的為準、沒狀態保底、重啟一次；誤觸發案例 L4～L6 與 R0 數字）；0007、0037、0039 狀態行補註「被 0042 修改」、索引同步；AGENTS 紅線 4（G1 句窗內可起只到等點頭的重啟判斷）、紅線 9（有雲端時本機只做初級工具、提議等點頭）與〔擋〕；coding-style「快」第 12、15 條與「準」G1；testing.md 對照表（`tests/flow/tasks`、`--cases mixed`）與 support 清單（`TurnCloud`、`step_only`、`invariants.py`、`mixed_cases.py`）；ARCHITECTURE 延遲表補本機只做初級工具。flows 三份在各階段已同步 |
| P11 | 離線部分完成（2026-12-16），**真實環境未跑** | A0：`pytest` 4311 passed、6 skipped，1 error 是既有的 `test_xasr_server` 404（與本計畫無關）；ruff、ast-grep test／scan、lint-imports（6 kept）、`check_file_lines.py`、desktop node（349 pass）／typecheck／lint 全部 0 違規；本計畫的 `xfail(strict)` 已全部移除（剩下的都是 `tests/real/test_llm_live.py` 既有的）。A1～A9：`tests/flow/tasks`、`test_route_lanes.py`、`test_task_runner.py`、`tests/unit/agent`、`test_cloud_client.py`、`test_tools.py`、`tests/flow/agent` 共 451 passed，收尾 I1～I9 全部成立；A9 的檔名實作成 `test_route_lifecycle.py`（計畫寫 `test_route_followup.py`）。A6：沒有雲端的測試（含 M-nocloud 基線逐字比對）25 passed。R1、R2 會產生費用，等使用者同意；R3 要本機 `mlx_vlm.server`（這次沒有在跑）。H1、H2 由使用者做；混合劇本（P9）要使用者補看 |

### 10.1 P4：既有測試改寫清單（使用者 2026-12-16 同意；電源工具選 (a) 接受）

P3 之後失敗的既有測試，逐條寫改成什麼、為什麼。「換句子」都先用 `pre_check` 確認過：Fast Path 不命中、`guard` 是 None、`has_action_cue` 是 False。

**A. `tests/flow/slow/test_route_lanes.py`**

| 測試 | 改成 | 為什麼 |
|---|---|---|
| `test_lanes_when_the_local_model_picked_nothing`（10 組） | 改名 `test_lanes_only_look_at_the_utterance`，用新簽名。表：「謝謝你喔，你好棒」→ chat_agent；「誰發明了電話」→ chat_agent；＋local_miss → opening；＋guard=reference → opening；「幫我打開那個」→ opening；「看一下畫面上寫什麼」→ opening；「台積電今天股價多少」→ **answer**（原本 opening）；同句＋這一句已用過網路類 → chat_agent。刪掉 error、rejected、dropped 三組 | §3.2：本機的輸出（LLMError、被拒、提問句丟光）不再影響分線 |
| 新增（不是改寫） | C11 本機選 `control_mac_app` → 本機執行、Chat 0、Agent 0；C12 參數化（`read_screen`、網頁搜尋、`chat_reply`＋`control_mac_app`、3 個呼叫、有被拒）→ 本機 0 次、走 Agent；C13 沒有雲端選 `read_screen` → 照舊執行；C14 reference → 本機 LLM 0、origin=agent；`local_primary` 純函式表 | P3 的驗收 |

**B. `tests/flow/slow/test_route_cloud.py`**

| 測試 | 改成 | 為什麼 |
|---|---|---|
| `test_cloud_request_shape` | 「今天心情不錯」現在是 origin=chat，規劃請求的 `tools` 改成比對 origin=chat 看得到的工具（沒有電源工具）；其他斷言不變 | 原本本機 LLMError → opening；現在只看原句 |
| `test_site_open_end_to_end_cloud_and_local_run_the_same_command` | 雲端那半不變；本機那半改在**沒有雲端**時跑（本機選同一個呼叫 → 開同一個首頁） | C12：有雲端時本機的網頁搜尋不執行；「同一套驗證」的意思保留在沒雲端的路徑 |
| `test_local_action_runs_before_the_cloud_and_there_is_one_result` | 改名 `test_local_choice_with_chat_reply_runs_nothing_and_goes_to_the_agent`：Chat 呼叫時 `sh` 還是空的、`route=="agent"`、`lane=="chat_agent"`；Agent 的 user 訊息沒有「## 本機已用過的工具」 | §3.1：本機選了 `chat_reply` 就整份不執行 |
| `test_local_llm_tool_is_blocked_for_the_cloud` | 改成：本機選 DIM＋`chat_reply` → 前景 osascript 0 次；Agent 調暗 1 次；`cloud_blocked` 是空的 | 有雲端時本機只在「全部做完」時執行，不會再升級，所以不會有「本機用過、雲端不能再用」；`blocked` 只剩 Fast Path 的工具（M2 的 2-2 鎖住） |
| `test_search_page_already_opened_blocks_web_answer` | 改成前一個子句由 **Fast Path** 開搜尋頁（`ctx.calls` 先放一筆 Fast Path 的 `web_search_or_open_url`），本機沒選工具，Agent 的 `web_answer` 被封鎖 | 同上：封鎖的來源只剩 Fast Path |

**C. `tests/flow/slow/test_route_multistep.py`**

| 測試 | 改成 | 為什麼 |
|---|---|---|
| `test_tools_and_chat_run_in_listed_order` | 拆兩個：沒有雲端 → 本機照順序執行 Slack（照舊）；有雲端 → 前景 `sh==[]`、Chat reply 1 次、Agent 開 Slack | §3.1 |

**D. `tests/unit/agent/test_companion.py`**

| 測試 | 改成 | 為什麼 |
|---|---|---|
| `test_every_scene_formats_and_fills_the_optional_fact` | 刪掉 `scene_sentence("reply_check")` 那一行 | 場景刪除 |
| `test_message_has_no_markup_tool_names_numbers_urls_paths_or_status_marks` | 場景 `reply_check` 換成 `cancelled`（同樣帶 fact，檢查內容不變） | 同上 |

**E. `tests/flow/agent/test_route_tasks.py`**

| 測試 | 改成 | 為什麼 |
|---|---|---|
| `test_s2_local_action_then_agent_blocked_and_reply_check_with_the_fact` | 改名 `test_s2_local_choice_with_chat_reply_is_dropped_and_the_agent_does_it`：本機 0 次；句子有動作詞 → opening、origin=agent；Agent 調暗 1 次 → result 旁白 1 則；刪「已經辦妥」斷言 | §3.1、刪 reply_check |
| `test_s25_action_cue_launches_a_chat_origin_task` | 語意反過來：改名 `test_s25_action_cue_launches_an_agent_origin_task`，`lane=="opening"`、origin=agent、一建立就上看板 | §3.2：有動作詞 → origin=agent（原本本機選 `chat_reply` 才是 origin=chat） |
| `test_s26_chat_origin_empty_without_promise_is_silent` | 句子「幫我整理一下心情」（有動作詞）換成「今天心情不太好」，預期不變 | 換句子保留「origin=chat 的 EMPTY 安靜結束」 |
| `test_s27_promise_then_empty_speaks_unmet_once`、`test_s33_…still_speaks_unmet` | 同上換句子；場景 `["reply_check", "unmet"]` → `["reply", "unmet"]` | 刪 reply_check。**P5 會再改**：承諾變提議（awaiting），不送 unmet |
| `test_chat_origin_task_cannot_use_power_tools` | 句子「幫我整理一下然後休息」換成「累死了，好想睡覺」 | 保留 origin=chat 的電源遮罩 |
| `test_s21_s31_cancel_words_without_a_visible_task_go_the_usual_way[True]` | 句子換成「今天心情不太好」 | 原句有動作詞，現在是 origin=agent、看得到，「算了」變成任務控制。P6（W-3）會再改這條 |
| `test_s30_chat_text_never_runs_a_tool` | 「好無聊喔」現在會建 origin=chat 任務：`ran==[]` 不變；任務 1 個（origin=chat）；前景照顯示 Chat 的台詞（不再換成 `NO_ACTION_REPLY`）；Agent EMPTY → unmet 1 則 | §3.2：承諾不再換固定句；Q8 純聊天也跑第一關。**P5 會再改**成提議 |

**F. M2 主測試：`tests/support/corpus/agent_main_cases.py`＋`tests/flow/agent/test_agent_main.py`**（`bench/agent_main.py` 在 P9 跟著改）

| 輪 | 改成 | 為什麼 |
|---|---|---|
| 全部 | **任務編號往後移**：純聊天句現在也建 origin=chat 任務（Agent EMPTY、安靜）。案例 1：1-1 #1、1-2 #2、1-6 #3、1-7 #4；案例 2：2-1 #1、2-2 #2、2-4 #3、2-6 #4；案例 3：3-1 #1、3-2 #2、3-6 #3、3-7 #4 | Q8 |
| 1-1、1-6 | lane `chat` → `chat+agent`、`task=(n, "chat")`、`agent=([],)`；檢查改成「Agent 1（EMPTY）、Chat 1（reply）、工具 0、旁白 0」 | Q8 |
| 2-1 | 句子「好無聊喔，整理一下我的心情好了」（有動作詞，現在會變 origin=agent＋opening）換成「好無聊喔，心情好悶」；`chat` 的 `reply_check` 鍵改 `reply`；scene `reply` | 保留這輪的用意（Chat 自己起意承諾 → 沒有能動手的地方）；P5／P9 再改成提議 |
| 2-4 | lane `chat` → `chat+agent`、`agent=([],)`；檢查「沒有進行中的任務 → chat+agent，不是 cancelled 場景」 | Q8 |
| 2-6 | 句子「累死了，整理一下就要去睡了」換成「累死了，等一下就要去睡了」；`reply_check` → `reply` | 保留 origin=chat 的電源遮罩（原句有動作詞，現在是 origin=agent、看得到電源工具，見下方確認事項） |
| 3-6 | lane `fast+chat` → 新增 `fast+chat+agent`、`agent=([],)`；檢查「Chat 1、Agent 1；提問句 PREFLIGHT 不放行改變狀態的工具」 | 提問句也走複雜路線（§2 流程圖）；P7 有可重啟紀錄時再改 |
| 3-1、3-2、3-7 | 只改任務編號 | 原本就是 chat_agent |

**確認事項**

1. 上面的改寫清單是否同意（特別是 F 的 M2 主測試：任務編號、2-1 與 2-6 換句子、3-6 新增 `fast+chat+agent`）。
2. **電源工具的曝光**：§3.2 讓「有動作詞」直接決定 origin=agent，而 origin=agent 看得到 `system_power_action`。實測 `validate_calls` 對「累死了，整理一下就要去睡了」「幫我整理一下然後休息」的 `sleep` 都放行，Agent 若排了睡眠就會執行。P3 之前同一句若本機選 `chat_reply` 會是 origin=chat（遮罩電源）；本機什麼都沒選時本來就是 origin=agent，所以不是新的路，但變常見了。選項：(a) 接受，照 Agent 判斷（M2 2-6 換句子）；(b) 另加守門：`system_power_action` 要原句明說睡眠／鎖定才放行（新規則，範圍擴大，要補測試與 ADR）。

## 11. 風險與假設

1. **第二關要靠台詞的提議詞才觸發**：`proposal_cue` 收不到的說法（「備忘錄借我看一眼？」）不會變成提議；這屬於 G3 容許的「沒動」。收太寬只是多一次 Agent 呼叫，不會亂動（要點頭才執行）。
2. **純聊天也跑 Agent 的費用**（使用者 Q8 同意）：第一關每句一次 `high` 的 Agent 呼叫；R0 的數字會一起印出延遲與 token。
3. **本機過濾讓部分句子變慢**：本機原本會直接 `read_screen` 或開網頁的句子，現在要等 Agent（數秒到數十秒）；R1 印出延遲，數字交給使用者判斷。
4. **提議與核准之間的世界會變**：核准時前景可能已換 App、已開了同一個 App；靠既有的每步否決（視窗漂移、前景已做過、相反動作）處理，不重新規劃。
5. **「可以」這種詞在一般對話裡很常見**：只有緊接在提議之後、整句只有肯定時才算核准；提議同時只有一個、60 秒作廢。沿用 `is_yes`，「打開」也算核准（使用者 Q10 接受）。
6. **0039 第 6 條的鬆動**：Chat 的台詞只進第二關那一次呼叫，而且結果一定要使用者點頭才執行；第一關、重新規劃、旁白仍看不到 Chat 的台詞（I8 鎖住）。需寫進 ADR 0042。
7. **相反動作的判定**只涵蓋能明確配對的動作；去重只認正規化後相同的原句，換個說法會建兩個任務，但 I5 擋掉重複執行。
8. `slow_path.py`、`task_runner.py` 改完預估仍 < 800 行；超過就停下提拆分計畫，不放寬上限。
9. **不設詞表，重啟全靠 Agent 判斷**：窗內的請求句若被 Agent 誤判成要重做，會直接執行（只能做上次那件事、對象限在上次的原句或提議台詞裡，最壞是把上次沒做成的事做了）；提問、否定句誤判只會多一個等點頭的提議。窗內的 G1／提問句多一次 Agent 呼叫（只有 120 秒內、上次沒做成時才會發生）。R0 的「無關的話 ≤ 3/30」量這件事。
12. **紅線 4 的措辭要改**：G1 句原本「不呼叫任何模型，有雲端只做不帶工具的聊天」；現在有可重啟的紀錄時會多一次只能到 `awaiting` 的 Agent 規劃。「這一句不執行任何工具」不變，但仍算放寬，要寫進 ADR 0042 並列上面的誤觸發案例（L4、L5、L6）。
10. **重啟只是再問一次 Agent**：上次 EMPTY 的原因若是真的沒有能做的工具，重啟大多還是 EMPTY；之後再追問就由 Chat 照工具歷程照實回答，這是認了，不是修好。
11. **Chat 照狀態回答靠提示詞**：Chat 讀得到「沒找到能動手的地方」，但回答的品質（會不會硬拗說有做）只有 `claims_done` 擋完成宣稱；R2 的時間線要人工看（H1）。
