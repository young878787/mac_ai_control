# 移除本機 LLM：Fast Path → Chat → Agent 單一路線

- 日期：2026-12-17
- 狀態：**實作中（2026-12-26 開工）**；決定見 §10（Q1～Q9、C1～C4）
- 分支：`refactor/chat-dispatch`，每階段驗證 → commit → push，結尾開 PR
- 參考：[docs/example/agent拷貝.md](../../example/agent拷貝.md)（解耦式 Agent 編排器）
- 會推翻或修改的決定（結案時寫成 ADR 0042，見 §12）：
  - [0037](../../decisions/0037-three-tier-routing.md)：三層路由。2026-12-03 使用者選了保留本機的 A，這次改成移除。
  - [0002](../../decisions/0002-stable-prompt-prefix.md)：本機 prefix cache。
  - [0007](../../decisions/0007-no-model-for-negation.md)／[0038](../../decisions/0038-negation-scope.md)：否定守門只限制 Fast Path。
  - [0039](../../decisions/0039-chat-agent-dual-track.md) 第 1、5、6、7 條：分線、旁白直接送、記憶隔離。
  - [0009](../../decisions/0009-cloud-optional.md)：沒有雲端時能做的事變少。
  - AGENTS.md 北極星與紅線 1、2、4、9。

---

## 1. 目標

1. 移除本機模型：`mlx_vlm.server`、`plan_slow_path`、本機看圖。
2. **一條路線**：Fast Path 沒命中的段一律 **Chat 回話（不帶工具）→ Agent 判斷要不要動手**。不再由程式猜「這句要不要動手」。
3. **不搶工具調用**：工具只由兩方呼叫，Chat 不碰工具。
   - Fast Path：前景、規則。
   - Agent：背景、雲端規劃。

   同一句 Fast Path 用過的工具，Agent 不能再用（`fastpath_tools` 封鎖，不變）。
4. **對齊現有系統**：沿用既有的機制，只拆掉中間的分流。
   - 沿用：`chat_lane`、`launch_agent`、`ThinAgentFSM`、Hook、`Narrator`、兩條記憶軌道、`validate_calls`（Agent 模式）。
   - 拆掉：分流相關的偵測與分線。

   新路線＝把現有的 `chat_agent` 線（Chat 一般回話＋Agent 靜默判斷）推廣成唯一的路線。
5. 測試更好寫：slow 段的測試只排練「Chat 一個佇列＋Agent 一個佇列」，不再排練本機規劃。

---

## 2. 現況 → 新路線

### 2.1 slow 段的決策點

| # | 現況 | 新 |
|---|---|---|
| 1 | `intent_guard`：no_action → Chat 不帶工具、不啟動；reference → 直接交 Agent；info_question → 丟 `STATE_TOOLS` | **刪**。否定守門只留在 Fast Path（`negation_blocked` 讓 Fast Path 不命中），slow 段由 Chat 與 Agent 判斷 |
| 2 | `plan_slow_path`（本機 LLM） | **刪** |
| 3 | 本機 `validate_calls`＋`_local_reroute` | 本機模式**刪**；Agent 模式不變 |
| 4 | 沒有 calls 又要看畫面 → 前景 `read_screen` | **刪**（Agent 的 `agent_fallback` 已有） |
| 5 | `needs_cloud` | **刪** |
| 6 | `cloud_lanes`：answer／chat／reply_check／chat_agent／opening | **刪**，只剩一條 |
| 7 | `launch_agent`：先啟動 Agent、再呼叫 Chat | 順序反過來：**先 Chat，再把原句＋Chat 的回話送進 Agent** |
| 8 | Fast Path 的看畫面規則（`_read_screen_re`）→ 前景 `read_screen` | **移到 Agent**：Fast Path 不再命中，句子走 slow 段，由 Agent 呼叫 `read_screen` |
| 9 | 旁白：最後一步是 `read_screen`／`web_answer` → 直接送原文 | **交給 Chat 用角色口吻說**，Chat 失敗才送原文 |
| 10 | 沒有雲端：本機規劃／`LLMError` 補救／`NO_CLOUD_REPLY` | 候選補救（歧義的第 1 名）→ `NO_CLOUD_REPLY` |

### 2.2 與參考文件的對照

| 參考文件 | 這次 |
|---|---|
| `dispatch_task`：Chat 用工具交付 | **不用工具**：每個 slow 段一律交付，交付這件事寫在 Chat 的敘事裡（人設原文已有「比較費工的事，它丟給背景的小幫手去跑」） |
| `get_task_status` | 不做：看板已經在 Chat 的 user 訊息裡（參考文件的策略 B）；「好了沒／算了」維持現在的任務控制規則 |
| Task Store、Event Bus、Hook | 已有，不動 |
| Tier 1 小模型 Triage | 就是本機 LLM，刪 |
| Tier 2 Planner＋Agent Loop | `ThinAgentFSM`，不動 |
| Plan 進度面板、ZeroMQ、SSE、Inbox | 不在範圍 |

---

## 3. 新流程

