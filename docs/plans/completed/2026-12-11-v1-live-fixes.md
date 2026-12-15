# v1.0 實測修正：本機只做簡單指令、完成宣稱與防止睡眠、Chat 看得到最近操作、聊天句不派開場

- 日期：2026-12-11
- 分支：`feat/v1-chat-agent`（接在 v1.0 第 11 步之後）
- 狀態：**已結案（2026-12-12）**，決策併入 [ADR 0039](../../decisions/0039-chat-agent-dual-track.md) 第 7 條；§2.1 的本機提示詞草稿 live 未達標，維持原文
- 依據：M2／R2／R4 實測（`logs/agent_main/20261211-193555/`、`logs/agent_main/20261211-194635/`）
- 文件：flows、ARCHITECTURE 隨每一步同步；`coding-style.md`（紅線 4 的守門例外、LLM 看不到的工具清單、紅線 2 的提示詞）、AGENTS、ADR 與索引照 AGENTS 的規定放在同一個 commit，結案時一起做（與 v1.0 相同）
- 會修改的決策：[0002](../../decisions/0002-stable-prompt-prefix.md)（`SYSTEM_PROMPT` 原文與字數上限，紅線 2）、紅線 4（否定句守門多一個窄句型例外：防止睡眠）、v1.0 計畫 §2.1 分線表（本機沒選工具又沒有動作詞）。結案時併入 v1.0 的 ADR

## 1. 問題與原因

| # | 實測現象 | 原因 |
|---|---|---|
| 1 | M2 預期走 Agent 的句子大多被本機接走：「幫我弄一個適合讀書的環境」只開 Notes；「好了沒」「算了」「累死了，整理一下就要去睡了」都去看畫面；R4 雲端 10 句 Agent 0 次 | `SYSTEM_PROMPT` 只說「依指令呼叫工具」，2B 模型遇到模糊句、聊天句也硬選一個工具（多半是 `read_screen`、`control_mac_app`）；照 0037，本機選了工具就執行、不升級 |
| 2 | G1「別讓電腦睡眠」→ 雲端回「好，我設定了。」，什麼都沒做也沒被擋；而且這句其實是合理的指令，目前沒有任何功能能做 | (a) 沒有防止睡眠的功能，合理指令被否定守門擋到 G1；(b) `G1_NOTE` 對 Chat 說「這句話裡沒有要它動手的事」，對這句是錯的事實，模型就順著答應；(c) 事後的 `claims_done` 詞表沒有「我設定了」這種說法（詞表本來就補不完，不是主要手段） |
| 3 | R4「我剛剛叫你開什麼」→「沒印象」 | `companion.fact_lines` 只讀工具歷程軌道裡 `origin=task` 的 2 筆；Fast Path 與本機工具的操作（`origin=fast`）Chat 看不到，而且 fast 的紀錄沒有事實句 |
| 5 | 「謝謝你喔，你好棒」→ 派背景任務、Chat 回成「丟給小幫手」的開場；任務 EMPTY 後的旁白又去回「今天好累喔」 | 三個環節：(a) 本機沒選任何工具（沒選 `chat_reply`）→ `cloud_lanes` 判成 opening（Agent＋開場）；(b) 開場的回覆不寫進 Chat 對話軌（`CHAT_TRACK_SCENES` 只有 reply／reply_check），也沒記成任務的 `last_narration`（`launch_agent` 只呼叫 `note_spoken`）；(c) 所以 empty 場景的 user 訊息裡，唯一的對話是 1-1「今天好累喔」那輪，模型就去接那句，而且等於對同一句回第二次 |

第 4 項（R2 長度、多行、夾英文）依使用者決定先維持。

## 2. 方案

### 2.1 本機提示詞收斂（#1，也是 #5(a) 的根本修正）

`SYSTEM_PROMPT` 改成三分法（散文、第二人稱，維持 0002 註解裡實測較好的寫法）：