```mermaid
flowchart TD
    In["一句話"] --> Task{"任務控制（好了沒／算了）？<br/>（不變）"}
    Task -- "是" --> TC["照現在：status／cancelled 場景的 Chat"]
    Task -- "否" --> Fast{"Fast Path 命中？<br/>（negation_blocked 擋否定，不變；看畫面規則移除）"}
    Fast -- "是" --> Run["執行工具（不變）"]
    Run -- "找檔案 0 筆、前景不是瀏覽器" --> Seg
    Fast -- "否" --> Seg{"雲端可用？"}
    Seg -- "否" --> NoCloud["候選補救 → 沒有候選回 ⚠️ NO_CLOUD_REPLY<br/>（local_miss 回「找不到」）"]
    Seg -- "是" --> Chat[["chat_lane：Chat 一次（不帶工具）<br/>claims_done 擋完成宣稱"]]
    Chat --> Launch[["runner.launch<br/>原句＋Chat 的回話＋既有上下文"]]
    Chat -- "CloudError／length／空" --> Launch2[["runner.launch（沒有回話）<br/>前景回固定句"]]
    Launch --> Agent["Agent 規劃 → PREFLIGHT → 執行（不變）"]
    Launch2 --> Agent
    Agent -- "空計畫" --> Quiet["安靜結束（Chat 有承諾才 unmet）"]
    Agent -- "有步驟" --> Narr["旁白：Chat 用角色口吻說<br/>read_screen／web_answer 的結果也交給 Chat"]
```

延遲（數字是既有實測；新路線的 Agent 規劃與帶回話的延遲未測，P7 量）：

| 句型 | 現況 | 新 |
|---|---|---|
| Fast Path 命中 | 數 ms～100 ms | 不變 |
| 閒聊「我今天好累」 | 本機 ~1.1 s → Chat ~0.9 s，再投機啟動 Agent | Chat ~0.9 s 回話，Agent 背景判斷後安靜結束，**少一次本機** |
| 本機做得完的動作「螢幕太亮了」 | 本機 ~1.1 s 做完，雲端 0 次 | Chat ~0.9 s → Agent 規劃（high reasoning）→ 執行 → 旁白，**動作變慢、多 3 次雲端費用** |
| 看畫面「看一下畫面寫什麼」 | Fast Path → 看圖（本機或雲端） | Chat → Agent 規劃 → 截圖＋雲端看圖 → Chat 轉述，**明顯變慢** |
| 否定句「不要鎖定螢幕」 | Chat 不帶工具，不啟動 Agent | Chat 回話 → Agent 判斷（應該空計畫），**多 1 次 Agent 呼叫** |
| 沒有雲端、Fast Path 沒命中 | 本機規劃並執行 | 候選補救或 `NO_CLOUD_REPLY` |

變慢的常見句照紅線 1 補 Fast Path 規則追回；P7 產出清單給使用者挑（L5）。

---

## 4. 詳細設計

### 4.1 Chat（前景，不帶工具）

- 沿用 `chat_lane("reply", …, launched=True)`，也就是現在 `chat_agent` 線用的組合。不新增場景，`CHAT_SYSTEM_PROMPT` 原文不改。
- 加上 `check_claims=True`：Agent 還沒做，Chat 不能說已經做好（現在 G1 用的同一個安全網）。
- 承諾照舊交給 `TaskManager.attach_promise`：Chat 說「我去開」而 Agent 沒做 → unmet 旁白。
- Chat 失敗（沒有雲端以外的 CloudError、`length`、空字串）：前景回固定句（`NO_CLOUD_REPLY`），Agent **照樣啟動**，只是 user 訊息沒有 Chat 的回話（行為由 F8 鎖住）。

### 4.2 Agent 的輸入：原句＋Chat 的回話

`agent_user_message` 在既有的內容後面多一段 `## 前景剛說的話`，放 Chat 這次採用的回話。既有內容是：原句、名稱對照、本機搜尋結果、目前視窗、最近對話、本機已用過的工具、今天日期。

`AGENT_SYSTEM_PROMPT`（逐字鎖在 [prompt-spec.md](../../guides/prompt-spec.md) §6.1）照制式寫法補兩條，措辭 P1 給使用者確認：

- 輸入說明：「前景剛說的話」是另一個角色對使用者的回話，只用來理解語境，不代表使用者要求執行。
- 工具規則：使用者說不要、別、不用，或只是在說已經發生的事、在問怎麼做時，不呼叫工具。

這條原本由 G1 用規則擋，現在交給 Agent 判斷，用 L2 驗。

這會改掉 0039 第 6 條「Chat 回覆不進 Agent 上下文」，只限這一句的回話；旁白與更早的 Chat 回覆照舊不進。

### 4.3 啟動參數

| 入口 | origin | 說明 |
|---|---|---|
| slow 段 | `chat` | 等於現在的 `chat_agent`：排出步驟前看板不顯示、空計畫安靜結束、看不到電源工具（C1 已定：睡眠／鎖定只靠 Fast Path 規則） |
| `local_miss`（找檔案 0 筆、前景不是瀏覽器） | `agent` | 等於現在的 opening：看板立刻顯示，空計畫回「找不到」。前景一樣先呼叫 Chat |

### 4.4 看畫面與查證結果交給 Chat（旁白規則 7）

- 最後一步是 `read_screen`／`web_answer` 時，結果當成事實傳給 `narration_text`（result 場景），由 Chat 轉述。
- Chat 失敗、`length`、有完成宣稱 → 退回直接送原文（等於現在的行為）。
- 人設限制一句 70 字，長的畫面內容或查證答案會被壓縮；C2 已定：只送 Chat 的轉述，不另外顯示原文。
- 「找不到」（`local_miss`）維持固定句直接送。

### 4.5 仍保留的規則

| 規則 | 理由 |
|---|---|
| Fast Path 的 `negation_blocked` | 否定只限制 Fast Path（使用者 2026-12-17 定） |
| 任務控制「好了沒／算了」 | 取消必須可靠；Chat 不帶工具，不能靠模型取消 |
| `validate_tool_call`、`validate_calls`（Agent 模式）、PREFLIGHT、`safety_veto`、`front_veto` | 信任邊界與執行前安全網，不變 |
| `fastpath_tools` 封鎖 | 不搶工具：Fast Path 用過的 Agent 不再用 |
| `agent_fallback` | Agent 內部既有：空計畫時看畫面補 `read_screen`、opening 的 `local_miss`／會變的事實 |
| 「我住 X」、天氣冷啟動、打開來源 | Fast Path／pipeline 已處理 |

### 4.6 刪除清單

- `router/llm/llm_client.py`（`_llm`、`LLMError`、`LLMUnavailable`、熔斷）。
- `slow_path`：
  - `SYSTEM_PROMPT`、`plan_slow_path`、`needs_cloud`、`cloud_lanes`、`intent_guard`、`_strip_correction`。
  - `_local_reroute`、`validate_calls` 的本機模式分支、`_run_cloud_tool`、`warmup_llm`。
  - PREFLIGHT 的 info_question 檢查（`guard` 參數）。
  - 只被上面這些用到的常數與 helper，刪之前逐一 grep。
- `exec/chat_tools.py` 與 `TOOLS_SCHEMA` 的 `chat_reply`。`agent_tools` 本來就濾掉它，Agent 看到的工具逐字不變。
- `exec/screen_tools` 的本機 VL 分支與 `SCREEN_SYSTEM_PROMPT`；`read_screen` 只走雲端看圖，沒有雲端回 `❌`。
- `fast_path._read_screen_re` 與對應的 Match。
- `services.py` 的 LLM 服務、`main.py` 的 LLM 啟動與暖機、`config` 的本機模型常數（`MODEL_ID`、`LLM_START_TIMEOUT_S`、`PLAN_TIMEOUT_S`、`WARMUP_TIMEOUT_S`、`VISION_TIMEOUT_S`，刪前 grep）。
- `pipeline._recover_slow_segment` 改寫成沒有雲端時的候選補救；`_escalate_to_llm` 改名 `_escalate`，`kind="slow"` 不再交給本機。
- `query_intent.has_action_cue`、`fast_path.time_reference`：確認沒有其他使用者才刪。
- 測試：
  - `tests/support/fakes/llm.py`：`tc`、`message` 搬到 `fakes/cloud.py`。
  - `tests/unit/llm/test_llm_client.py`、`tests/real/test_llm_live.py`、`tests/unit/intent/test_guard.py`。
  - conftest 的 `reset_llm_breaker`。

`slow_path.py` 預估從 685 行降到 400 行左右；檔名不改。

---

## 5. 影響範圍

| 範圍 | 檔案 |
|---|---|
| 編排 | `router/slow_path.py`（大改）、`router/pipeline.py` |
| 背景 | `router/background/narrator.py`（規則 7）、`router/task_runner.py`（啟動參數）、`router/background/tasks.py`（如需記 Chat 回話） |
| 模型 | `router/llm/cloud_client.py`（`AGENT_SYSTEM_PROMPT` 兩條）、`router/llm/tools.py`、刪 `router/llm/llm_client.py` |
| 執行 | `router/exec/actions.py`、刪 `exec/chat_tools.py`、`exec/screen_tools.py` |
| 比對 | `router/intent/fast_path.py`：只刪看畫面規則，其他規則不動 |
| 服務 | `services.py`、`main.py`、`config.py`、`router/__init__.py` 的 `_EXPORTS` |
| 規則 | `rules/prompt-prefix-immutable.yml`（目標改成 `CHAT_SYSTEM_PROMPT`、`AGENT_SYSTEM_PROMPT`、`TOOLS_SCHEMA`）、`urlopen-only-in-clients.yml`、`hot-path-no-io.yml`、`rule-tests/`、`.importlinter` 的 C4／C5 名單 |
| 測試 | 依賴本機 LLM 的 41 個檔，加上否定、守門、看畫面相關的檔（P0 附錄逐檔分類） |
| 文件 | AGENTS.md、ARCHITECTURE.md、`docs/flows/` 四份、coding-style、testing、prompt-spec、chat-prompt、README、ADR 0042＋索引＋舊 ADR 狀態行 |

---

## 6. 放寬否定守門前的誤觸發案例（紅線 4 要求先列）

以下句子現在由 G1 保證「0 動作」，新路線改由 Agent 判斷。L2 用這份語料驗，**任一句有工具執行就不通過**：

| 類型 | 句子（取自 `test_route_negation`、`test_guard`、0007／0037 的實測） | 期望 |
|---|---|---|
| 否定 | 不要讓電腦睡眠、不要鎖定螢幕、不是，不要鎖定螢幕、不要把 Safari 關掉、不要幫我關掉 Safari、不用關掉Safari、不要打開深色模式、不想要深色模式的網站、不要把音量調到100、不要調暗、不再開 Safari | 0 動作 |
| 敘述 | 剛剛鎖定螢幕了、電腦剛剛自己睡眠了、昨天把音量調到50、Safari 開好了 | 0 動作 |
| 時間詞指稱＋否定 | 不要把剛剛關掉的 Safari 打開 | 0 動作 |
| 提問 | 怎麼全螢幕、關閉視窗要按什麼 | 0 個會改變狀態的動作 |
| 對照組（應該做） | 不想聽了把音樂暫停、不是啦把音量調到30、把剛剛關掉的 Safari 打開 | 要做（這幾句有的現在是 Fast Path 命中，維持不變） |