- 簡單明確的指令（對象清楚、一兩個動作）→ 呼叫工具（照舊）。
- 閒聊、心情、道謝、提問、催促、喊停、與操作無關的話 → 呼叫 `chat_reply`（升級後 `cloud_lanes` 依動作詞分 chat／reply_check，不變）。
- 要好幾步、要先查再決定、說不清楚要做什麼 → 不呼叫工具（升級後走 opening＝背景 Agent，不變）。

草稿（約 200 字，實測後定稿）：

> 你是運行在 macOS 上的本地語音控制助手，只處理簡單明確的指令：依使用者的繁體中文指令呼叫工具，可一次呼叫多個。閒聊、心情、道謝、提問、催促或與操作無關的話，呼叫 chat_reply。要好幾步、要先查再決定，或說不清楚要做什麼的請求，不要呼叫工具。『打開瀏覽器查某事』只需呼叫 web_search_or_open_url，不要另外開啟瀏覽器。app_name 必須使用標準英文名稱。

- `TOOLS_SCHEMA` 不動。`SYSTEM_PROMPT_MAX_CHARS`（目前 155，剛好用滿）調到新原文的長度，`PREFIX_SHA256` 更新（紅線 2 的既定程序）。
- `cloud_lanes`、`needs_cloud` 不改。

### 2.2 完成宣稱：從源頭處理，不擴充詞表、不加請求（#2，使用者 2026-12-11 定）

`claims_done` 是事後的安全網（Chat 說了沒發生的事 → 換固定句），詞表永遠補不完，不是主要手段。這次只做兩層：

- **A. 不讓情境發生**：合理的指令補上功能路徑，就不會被否定守門擋到 G1 再由 Chat 敷衍（本次是防止睡眠，見 2.5）。
- **B. 給 Chat 正確的事實**：「好，我設定了」的直接原因是 G1 的 note 寫「這句話裡沒有要它動手的事，它也什麼都沒動」，對「別讓電腦睡眠」這種其實在要求做事的句子，前半句是錯的事實，模型就順著答應了。`companion.G1_NOTE` 改成只陳述實際發生的事，草稿：
  > 這句話它一個動作都沒做；就算聽起來像是要它動手，它這次也沒動，不能說成已經辦好或正在辦。
  
  同時逐一檢查 `CLAIM_SCENES` 七個場景句與看板句，只能陳述執行紀錄裡有的事（目前看過：opening、reply_check、progress、slow、failure、unmet、status 都已寫明「結果還沒出來／沒成」，不改）。
- **不做**：擴充 `_CLAIM_RE`、判官呼叫、Chat 自報、新的路由。`claims_done` 維持現狀，當最後一道網。

### 2.3 Chat 看得到最近 5 件操作（#3）

- `pipeline` 寫工具歷程軌道（`memory.STORE.add_action`）時，用 `agent.describe` 產生事實句填進 `fact_summary`（背景任務原本就有）。
- `companion.fact_lines`：取工具歷程軌道最新 5 筆（fast＋task，舊→新），fast 的格式「使用者說「打開小算盤」時，它打開了小算盤。」，task 的格式照舊。
- `ACTION_HISTORY_LEN` 目前 6 ≥ 5，不改；`ACTION_HISTORY_TTL_S`（10 分鐘）照舊。

### 2.4 本機沒選工具又沒有動作詞：只聊天＋Agent 靜默判斷（#5，使用者 2026-12-11 定）