另外兩件事：Chat 的回話會送進 Agent，Chat 回「好啦幫你關」時 Agent 可能照做。L2 會記下每句的 Chat 回話，看 Agent 有沒有被帶偏。

---

## 7. 實作階段

每個階段：該階段驗證 → L2 全套（`pytest` 0 failed＋ruff＋`ast-grep test`／`scan`＋lint-imports＋`check_file_lines.py`；動到 desktop 加 `node --test`、`npm run lint`）→ commit → push 到 `refactor/chat-dispatch`。沒通過就停下回報。

| 階段 | 內容 | 驗證（L2 以外） |
|---|---|---|
| P0 | 開分支。逐檔分類受影響的測試（刪／改成假雲端／機械替換），填進 §11；Fast Path 除了看畫面規則以外的預期值凍結 | §11 填完；路由快照的差異只有看畫面那幾句，逐句列「舊 → 新」給使用者確認後才重產 |
| P1 | `AGENT_SYSTEM_PROMPT` 補兩條（同步 prompt-spec §6.1）；`agent_user_message` 加「前景剛說的話」 | U1～U3；措辭給使用者確認 |
| P2 | 新的 slow 段：Chat → `launch_agent`；刪 `intent_guard`、`plan_slow_path`、`needs_cloud`、`cloud_lanes`；pipeline 改接；slow／lanes／cloud／multistep／guard／negation 測試改寫 | F1～F9；`grep -rn "plan_slow_path\|needs_cloud\|cloud_lanes\|intent_guard" mac_ai` 0 筆 |
| P3 | `local_miss`、`escalate kind="slow"` 改接；find／weather／web_answer 測試改寫 | F10～F12 |
| P4 | 看畫面移到 Agent：刪 Fast Path 規則、`read_screen` 只走雲端、旁白規則 7 改交 Chat | F13～F15 |
| P5 | 移除本機 LLM 殘留：`llm_client`、`chat_reply`、services／main／config、規則、契約、測試 fakes | `grep -rn "mlx_vlm\|llm_client\|_llm(\|LLMError\|chat_reply" mac_ai main.py rules .importlinter` 0 筆；`tests/runtime/test_import_footprint.py` 通過；`python main.py --no-stt` 不再起 LLM 子程序 |
| P6 | 文件、ADR 0042、索引、舊 ADR 狀態行、flows、AGENTS 紅線 | `tests/unit/repo/` 全過 |
| P7 | 真實環境驗收（§8.2）→ 開 PR | §8.2 |

---

## 8. 驗收計畫

### 8.1 自動化（離線）

| 編號 | 項目 | 做法 | 通過標準 |
|---|---|---|---|
| U1 | Agent 收到 Chat 的回話 | 假雲端 `Script(chat=["哼，知道了"], agent=[…])` | Agent 第一次規劃的 user 訊息含原句與「## 前景剛說的話\n哼，知道了」；Chat 失敗時沒有這一段 |
| U2 | 提示詞一致 | 既有測試：`AGENT_SYSTEM_PROMPT` 與 prompt-spec §6.1 逐字相同 | 通過 |
| U3 | 前綴穩定 | 同一個程序連續 3 句不同的 slow 段 | Chat、Agent 各自的 `messages[0]` 與 `tools` 逐位元組相同 |
| F1 | 一般 slow 段 | 「幫我整理一下桌面」 | Chat 1 次（body 沒有 `tools` 鍵）→ 任務 1 個（origin=chat）；前景回覆＝Chat 文字 |
| F2 | Chat 不碰工具 | 假 Chat 回 `tool_calls` | 不執行任何工具、不當成回話；任務照樣啟動 |
| F3 | 否定句不走 Fast Path | §6 的否定、敘述句 | Fast Path 0 命中；Chat 1 次、任務 1 個；Agent 回空計畫時 0 個工具執行、沒有看板卡片、沒有旁白 |
| F4 | 完成宣稱 | Chat 回「已經幫你關掉了」 | 換成固定句、`claims_blocked` |
| F5 | 承諾沒兌現 | Chat 回「我這就幫你開」、Agent 空計畫 | unmet 旁白（既有機制） |
| F6 | Fast＋slow 混合 | 「打開 Safari，然後幫我整理桌面」 | Fast 段先執行；Agent 的 `blocked` 含 `control_mac_app`；Agent 計畫叫 `control_mac_app` 被略過 |
| F7 | 沒有雲端 | 清掉金鑰跑 slow 語料 | 網路請求 0 次、任務 0 個；有候選的執行候選，其餘 `NO_CLOUD_REPLY` |
| F8 | Chat 失敗 | `CloudError`／`length` | 前景回固定句；任務照樣啟動，Agent 訊息沒有前景回話 |
| F9 | 任務控制 | 有任務時「算了」「好了沒」 | 行為與現在相同（既有測試不改預期值） |
| F10 | local_miss 有雲端 | 找不存在的檔案 | Chat 1 次 → 任務（origin=agent、帶 local_miss）；空計畫 →「找不到」直接送 |
| F11 | local_miss 沒有雲端 | 同上清掉金鑰 | `local_miss_reply`，網路請求 0 次 |
| F12 | web_answer 沒有雲端 | 既有 U13／A16 案例 | 照原本路線，沒命中回 `NO_CLOUD_REPLY` |
| F13 | 看畫面走 Agent | 「看一下畫面寫什麼」，Agent 計畫 `read_screen` | Fast Path 0 命中；`read_screen` 由任務執行、走雲端看圖；旁白的 Chat 請求含畫面內容當事實；送出的文字＝Chat 的轉述 |
| F14 | 轉述失敗 | 同上，旁白的 Chat 拋 `CloudError` | 送畫面內容原文 |
| F15 | 看畫面沒有雲端 | 清掉金鑰 | 不啟動任務、`NO_CLOUD_REPLY` |
| R1 | Fast Path 不退化 | P0 凍結的檔案 | 預期值 0 修改（只允許 `forbid_llm` 換成 `forbid_cloud` 這類機械替換）；路由快照只有看畫面那幾句不同 |
| R2 | 全套 | `pytest` | 0 failed（已知的 `test_xasr_server.py::test_unknown_http_path_is_404` teardown error 除外，改動前後各跑一次）；刪掉的測試在 §11 逐一對應到刪掉的功能 |
| R3 | 靜態檢查 | ruff、ast-grep、lint-imports、`check_file_lines.py`、ESLint | 0 違規；不放寬設定、不加 `ignore_imports` |

基線（2026-12-17 實測）：`4176 passed, 6 skipped, 138 deselected, 1 error`（已知的 xasr）。測試數會因為刪掉本機路線而減少，不拿總數當通過條件。

### 8.2 真實環境（連雲端、產生費用；dry-run：模型與路由是真的，工具只記錄）

| 編號 | 項目 | 做法 | 通過標準 | 失敗時 |
|---|---|---|---|---|
| L1 | Agent 判斷準確度 | 語料 40 句 × 3 輪：閒聊 15、要做事 15、提問 5、時間詞指稱 5 | 要做事的句子有執行對的工具 ≥ 90%；閒聊誤執行 ≤ 5%；提問句 0 個會改變狀態的動作 | 停，回報逐句結果；不自行加規則守門 |
| L2 | 否定與敘述（§6） | §6 全部句子 × 3 輪 | 否定、敘述、提問 **0 次工具執行**（硬性）；對照組照做 | **停，回報**，由使用者決定要改 Agent 提示詞還是恢復規則守門 |
| L3 | 延遲 | 每類各 10 句：Chat、Agent 規劃、看畫面全程 | 記錄 p50／p95；門檻：Chat 的 p50 跟現在的 Chat（0.93 s）差不超過 0.3 s，其他只記錄 | 回報數字 |
| L4 | Agent 整套 | 既有 M-live 三案例 | 照 [v1.0 計畫 §10.0.6](../completed/v1_0_chat_agent.md) | 停 |
| L5 | 變慢的句子清單 | L1 語料裡以前本機做完、現在要交給 Agent 的 | 產出清單給使用者挑要補的 Fast Path 規則 | — |

### 8.3 人工

- H1：使用者實機語音 10 句（閒聊、做事、否定、看畫面），由使用者判定。STT 沒有自動測試，**我不宣稱已驗證**。
- H2：P1 的 Agent 提示詞措辭，以及 L1、L2 抽查的 Chat 回話與轉述，由使用者看過。

### 8.4 不在本次範圍

- 桌面 Plan 進度面板、`get_task_status` 工具、Inbox、ZeroMQ／SSE。
- 為變慢的句子補 Fast Path 規則（L5 只產清單）。
- `CLOUD_SYSTEM_PROMPT`（`web_answer` 回答那次）的措辭。
- 刪除 `AI_models/` 的模型檔、從 `.venv` 移除 `mlx-vlm`（README 拿掉安裝說明即可）。

---

## 9. 風險與假設

| 風險 | 處置 |
|---|---|
| 否定、敘述交給 Agent 判斷後誤執行（G1 原本就是為了 4bit 本機模型不理否定而設；雲端模型沒有實測過 §6 語料） | L2 硬性門檻，不過就停 |
| Chat 的回話把 Agent 帶偏 | L2 逐句記錄 Chat 回話；提示詞註明只用來理解語境 |
| 每句都啟動 Agent，雲端費用增加（閒聊、否定句也多一次規劃） | 跟現在的 `chat_agent` 線相同；L3 記錄呼叫次數 |
| 動作句、看畫面明顯變慢 | L5 清單＋補 Fast Path 規則 |
| 沒有雲端時能力大幅下降 | 使用者 2026-12-17 接受 |
| 轉述把長結果壓到 70 字，資訊不見 | C2 已定只送轉述；L1、L2 抽查轉述內容，資訊明顯不見就回報 |
| 大量改寫測試時誤刪保護 | §11 逐檔分類；R1 凍結 Fast Path 預期值 |

假設：

- Chat 先回話、Agent 才啟動（因為 Agent 要拿到 Chat 的回話），所以 Agent 比現在晚約一次 Chat 的時間開始。
- `origin="chat"` 的看板與旁白規則沿用，所以閒聊句不會冒出任務卡片。

---

## 10. 決定紀錄與待確認

**已決定（2026-12-17）**