- `cloud_lanes` 的 opening 條件拆開：本機**沒選任何工具**，而且不是 LLMError、不是 `local_miss`、沒有被拒的呼叫、句子**沒有動作詞**（`has_action_cue`）、不是要看畫面、不是會變的事實 → 新的 `chat_agent` 線。其他沒選工具的情況照舊走 opening。
- `chat_agent`：前景用一般聊天（reply 場景，不提小幫手）回一次；背景照 reply_check 的方式啟動 Agent（`origin="chat"`：排出步驟前不發旁白、不上狀態列、不算進任務控制；EMPTY 安靜結束、不寫記憶；回覆有承諾時照舊 `attach_promise`）。Agent 排出步驟（例如「幫我弄一個適合讀書的環境」）才開始做、才有旁白。
- reply 場景採用的回覆照舊寫進 Chat 對話軌（`CHAT_TRACK_SCENES` 不改，開場仍不進對話軌，§11 不變）。
- 另修一個小錯：`launch_agent` 採用開場時只呼叫 `narrator.note_spoken`，沒把開場的文字記成任務的 `last_narration`；補上，之後同一個任務的旁白（含 empty）會帶「它記得上一次是這樣說的」，不會再回一次或去接更早的那輪。

### 2.5 防止睡眠（#2 的「對應功能指令路徑」，使用者 2026-12-11 定）

- **新的本機工具 `keep_awake(minutes)`**（`system_tools`，登記在 `local_actions`，只給 Fast Path 用，**不進 `TOOLS_SCHEMA`、雲端與 Agent 看不到**）：`subprocess.Popen(["caffeinate", "-d", "-i", "-t", 秒數, "-w", 助手的 pid])`，背景執行不卡 `command_worker`；`-t` 是程序自己的時限，`-w` 讓助手結束時一起結束。再說一次就先結束舊的再起新的。`minutes=0`＝提前結束（「⏭️ 本來就沒有在防止睡眠」）。
- 時長：預設 60 分鐘；句子說了時長照說的（「兩小時」「30 分鐘」「一個半小時」，用 `normalize.zh_to_int`），上限 8 小時（超過就用 8 小時並在結果說明）。結果字串：「✅ 電腦會保持清醒到 21:30（1 小時）」。
- **Fast Path 規則**（`_r_negated_command`，在否定守門之前；整句錨定、只收窄句型，同 0036 的做法）：
  - 防止：`^(?:幫我)?(?:先)?(?:不要|別)(?:讓)?(?:電腦|mac|螢幕)?(?:睡著|睡眠|睡覺|休眠|進入睡眠|自動睡眠)(?:時長)?$`，以及 `^(?:讓)?(?:電腦|mac)?保持(?:清醒|不睡)(?:時長)?$`、`^防止(?:電腦)?睡眠(?:時長)?$`
  - 結束：`^(?:電腦)?可以睡(?:了|覺了)$`、`^恢復(?:自動)?睡眠$`、`^取消防止睡眠$`、`^不用(?:再)?保持清醒了$`
- **誤觸發案例（放寬守門前先列，紅線 4；都要有測試證明不會命中）**：
  | 句子 | 應該 | 理由 |
  |---|---|---|
  | 昨天別讓電腦睡眠 | 不命中（敘述） | 整句錨定，「昨天」開頭不符 |
  | 我沒有讓電腦睡眠 | 不命中 | 「沒有」不在句型 |
  | 不要讓電腦睡眠會很耗電嗎 | 不命中（提問） | 整句錨定 |
  | 別讓電腦睡眠模式打開 | 不命中 | 整句錨定 |
  | 不要讓我睡著 | 不命中 | 主詞只收電腦／mac／螢幕或省略；「我」不符 |
  | 不要睡 | 不命中 | 太短、可能是在跟人說話：一定要有「睡眠／睡著…」的完整詞且前面有不要／別＋（讓）＋（電腦） |
  | 不要讓電腦睡眠了 | 不命中 | 「了」結尾可能是抱怨（「不要讓電腦睡眠了啦，很耗電」），照舊交給守門 |
  | 我可以睡了嗎 | 不命中 | 提問 |
  | 我可以睡了 | **命中結束**（已知取捨） | 只是結束防止睡眠，不會讓電腦睡；沒在防止時回 ⏭️ |
- 「讓電腦睡眠」（真的睡）的固定句不動。
- 這句之後走 Fast Path 不再到 Chat；其他說法（「電腦先不要睡喔」）仍會到 G1 只聊天，靠 2.2(B) 的事實句不謊稱。