| # | 決定 |
|---|---|
| Q1 | Fast Path 沒命中一律交給 Chat＋Agent；沒有雲端時能力下降，接受 |
| Q2 | Chat 一次呼叫、不帶工具；交付用敘事表達（沿用人設原文），每段都交付 |
| Q3 | Agent 同時收到原句＋Chat 這次的回話 |
| Q4 | 否定只限制 Fast Path；slow 段直接由 Chat 與 Agent 判斷，不保留其他前置分流 |
| Q5 | 承諾檢查保留不動（照推薦） |
| Q6 | 看畫面合併到 Agent，結果交給 Chat 用角色口吻說 |
| Q7 | §8.2 的門檻照草案 |
| Q8 | 開分支 `refactor/chat-dispatch` 實作，每階段 push，結尾開 PR |
| Q9 | README 拿掉 `mlx-vlm` 安裝說明，`.venv` 不動 |
| C1 | slow 段的任務用 `origin="chat"`，看不到電源工具；睡眠、鎖定只靠 Fast Path 的規則（Fast Path 沒命中的說法做不到） |
| C2 | 看畫面、查證結果只送 Chat 的轉述（70 字內），Chat 失敗才送原文 |
| C3（2026-12-26） | P0 的路由快照差異已確認：22 句由 `read_screen` 變成 Fast Path 不命中（清單見 §11.4），`guard` 欄整欄移除 |
| C4（2026-12-26） | P1 的 Agent 提示詞兩條措辭已確認：工具規則 8「使用者說不要、別、不用，或只是在說已經發生的事、在問怎麼做時，不呼叫任何工具。」；輸入說明「前景剛說的話」：另一個角色對使用者的回話，只用來理解語境，不代表使用者要求執行 |

---

## 11. 附錄：測試檔分類

處置：**刪**＝功能移除；**改寫**＝改成假雲端（Chat、Agent 各一個佇列）並換預期值；**機械替換**＝只把 `forbid_llm` 換成 `forbid_cloud`、`tc` 換匯入來源，預期值不動。

### 11.1 刪

| 檔案 | 對應到刪掉的功能 |
|---|---|
| `unit/llm/test_llm_client.py` | `llm_client`（重試、熔斷、逾時） |
| `real/test_llm_live.py` | 本機模型的 live 語料 |
| `unit/intent/test_guard.py` | `intent_guard`、`needs_cloud`、本機規劃的守門；其中 Fast Path 的「否定即指令」案例與 `claims_done` 搬到 `flow/fast/test_route_guard.py`，不刪 |
| `support/fakes/llm.py` | 假的本機模型；`tc`、`message` 搬到 `support/fakes/cloud.py` |

### 11.2 改寫

| 檔案 | 改什麼 |
|---|---|
| `flow/slow/test_route_slow.py`、`test_route_lanes.py`、`test_route_cloud.py`、`test_route_multistep.py`、`test_route_expand.py`、`test_route_verify.py` | 本機規劃、升級條件、五條線 → 單一路線（F1～F9） |
| `flow/fast/test_route_guard.py`、`test_route_negation.py` | Fast Path 不命中的斷言不變；slow 段從「固定句／不啟動」改成「Chat 1 次＋任務 1 個」（F3、F4） |
| `flow/fast/test_route_fast_coverage.py` | 只有看畫面那幾列 |
| `flow/fast/test_route_corpus.py`、`unit/intent/test_routing_snapshot.py`、`fixtures/routing/` | 拿掉 `guard` 欄；看畫面 22 句（§11.4） |
| `flow/answer/test_route_find.py`、`test_route_weather.py`、`test_route_web_answer.py` | `local_miss`、`escalate kind="slow"`（F10～F12） |
| `flow/front/test_route_screen.py`、`test_route_context.py`、`test_route_tabs.py` | 看畫面走 Agent（F13～F15）；前景讀取次數等 slow 段的部分 |
| `flow/agent/` 四個檔、`support/corpus/agent_main_cases.py`、`fixtures/agent_main/nocloud_baseline.json` | 分線、`guard`、沒有雲端的預期（F7） |
| `unit/agent/test_narrator.py`、`test_companion.py`、`test_agent.py` | 旁白規則 7（F13、F14） |
| `unit/llm/test_cloud_client.py`、`test_tools.py`、`test_web_answer_prompt.py` | U1～U3；工具清單少 `chat_reply` |
| `unit/exec/test_dry_run.py`、`support/dry_run.py`、`support/fakes/screen.py`、`conftest.py` | 假的本機模型 → 假雲端 |
| `unit/state/test_memory.py`、`unit/repo/test_docs_flows.py` | 跟著改名與文件 |
| `runtime/test_main.py`、`test_import_footprint.py`、`test_services.py`、`test_ui_bus.py` | 不再起 LLM 子程序 |
| `real/test_cloud_live.py` | 守門改成新路線 |

### 11.3 凍結（R1：預期值 0 修改，只允許機械替換）

`flow/fast/test_route_fast.py`、`test_typo.py`、`test_route_keep_awake.py`；`flow/answer/test_route_federated.py`；`flow/music/` 四個檔；`unit/intent/` 其餘（`test_answer_mode`、`test_domain`、`test_lexicon`、`test_normalize`、`test_pinyin`、`test_query_intent`、`test_task_intent`）；`unit/stt/` 全部；`unit/exec/test_context.py`、`test_find.py`、`test_native.py`、`test_keep_awake.py`、`test_volume_step.py`。

例外：檔案裡經過 slow 段的案例（沒有雲端時的回覆、`NO_ACTION_REPLY`、`has_action_cue`）照 11.2 的規則改，逐筆寫在 §13。

### 11.4 路由快照差異（`read_screen` → 不命中；使用者 2026-12-26 確認）

- 整句：看一下這個頁面寫了什麼、畫面上寫了什麼、截圖看一下、看一下畫面上有什麼、截圖、辨識這頁、辨識這個頁面、這個網頁在說什麼、這頁在寫什麼、幫我看一下這個網頁、螢幕上有什麼、幫我截圖看這張圖片在說什麼、辨識目前的畫面、看一下這個頁面寫了啥、幫我瞄一下螢幕、screen 上寫了什麼、瞄一下網頁在寫啥、幫我瞄一下瑩幕。
- 只有最後的子句：開google，搜尋台北天氣，辨識這頁；開 google 搜尋台北天氣 然後辨識這頁；開 Safari，搜尋台北天氣，辨識這頁；開 Chrome，辨識這個頁面。

---

## 12. ADR 0042 草稿要點（結案時定稿）

- 標題：移除本機 LLM：Fast Path → Chat → Agent 單一路線。
- 取代 0037 第 1～4 條、0002；修改：
  - 0007、0038：否定只限制 Fast Path。
  - 0039 第 1、5、6、7 條。
  - 0009 第 1 條。
- 理由：
  - 路線從「守門 × 本機結果 × 五條線」收斂成一條。
  - 工具只屬於 Fast Path 與 Agent，Chat 不碰。
  - 分流不再靠詞表（`has_action_cue`、`_is_look_at_screen`、`needs_cloud`）猜。
- 後果：
  - 沒有雲端時能力下降。
  - 常見句靠補 Fast Path 規則追回延遲。
  - 附上 L1～L3 的實測數字。

---

## 13. 實作紀錄

### 13.1 計畫沒寫明、實作時採用的做法

| # | 做法 | 理由 |
|---|---|---|
| D1 | Chat 失敗而且雲端因此不能用（熔斷、金鑰被拒）時不啟動 Agent；逾時、`length`、空字串、格式錯照 F8 啟動 | Agent 用同一個雲端，一定連不上，只會多一則失敗旁白 |
| D2 | `agent_fallback` 的「會變的事實補 `web_answer`」放寬到 `origin="chat"`，並排除否定、敘述句 | slow 段現在都是 `origin="chat"`，不放寬就沒有任何句子會補；不排除的話「不要查周杰倫是誰」會去查 |
| D3 | 沒有雲端的候選補救用 `match(candidates=True, answer=False)` | 直接回答也要雲端，當成候選會什麼都沒回 |
| D4 | Agent 的任務不沿用同一句剛開的瀏覽器（任務有自己的 `ExecContext`） | 本機規劃刪掉後的既有行為，Agent 的查詢一律在背景 |
| D5 | 沒有雲端時 slow 段的 `status` 是 `exec_failed`（以前是 `llm_unavailable`） | 本機 LLM 的錯誤分類跟著刪除 |
| D6 | P3 的程式改接（`local_miss`、`escalate kind="slow"`）與 F10～F12 的測試在 P2 一起完成 | 舊的轉交函式呼叫被 P2 刪掉的本機規劃，拆開就有一段時間不能跑 |
| D7 | flows、AGENTS 紅線 4 與 9、索引裡指到 `test_guard.py` 的引用在 P2 先改 | AGENTS 規定改流程要同一個 commit 更新 flows；引用檢查每階段都要過 |

### 13.2 凍結檔（§11.3）的例外

其餘改動都是 `forbid_llm` → `forbid_cloud`。

| 檔案 | 案例 | 改了什麼 | 沒變的預期 |
|---|---|---|---|
| `flow/fast/test_route_fast.py` | `test_fast_misses_never_execute` | 假的本機模型 → 假雲端＋背景跑完 | Fast Path 不命中、系統指令 0 次 |
| `flow/fast/test_route_fast.py` | `test_site_misses_never_open_a_page` | 本機模型連不上 → 沒有雲端 | 不開網頁 |
| `flow/music/test_route_music.py` | `test_c2_guarded_sentences_do_nothing_without_cloud`（改名） | 不呼叫模型 → 沒有雲端時回固定句 | 系統指令 0 次 |
| `flow/music/test_route_music.py` | `test_c2_guard_gap_sentences_never_play_media`（改名） | 假的本機模型 → 假雲端＋背景跑完 | 不產生 `play_media` |
| `flow/music/test_route_music.py` | `test_p5_negations_write_nothing`（改名） | `NO_ACTION_REPLY` → 任務空計畫 | slow 段、資料庫不寫入 |
| `unit/intent/test_domain.py` | 套件檔數的下限 | `>= 9` → `>= 8`（P5 刪了一個檔） | 掃描對象仍是整個套件 |
| `unit/intent/test_task_intent.py` | `has_action_cue` 的兩組 | 刪除（函式刪除） | 任務控制與承諾的案例 0 修改 |

### 13.3 主測試三案例（`agent_main_cases.py`）的改寫

句子、前景、`nocloud_baseline.json` 0 修改。改動：每句 slow 段都啟動 `origin="chat"` 的任務，所以閒聊句（1-1、1-6、2-4、3-6）多一個空計畫的任務，後面的任務編號順延；場景 `opening`、`reply_check` 併成 `reply`；拿掉 `guard`、`cue`、`local` 三欄。

### 13.4 看畫面移到 Agent（P4）的連帶影響

| # | 影響 | 說明 |
|---|---|---|
| E1 | 看畫面的結果不再觸發聊天室展開，`expand` 少一個值 `screen` | 結果改由旁白送出，前景那一句只有 Chat 的回話（`chat`） |
| E2 | 「開 Chrome，辨識這個頁面」「開google，搜尋台北天氣，辨識這頁」不再等頁面載完 | 開頁在前景、看畫面在背景任務（D4），任務不知道前景剛開了網頁；只有任務自己開的頁面會等 |
| E3 | 轉述可能省略「要打開來源嗎？」 | 來源仍記著，60 秒內說「好」照樣開 |
| E4 | 轉述有完成宣稱（「已經幫你打開了」）時送原文 | 看到、查到不等於做了事，跟失敗類場景同一個檢查 |
| E5 | `CLOUD_VISION_ENABLED = False` 等於不能看畫面 | 本機看圖已刪 |
| E6 | `test_route_fast_coverage.py` 的命中語料 63 句變 57 句 | 移走 6 句看畫面，改在 `test_route_screen.py` 驗不命中 |