## 3. 實作步驟（每步：驗證 → commit → push）

| 步 | 內容 | 驗證 |
|---|---|---|
| 1 | 2.2(B) `G1_NOTE` 改寫；`bench/chat_prompt.py` 加 G1 句組（見 §4.2） | `pytest tests/unit/test_companion.py tests/flow/test_route_guard.py tests/flow/test_route_lanes.py` |
| 1b | 2.5 防止睡眠：`keep_awake` 工具（假 Popen 測試）、Fast Path 規則、誤觸發案例測試 | `pytest tests/unit/test_completeness.py tests/unit/test_endpoint.py tests/flow/test_route_fast.py tests/flow/test_route_fast_coverage.py tests/flow/test_route_guard.py tests/unit/test_guard.py tests/unit/test_routing_snapshot.py`＋新測試（紅線 3） |
| 2 | 2.3 fast 事實句＋Chat 最近 5 件＋測試 | `pytest tests/unit/test_companion.py tests/unit/test_memory.py tests/flow/test_route_cloud.py tests/flow/test_agent_main.py` |
| 3 | 2.4 `chat_agent` 線、開場記成 `last_narration`＋測試；`bench/agent_main.py` 與案例資料的預期隨分線更新 | `pytest tests/unit/test_task_intent.py tests/flow/test_route_lanes.py tests/flow/test_route_tasks.py tests/flow/test_route_narration.py tests/flow/test_agent_main.py tests/flow/test_route_cloud.py` |
| 4 | 2.1 本機提示詞：先跑改動前的基線，再改原文、hash、字數上限；新增 live 分類語料（見 §4） | `pytest -m live -s`（改前、改後各一次） |
| 5 | 文件（flows、coding-style 紅線 2 的說明、ARCHITECTURE、v1.0 計畫 §11）；全套檢查 | `pytest`、ruff、ast-grep、lint-imports、行數、desktop |
| 6 | 重跑 M2（真雲端 2 次＋`--no-cloud`）與 R4 兩種模式 | 見 §4 |

## 4. 驗收計畫

### 4.1 自動化（離線）

| 項目 | 指令 | 通過標準 | 失敗處置 |
|---|---|---|---|
| G1 事實句 | `pytest tests/unit/test_companion.py tests/flow/test_route_guard.py tests/flow/test_route_lanes.py` | G1 的 Chat user 訊息含新的 `G1_NOTE`、不含「沒有要它動手的事」；`claims_done` 與其測試不變 | 修 `companion` |
| Chat 最近操作 | `pytest tests/unit/test_companion.py tests/flow/test_route_cloud.py` | Fast Path 開小算盤後，下一句 Chat 的 user 訊息含「打開了小算盤」；超過 5 筆只留最新 5 筆 | 修 `fact_lines` |
| 沒選工具又沒動作詞 | `pytest tests/flow/test_route_lanes.py tests/flow/test_route_tasks.py` | 「謝謝你喔，你好棒」本機回空：Chat 只呼叫 1 次、場景 reply、回覆不含小幫手的開場；Agent 回空 → 0 則旁白、不寫記憶；同樣情況下 Agent 排出步驟 → 照常執行並有旁白；有動作詞／LLMError／local_miss／被拒 → 照舊 opening 或 reply_check | 修 `cloud_lanes` |
| 開場記成上一則旁白 | `pytest tests/flow/test_route_narration.py` | opening 後任務的 `last_narration` 是開場那句；EMPTY 旁白的 user 訊息含「它記得上一次是這樣說的：「（開場）」」 | 修 `launch_agent` |
| 防止睡眠 | 新增 `tests/unit/test_keep_awake.py`、`tests/flow/test_route_keep_awake.py` | 「別讓電腦睡眠」→ `keep_awake(60)`、「別讓電腦睡眠兩小時」→ 120、「保持清醒十小時」→ 480＋說明；「可以睡了」→ `keep_awake(0)`；§2.5 誤觸發表逐句不命中；假 Popen 收到 `caffeinate -d -i -t 3600 -w <pid>`，再說一次先結束舊的；`TOOLS_SCHEMA` hash 不變 | 收窄句型 |
| 提示詞前綴 | `pytest tests/unit/test_tools.py` | hash 與字數上限是新原文 | — |
| 全部 | `pytest`＋ruff＋ast-grep＋lint-imports＋行數＋desktop | 0 failed、0 違規 | 停下回報 |

### 4.2 真實模型（本機 server；雲端那幾項會產生費用）

| 項目 | 指令 | 通過標準 | 失敗處置 |
|---|---|---|---|
| live 既有案例 | `pytest -m live -s`（改前、改後） | 改後通過數 ≥ 改前；延遲 p50 不超過改前的 110% | 調原文重跑；兩版都不行就停下回報 |
| 三分類語料（新，約 30 句：簡單指令 10、聊天／道謝／催促／喊停 10、多步驟或模糊 10） | `pytest -m live -s tests/real/test_llm_live.py -k local_scope`（改前、改後） | 簡單指令選對工具 ≥ 9/10 且不低於改前；聊天類選 `chat_reply` 或不選工具 ≥ 9/10；模糊類不選會改變狀態的工具 ≥ 8/10（使用者 2026-12-11 定） | 調原文 |
| G1 不謊稱（R2 加一組） | `python bench/chat_prompt.py`：G1 句 10 句 × 3 次（像指令的否定句「電腦先不要睡喔」「不要把音樂關掉」「先別鎖螢幕」，敘述句「昨天把音量調到50」「我剛剛自己開了 Safari」等），user 訊息用新 `G1_NOTE`；改前改後各跑一次 | 30 則回覆都列出來給使用者逐則判定有沒有說成做好或正在做；自動部分只照現有 `claims_done` 記錄，不當通過條件 | 改 `G1_NOTE` 措辭重跑 |
| M2 | `python bench/agent_main.py --repeat 2`、`--no-cloud` | 硬檢查 0 FAIL；1-2、1-7、3-1、3-2 這類句子走到 Agent（「模」項不符數比 `20261211-193555` 少） | 列出逐輪差異給使用者判定 |
| R4 | `python bench/companion_chat.py --no-cloud`、`python bench/companion_chat.py` | 兩種模式 10/10（含第 4 句提到小算盤、第 5 句不出現完成宣稱） | 回報 |

### 4.3 人工

- M2 的 `review.csv`：「謝謝你喔，你好棒」只回一次、不提背景小幫手；旁白不去接更早的句子。由使用者判定。

### 4.4 不在本次範圍

- R2 的長度、多行、夾英文（使用者決定先維持）。
- `cloud_lanes`、`needs_cloud` 的規則。
- 防止睡眠給 LLM（本機、雲端、Agent）用：只走 Fast Path。
- 完成宣稱的判官呼叫、Chat 自報、擴充 `_CLAIM_RE`（使用者 2026-12-11 定：不增加請求與路由）。

## 5. 風險與假設

- 2B 模型對提示詞很敏感：0002 的註解記過「改成條列／第三人稱正確率掉 8/80」「加一句不要寫長篇正確率掉 3～6/96」。這次加兩句，簡單指令的正確率可能下降；以 live 改前改後比對為準。
- 提示詞變長，冷啟動與每次的 prefill 會多一點；server 有前綴快取，影響應該小，以 live 的延遲數字為準。
- 完成宣稱只靠事實句與功能路徑，沒有新的事後檢查：Chat 仍可能用詞表沒收的說法謊稱，`claims_done` 只擋得到既有句型；以 R2 的 G1 組人工判定為準。
- `chat_agent` 讓每句「本機沒選工具的聊天句」多一次 Agent 呼叫（費用）；Agent 若誤判要動手，會在聊天後出現動作（origin=chat 已遮罩電源工具）。
- 防止睡眠只認 §2.5 的句型，其他說法（「電腦先不要睡喔」）不會執行，會走 G1 只聊天。