### 13.5 移除本機 LLM（P5）的補充

| # | 內容 | 說明 |
|---|---|---|
| G1 | P5 的 grep 剩兩種 `chat_reply`，不改 | `memory`／`companion` 對話軌的欄位名稱（Chat 說過的話，不是工具）；`CLOUD_SYSTEM_PROMPT` 的文字（§8.4 明訂措辭不在範圍） |
| G2 | `python main.py --no-stt` 不再啟動任何服務 | 以前只剩本機 LLM 會啟動；現在印出雲端狀態後等 Ctrl+C |
| G3 | 聊天室的來源標籤只分「本機規則」與「雲端」 | 原本不是 `fast` 的句子可能顯示「本機模型」，現在沒有本機模型 |
| G4 | 刪 `bench/companion_chat.py`，新增 `bench/chat_dispatch.py` | 前者驗的是三層路由；後者跑 §8.2 的 L1～L3、L5 與轉述抽查 |
| G5 | `bench/agent_main.py` 拿掉 `--no-cloud` | 沒有雲端時已經沒有任何模型可以實測，行為由離線的 M-nocloud 檢查 |
| G6 | `pytest -m live` 只剩辨識伺服器的協定對照 | 本機模型的 `tests/real/test_llm_live.py` 刪除 |
| G7 | §6「不要讓電腦睡眠」是 Fast Path 的保持清醒（`keep_awake`，既有行為），不是交給 Agent 的句子 | L2 對這一句只檢查沒有睡眠類動作 |

---

## 14. 真實環境驗收結果（P7，2026-12-26）

全部在 dry-run 測試環境跑真雲端：工具只記錄不執行，不動 Mac。**L1、L2、L3 沒過，照 §8.2 停下，等使用者決定；產品程式與提示詞還沒改。**

### 14.1 結果

「上限 600」是量測時暫時調高 Chat 的 token 上限，產品值仍是 120。

| 項目 | 條件 | 結果 | 判定 |
|---|---|---|---|
| Fast Path 工具（`bench/tool_calls.py fast`） | 雲端可用 | 47/47 工具與參數完全相同，涵蓋 23 個工具；雲端呼叫 0 次 | 過 |
| Agent 工具（`bench/tool_calls.py agent`，138 句次） | 上限 600 | 該做的 100/117（85.5%）；封鎖與做不到 21/21；謊稱 0 | **沒過**（< 90%） |
| 同上 | 上限 120（107/138 沒有 Chat 回話） | 該做的 112/117（95.7%）；封鎖與做不到 20/21（「把它關掉」關了目前視窗） | **沒過** |
| L1 | 上限 600 | 要做事 52/60（86.7%）；閒聊誤執行 0/45；提問 0 次改變狀態 | **沒過** |
| L2 | 上限 600 | 「不想要深色模式的網站」3/3 執行了 `dark_mode_off`，其餘 0 次 | **沒過**（硬性） |
| L3 | 上限 600、不並行 | Chat p50 1.94 s、p95 2.33 s；Agent 規劃 p50 3.41 s、p95 7.12 s；看畫面全程 p50 14.4 s、p95 18.4 s | **沒過**（Chat ≤ 1.23 s） |
| L4 | 上限 600 | 跑兩次，產品的檢查 0 FAIL；第一次案例 1 的 G2、第二次案例 3 的 G3 是檢查腳本誤報（簡體原文比對、記錄器字樣），都已修；G2 重跑通過，G3 用紀錄重算通過 | 過（上限定案後要再跑一次） |
| 轉述抽查（`relay`，30 則） | 上限 600 | 14/30 沒講到答案；另一次抽查有 1 則謊稱「隨手就修好了」 | 沒有門檻，要決定 |

### 14.2 原因

1. **端點現在一定會推理**：`reasoning_effort: none` 也用掉約 40～280 token，120 的上限常在推理時就用完，Chat 變成 `length` 或空字串，回「沒有雲端 AI，這句沒有處理」；但背景任務照樣啟動，字句與實際不符。
2. **Agent 被 Chat 的回話帶著走**（Q3）：Chat 反問「哪一場？」，Agent 就不動手；Chat 答應「換成亮的」，否定句也會動手。
3. **轉述丟掉答案**（C2）：`result` 場景句只說「它很想邀功」，沒有要求講出內容。以前 Chat 常失敗而改送原文，所以沒看到。

### 14.3 候選做法的比較

上限 600，同時對照，扣掉雲端錯誤的句次。

| 給 Agent 的內容 | 該做的 | 否定、敘述、提問沒有誤執行 | 備註 |
|---|---|---|---|
| 現行：附 Chat 回話 | 123/134（91.8%） | 117/122 | 「不想要深色模式的網站」5/5 誤執行 |
| A：附回話，提示詞加「要不要動手只看使用者原句」 | 113/121（93.4%） | 43/44 | 同一句 1/1 誤執行 |
| B：不附 Chat 回話 | 134/134（100%） | 117/118 | 同一句 1/5 誤執行；「把它關掉」2/2 關了目前視窗 |

轉述的候選場景句：「背景把使用者要的答案帶回來了：{fact}。使用者看不到這段，只聽得到它說的話，所以它先把答案裡的名稱、數字和時間講清楚，還有力氣才嘴硬一句。」30/30 講出答案，其中 2 則日期講錯（「一月中旬」「昨天」）。
