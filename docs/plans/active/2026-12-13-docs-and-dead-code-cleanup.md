# 文件與流程圖統一、死碼與過時路線盤點清理

- 日期：2026-12-13
- 狀態：**實作中**：決定全部確認（2026-12-13，含 Q7：看圖一起統一）。P1 已完成（a5640b5）；使用者 2026-12-13 再要求「統一收斂現有文件，不動程式」，做 P1b（§4）；P2～P5 待使用者指示
- 分支：`feat/v1-chat-agent`（使用者 2026-12-13 指定：繼續在這條分支整理）
- 範圍：
  - 文件：`ARCHITECTURE.md`、`README.md`、`docs/flows/`、`docs/guides/`。
  - 程式：`mac_ai/` 的死碼與過時路線。
  - 行為變更只有 P3：長尾回答的口吻改成傲嬌中二角色。
- 會修改的決定：[0009](../../decisions/0009-cloud-optional.md) 第 4 條（雲端人格「可愛、熱情、簡潔」與 `CLOUD_SYSTEM_PROMPT`）。新增 ADR 0040，在 0009 的狀態行補註「被 0040 修改」，同一個 commit 更新索引與 coding-style（AGENTS「修改或推翻決定」的流程，0031）。

## 1. 盤點方法（2026-12-13 在 709651b 上實際執行）

| 檢查 | 做法 | 結果摘要 |
|---|---|---|
| 死碼 | 兩種工具：<br/>1. `uvx vulture@2.14 mac_ai main.py scripts --min-confidence 60`<br/>2. 自寫腳本：統計每個 `mac_ai/` 頂層名稱在產品程式與在測試／bench 的引用次數 | 產品程式沒用到、只有測試用的 6 個；寫了卻從來不讀的屬性 4 個（§3） |
| 文件識別字 | 自寫腳本：文件反引號裡像程式識別字的詞，在程式、測試、設定裡找不到的 | 9 個過時名稱（§2.2） |
| bench／scripts 對 API | 自寫腳本：檢查 `from mac_ai… import` 與 `模組.屬性` 是否存在 | 全部存在（唯一命中是 `yt` 別名誤報） |
| 桌面 JS | 每個 `export` 在非測試檔裡有沒有被引用 | 沒有未用的 export |
| fixture | 每個 `tests/fixtures` 檔名有沒有被引用 | YouTube fixture 由 `index.json` 動態載入，不是死檔 |
| 基線 | `pytest` | 4170 passed、6 skipped、138 deselected、1 error（已知的 `test_xasr_server.py::test_unknown_http_path_is_404` teardown 逾時），42 秒 |

## 2. 文件：問題與統一方案

### 2.1 同一件事寫在多處（漂移的根源）

| 主題 | 現在寫在 | 統一後的唯一來源 | 其他地方改成 |
|---|---|---|---|
| 模組職責 | 三處：<br/>• `ARCHITECTURE.md` 模組表<br/>• `README.md`「專案結構」逐檔列<br/>• `module-deps.md` 依賴表 | `ARCHITECTURE.md`（職責）、`module-deps.md`（依賴） | README 只留目錄層級，連到 ARCHITECTURE。README 現在漏列：`agent`、`tasks`、`task_runner`、`narrator`、`companion`、`emotion_va`、`stt/smart_turn`，以及 bench 的 `agent_main`、`chat_prompt`、`companion_chat` |
| 流程（順序、退回鏈、守門） | `docs/flows/`；`coding-style.md` 的快 5、快 12、準 15、準 19、準 21、準 22 又用文字重講一遍 | `docs/flows/` | coding-style 只留「必須／不得」的規則句，流程描述改成連到 flows 章節 |
| 指令與測試 | `testing.md`、`AGENTS.md`、`README.md`「測試」 | `testing.md` | 這次只修過時內容 |

### 2.2 過時內容（全部實際核對過）

| # | 位置 | 現在寫的 | 現況 |
|---|---|---|---|
| D1 | [coding-style.md:11](../../guides/coding-style.md#L11) 快 5 | Slow 步驟有雲端時升級（工具不受封鎖），雲端也失敗才走 `_recover_slow_segment` | 0037 起本機先規劃。`_recover_slow_segment` 只在本機 `LLMError` 而且雲端沒處理時才走；雲端有工具封鎖 |
| D2 | [coding-style.md:18](../../guides/coding-style.md#L18) 快 12 | `slow_path._execute_cloud` | 不存在；入口是 `execute_slow_path_llm` → `cloud_lanes` |
| D3 | [coding-style.md:21](../../guides/coding-style.md#L21) 準 15 | 雲端的文字回覆在「工具全部通過且成功」時才採用 | 0039 起前景 Chat 不帶工具；完成與否由 Hook 決定，`claims_done`／`promised_tools` 擋謊稱 |
| D4 | [coding-style.md:56](../../guides/coding-style.md#L56) 準 19 | 驗證用 `CLOUD_SCHEMAS` | 不存在；是 `cloud_client.agent_schemas`，順序以 slow-path K 章為準 |
| D5 | [coding-style.md:59-60](../../guides/coding-style.md#L59-L60) 準 21 | `fast_path.answer_mode` 決定、窄規則 `_r_weather` | 規則在 `query_intent.answer_mode_of` 與 `query_intent._weather`；沒有 `_r_weather` |
| D6 | [coding-style.md:67](../../guides/coding-style.md#L67) 準 22 | 雲端只回文字、而原句是會變的事實時，改執行 `web_answer` | 改由兩處負責：`cloud_lanes` 的 answer 線，以及 `agent_fallback` 補 `web_answer` |
| D7 | [coding-style.md:81](../../guides/coding-style.md#L81) 常見修改「調雲端提示詞」 | 只動 `CLOUD_SYSTEM_PROMPT` | 背景規劃用 `AGENT_SYSTEM_PROMPT`（bench `agent_main.py`）；角色口吻用 `CHAT_SYSTEM_PROMPT`（bench `chat_prompt.py`，`web_answer.py` 也受影響） |
| D8 | [testing.md:31](../../guides/testing.md#L31)、[:213](../../guides/testing.md#L213) | 基線是 2026-11-27 的 3412 passed；寫「5 個 skipped」 | 2026-12-13 是 4170 passed、6 skipped。第 6 個 skip 的原因實作時查清楚再寫 |
| D9 | [testing.md:57](../../guides/testing.md#L57) | `answer_mode()`、`_r_weather`、`slow_path.execute_chat_only` | 改成現行名稱：`answer_mode_of`、`query_intent._weather`、`slow_path.chat_lane` |
| D10 | main-flow.md E 章 | 工具名寫 `web_search` | 是 `web_search_or_open_url` |
| D11 | main-flow.md E 章 | `chat.js` | 視窗在 `desktop/main/windows/chat-window.js`；紀錄在 `renderer/chat/chat-app.js`、`domain/chat-log.js` |
| D12 | main-flow.md G 章的圖 | 節點寫「`_r_weather` 命中」 | 是 `classify_query` 判成天氣（`query_intent._weather`） |
| D13 | main-flow.md 總覽圖 | Slow 直接連到 `run_tool` | 0039 起 Slow 也可能 `launch_agent` 交給背景任務；總覽圖補這條邊，以及否定守門的分支 |
| D14 | slow-path.md D 章 | 「見 `task_runner` 與計畫 §3～§5」 | 改連 agent-tasks.md 的 L、M 章 |
| D15 | [ARCHITECTURE.md:66](../../../ARCHITECTURE.md#L66) `cloud_client` 列 | 「XML 提示詞 `CLOUD_SYSTEM_PROMPT`」 | 改成三個提示詞（`AGENT_SYSTEM_PROMPT`、`CHAT_SYSTEM_PROMPT`、`CLOUD_VISION_SYSTEM_PROMPT`），加上 `agent_tools`／`agent_schemas` |
| D16 | [README.md:280-285](../../../README.md#L280-L285) 長尾回答表 | 「其他問句：雲端決定要不要上網查」 | 改成 0039 的說法：本機判斷不了才升級；會變的事實走 answer 線，其他交給背景 Agent |
| D17 | [prompt-spec.md:12](../../guides/prompt-spec.md#L12)、[testing.md:95](../../guides/testing.md#L95) | 提示詞表有 `CLOUD_SYSTEM_PROMPT`；R4 寫「不動 `CLOUD_SYSTEM_PROMPT`」 | P3 刪掉後同步 |

### 2.3 新增流程圖（Q3 已同意）

main-flow 新增 **N. 桌面端事件流**：一張 `sequenceDiagram`，畫 `ui_bus` ↔ `desktop/main/bus.js` → IPC → 角色視窗與聊天室，涵蓋三種事件：
- `result`（含 expand、`showInactive`）
- `task`
- `narration`

同步更新 flows/README 的檔案表，「下一個可用字母」改成 **O**。

## 3. 程式：盤點結果與處理

### 3.1 刪除（沒有任何地方讀）

| # | 位置 | 說明 |
|---|---|---|
| C1 | [native.py:125](../../../mac_ai/router/macos/native.py#L125) `trusted()` | 產品程式沒有呼叫，連同 [dry_run.py:35](../../../tests/support/dry_run.py#L35) 替身表裡那一筆一起刪 |
| C2 | [agent.py:180](../../../mac_ai/router/background/agent.py#L180)、[:217](../../../mac_ai/router/background/agent.py#L217) `ThinAgentFSM.plans` | 只寫不讀 |
| C3 | [catalog.py:49](../../../mac_ai/router/intent/catalog.py#L49)、[:54](../../../mac_ai/router/intent/catalog.py#L54) `AppCatalog.scans` | 只寫不讀 |
| C4 | [youtube_client.py:91](../../../mac_ai/router/web/youtube_client.py#L91)、[:414](../../../mac_ai/router/web/youtube_client.py#L414) `SearchResult.elapsed_s` | 只寫不讀 |
| C5 | [agent.py:19](../../../mac_ai/router/background/agent.py#L19) `ToolSpec.readonly` | 來由：v1.0 計畫 §2.1 的登記表規格寫了 `{readonly, resources, display_ok, …}`，但實作沒有接上。<br/>現況：設成 True 的只有 `read_screen`、`web_answer`，和 `yield_to_replan` 完全重疊；「會改變狀態」的判斷一直用 `slow_path.STATE_TOOLS`（等於它的反面）。<br/>處理：刪欄位，11 個 `ToolSpec(...)` 去掉第一個參數 |
| C10 | `bench/agent_probe.py` | v1.0 R0 的一次性量測（使用者 2026-12-13 定：刪） |

### 3.2 保留

| # | 位置 | 理由 |
|---|---|---|
| C6 | `fast_path.answer_mode()` | 規則的測試入口（`test_answer_mode.py`、路由快照），ADR 0021／0022 有寫；只修文件 D5、D9 |
| C7 | `music_prefs.video_score()` | 測試可讀性 |
| C9 | `cloud_client.CLOUD_TOOLS`／`cloud_tools(web)`／`WEB_ANSWER_TOOL` | 是 `agent_tools` 的中間產物；只在 ARCHITECTURE 寫清楚用途 |
| C11 | `docs/example/` | 使用者 2026-12-13 定：不刪 |
| C12 | 桌面 `PROCEDURAL` 舊做法分支 | 約 15 行、有測試，是回退手段 |
| C14 | `sources.SourceStore`／`weather_followup.FollowupStore` | 結構相同，但合併要新模組，收益小 |
| — | `config.reset_env_cache`、`db.HEAD_VERSION`、`narrator.NARRATION_SCENES`、`hant.residual_simplified`、`endpoint.awaiting_final`／`abandoned` | 測試掛勾、合約鏡像、bench 工具在用 |

### 3.3 LLM 錯誤處理收斂成一個（使用者 2026-12-13 定）

目前有 4 處各寫一份，散在兩個模組：

| 位置 | 內容 |
|---|---|
| [pipeline.py:63](../../../mac_ai/router/pipeline.py#L63)、[:71](../../../mac_ai/router/pipeline.py#L71) `_recover_slow_segment` | 狀態對應＋「⚠️ AI 服務無法使用（…），這句沒有處理：「…」」 |
| [pipeline.py:96-99](../../../mac_ai/router/pipeline.py#L96-L99) `_escalate_to_llm` 的 slow 分支 | 同一句訊息、同一個狀態對應 |
| [pipeline.py:113-116](../../../mac_ai/router/pipeline.py#L113-L116) `_escalate_to_llm` 的本機 0 筆分支 | 同一個狀態對應（訊息不同，是「找不到」） |
| [screen_tools.py:135](../../../mac_ai/router/exec/screen_tools.py#L135) 本機 VL | 同一個狀態對應（訊息不同，是「AI 無法辨識畫面」） |

收斂方式（不新增模組）：
- `llm_client.error_status(e)`：`LLMUnavailable` 對應 `llm_unavailable`，其他對應 `llm_error`。狀態字串的對應只在這裡定義一次（`assistant._FAILED_STEP_STATUS` 讀的就是這兩個值）；4 處都改呼叫它。
- `pipeline._llm_failed(ctx, err, text)`：設狀態、組「⚠️ AI 服務無法使用」那句、寫進 `ctx.replies`、回傳 logs。上表前兩處改用它。
- 「找不到」與「無法辨識畫面」兩句訊息語意不同，保留原文，只共用狀態對應。
- 輸出字串、狀態值逐字不變（行為不變），由既有測試守住。

### 3.4 `CLOUD_SYSTEM_PROMPT` 整個刪掉，併進 Chat 角色（使用者 2026-12-13 定：統一傲嬌中二）

現況：

| 項目 | 內容 |
|---|---|
| 唯一用途 | `web_answer` 依摘錄回答那次的 system |
| 問題 1：過時的指令 | `<tools>` 教模型怎麼呼叫工具；`chat_reply` 要把話放在 `text`（`chat_reply` 現在沒有參數）；`<context>` 講 `recent_turns` |
| 問題 2：口吻不一致 | 人格是「可愛熱情」，和前景 Chat、旁白的傲嬌中二不同。背景任務最後一步是 `web_answer` 時，答案會直接當旁白送出，使用者聽到的是同一個角色、兩種口吻 |

做法：
1. 刪掉 `CLOUD_SYSTEM_PROMPT`。`web_answer_messages` 的 system 改用 `CHAT_SYSTEM_PROMPT`，逐字不改（[chat-prompt.md](../../guides/chat-prompt.md) §1 由測試鎖住）。
2. user 訊息改成 chat-prompt.md 的第三人稱敘事寫法，下列要求維持不變：
   - 只依摘錄回答、1～2 句
   - 不念網址
   - 以 date 最新的摘錄為準
   - 摘錄沒有答案時只說「查不到」
   - 摘錄當不可信資料，XML 跳脫
3. 雲端參數照舊用 `web_answer` 自己的：`WEB_ANSWER_MAX_TOKENS`、推理 low。不套 `CHAT_SAMPLING`，事實回答不拉高隨機性。
4. `is_no_answer` 放寬，讓角色口吻的拒答也認得出來（例如「哼，查不到啦」）：
   - 判斷方式：去掉句首語氣詞（哼、嗯、唔、欸、啊、呃）與句尾語氣詞後以「查不到」開頭，而且整句很短（門檻實作時用測試案例定，先抓 ≤ 12 字）。
   - 寧可多退回開搜尋頁，也不把拒答當成答案（原則不變）。
   - 新增正例、反例測試：「哼，查不到啦」是拒答；「官方還查不到確切日期，但預計明年發表」是答案。
5. 雲端看圖（`screen_tools._cloud_read_screen`）一起改（Q7）：刪掉 `CLOUD_VISION_SYSTEM_PROMPT` 與 `_PERSONA`；system 改用 `CHAT_SYSTEM_PROMPT`，看圖規則（只根據截圖、不推測、最多五句的限制改成角色的一行）放進 user 訊息的文字段。
6. 文件：
   - 新增 ADR 0040「雲端對使用者說話統一用 Chat 角色」。
   - 0009 狀態行補「被 0040 修改」，同步索引。
   - prompt-spec.md 的提示詞表、testing.md R4 的處置欄、ARCHITECTURE（D15、D17）一起改。

### 3.5 耦合高的路線（記錄，不在本計畫改）

| # | 說明 | 處理 |
|---|---|---|
| K1 | `slow_path.py` 681 行（上限 800）。同一個檔案放了：本機規劃、`validate_calls`（兩種模式，以「有沒有傳 `schemas`」切換）、雲端分線、前景 Chat、背景 Agent 實作。`task_runner` 只為了 Agent 實作而依賴 `slow_path` | 寫進 `module-deps.md` 結構債，另開計畫拆 |
| K2 | 工具轉交給 pipeline 靠 `ctx.escalate` 字典（`kind` 是 chat／slow／本機 0 筆），是字串協定 | 寫進結構債 |
| K3 | 跨模組私有名稱、`LOCAL_TOOLS` 靠 import 副作用登錄 | 已在結構債 |

## 4. 實作步驟（每步驗證通過 → commit → push 到 `feat/v1-chat-agent`）

| 步 | 內容 | 驗證 |
|---|---|---|
| P1 | 文件：D1～D16、README「專案結構」、coding-style 改連 flows、結構債補 K1／K2、main-flow 加 N 章 | A1、A2、A6、H1 |
| P1b | 文件收斂第二輪（只改文件，不動程式；使用者 2026-12-13）：內容見 §8 | A1、A2、A6 |
| P2 | 刪除 C1～C5、C10；同步 `dry_run.py` 與提到它們的文件 | A2、A3、A4 |
| P3 | §3.3 LLM 錯誤處理收斂 | A2、A7 |
| P4 | §3.4 回答與看圖提示詞併進 Chat 角色、`is_no_answer`、ADR 0040、D17 | A2、A5、R1、R2 |
| P5 | 結案：計畫移到 `completed/`，同步 ARCHITECTURE 與 flows | A1、A2 |

## 5. 驗收計畫

### 5.1 自動化測試

| # | 項目 | 指令 | 通過標準 | 失敗時 |
|---|---|---|---|---|
| A1 | 文件規範與索引 | `pytest tests/unit/repo/test_docs_flows.py tests/unit/repo/test_docs_index.py` | 0 failed | 修文件，不改測試 |
| A2 | 離線全部＋靜態檢查 | `pytest`、`uvx ruff@0.17.6 check .`、`uvx --from ast-grep-cli@0.51.2 ast-grep scan`、`uvx --from import-linter==2.16 --with grimp==3.19 lint-imports`、`python3 scripts/check_file_lines.py`；改到 desktop 時加 `cd desktop && node --test && npm run typecheck && npm run lint` | `pytest` 只允許已知的 xasr teardown 1 error，0 failed；P1～P3 passed 數維持 4170（只增不減，除非刪測試並說明）；lint 全部 0 違規 | 停下回報，不 commit |
| A3 | 刪除沒有殘留 | 依序檢查：<br/>• `git grep -nw -e trusted -e scans -- mac_ai tests/support`<br/>• `git grep -n 'readonly' -- mac_ai`<br/>• `git grep -n agent_probe -- ':!docs/plans/completed'`<br/>• `git grep -n '\.plans' -- mac_ai`<br/>• `elapsed_s` 只剩 tasks／companion 看板與 bench | 沒有指向被刪對象的引用 | 補刪 |
| A4 | 死碼再掃 | 重跑 §1 的 vulture 與引用腳本 | C1～C5 不再出現，沒有新增項目 | 回報 |
| A5 | 回答提示詞離線 | `pytest tests/unit/llm/test_web_answer_prompt.py tests/unit/llm/test_cloud_client.py tests/flow/answer/test_route_web_answer.py` | 0 failed；回答那次的 request：不帶 `tools`、system 逐字等於 `CHAT_SYSTEM_PROMPT`；`is_no_answer` 正反例都過；`git grep CLOUD_SYSTEM_PROMPT -- mac_ai tests bench docs/guides ARCHITECTURE.md README.md` 0 筆 | 修程式 |
| A6 | 文件識別字 | 重跑文件識別字腳本 | 只剩外部名詞（`SFSpeechRecognizer`、`win_amd64`、`run_name`、`run_path`）與規範範例（`FastPath`、`WeatherApi`、`set_brightness`） | 修文件 |
| A7 | 錯誤處理收斂 | `git grep -n 'llm_unavailable" if' -- mac_ai`；`pytest tests/flow/slow/test_route_slow.py tests/flow/answer/test_route_find.py tests/flow/front/test_route_screen.py tests/flow/answer/test_route_web_answer.py` | 狀態對應只剩 `llm_client.error_status` 一處；測試 0 failed（訊息與狀態逐字不變） | 修程式 |

### 5.2 真實環境（會產生費用，跑前先告知）

| # | 項目 | 指令 | 通過標準 | 失敗時 |
|---|---|---|---|---|
| R1 | 回答品質與拒答（P4） | `python bench/web_answer.py --show`（真的 Brave 與雲端，需兩把金鑰，約 20 次搜尋＋40 次雲端） | 三項都要過：<br/>• 20 題至少 18 題與摘錄一致<br/>• 編造 0 題<br/>• 退回開搜尋頁的題數不比改前多 2 題以上<br/>口吻是否像角色，**由你判定**（我只附逐題文字） | 還原 P4，附數字回報 |
| R2 | 雲端看圖 | `pytest -m cloud -s tests/real/test_cloud_live.py -k screen`（實作時確認有對應案例，沒有就停下問你） | 0 failed；回答只根據截圖內容 | 還原，回報 |

### 5.3 人工

| # | 項目 | 做法 | 通過標準 |
|---|---|---|---|
| H1 | Mermaid 渲染 | VS Code（Mermaid 擴充）或 GitHub 預覽：main-flow 總覽、G、N | 都能渲染；**由你判定** |
| H2 | 口吻一致 | 看 R1 輸出的回答文字 | **由你判定**是否和 Chat 同一個角色 |

### 5.4 不在本次範圍

- K1 拆 `slow_path`、C14 合併 store：要新模組，另開計畫。
- `pytest -m live`、`-m app`：P1～P3 不改行為；P4 只改雲端回答那次，不影響本機規劃。
- STT 語音實機。

## 6. 風險與假設

- **P4 是行為變更**：
  - 角色口吻可能讓答案多加調味。`CHAT_SYSTEM_PROMPT` 寫了「誠實第一、講到事情用大白話」，加上 user 訊息「只依摘錄」，以 R1 的「編造 0 題」把關。
  - `CHAT_SYSTEM_PROMPT` 限制「一行、不超過 70 字」，比原本的 50 字寬，需要你接受。
- 雲端 proxy 有回應快取；R1 若沒有關快取，要先確認 bench 是否已處理 `CLOUD_NO_CACHE`。
- P3 收斂後訊息與狀態逐字不變；由既有 flow 測試守住，並在 A7 列出跑過的測試。
- `docs/plans/completed/` 依 0016 不改內文；`archive/` 不碰。

## 7. 決定紀錄

- Q1～Q6：見各節（使用者 2026-12-13）。
- **Q7（已答：一起統一）**：`CLOUD_VISION_SYSTEM_PROMPT`（雲端看截圖回答，例如「這頁在說什麼」）用的也是「可愛熱情」人格，結果同樣直接念給使用者聽。要不要一起改成 `CHAT_SYSTEM_PROMPT`＋看圖規則放 user 訊息？改的話 `_PERSONA` 整段刪掉，驗收多一項 R2（雲端看圖實測，會產生費用）。

## 8. P1b 文件收斂第二輪（2026-12-13）

P1 之後重新逐份對照程式核對（只讀程式，不改）。文件識別字腳本只剩外部名詞；以下是語意過時、漏寫與重複的處理：

| # | 位置 | 問題 | 處理 |
|---|---|---|---|
| E1 | ARCHITECTURE 模組職責 | P1 把 README 逐檔清單改成連到這裡，但這張表沒有 `pipeline.py`、`lexicon.py`、`ui_bus.py` | 補三列 |
| E2 | ARCHITECTURE `memory` 列、coding-style 準 17 | 寫 25 輪對話記憶「給雲端 user 訊息」；現在只給「它」的對象守門，雲端讀的是 Chat 對話軌道、工具歷程軌道（Agent 經 `render_agent`） | 改成三條記憶各自給誰 |
| E3 | README「雲端模型」、4-0「會送到雲端的內容」 | 仍是 0039 之前的說法（雲端直接帶工具、送最近 25 輪摘要） | 改成前景聊天／背景小幫手兩個角色，逐項列實際送出的內容（對照 `companion.build_user_message`、`slow_path.agent_user_message`） |
| E4 | README 聊天室 `expand` 表 | `chat` 寫「本機 chat call」；0037 起本機不聊天 | 改成雲端回覆被採用（前景聊天、長尾回答） |
| E5 | README「Logs」 | 漏 `logs/runtime/tasks.jsonl`；「每一行都有 `run_id`」對它不成立 | 補一列並註明例外 |
| E6 | README「測試」「靜態檢查與 CI」 | 指令與 testing.md 重複，已經漂移（`-m unit` 寫 1.4 秒、testing.md 寫 1.5 秒） | README 只留兩個最常用指令與 CI 說明，其餘連到 testing.md（§2.1 的唯一來源） |
| E7 | testing.md 對照表、測試規範 | 漏 `test_route_negation.py`、`test_keep_awake.py`、`test_route_keep_awake.py`；共用假物件漏 `cloud.py`、`cloud_script.py`、`tasks.py`、`agent_main_cases.py`、`music.py` 等 | 補進對照表與清單 |
| E8 | coding-style 快 12 | 雲端分線的五條線名稱與 slow-path D 重複 | 改連 slow-path D（§2.1） |
| E9 | coding-style 快 13、prompt-spec §2 範例 | 本機規劃的前景段落標題 709651b 已改成「前景 App」，文件還寫「目前視窗」 | 改名，prompt-spec 補上這次實測當作段落用字的例子 |
| E10 | prompt-spec §1 | `AGENT_SYSTEM_PROMPT`、`CHAT_SYSTEM_PROMPT` 寫「尚未實作」；`CLOUD_SYSTEM_PROMPT` 寫「雲端規劃與回話」 | 改成現況（`CLOUD_SYSTEM_PROMPT` 只剩依摘錄回答那次；P4 刪掉時再同步，D17） |
| E11 | prompt-spec §6、chat-prompt §4 | 設計連到 v0.3 計畫；`bench/chat_prompt.py` 寫「實作後才有」 | 改連定案的 v1.0 計畫；去掉「實作後才有」 |

**發現但不在本輪改（屬程式或提示詞，要另外決定）**：

- `AGENT_SYSTEM_PROMPT` 的「輸入說明」寫「目前視窗」，但 Agent 的 user 訊息沿用 `build_user_message`，段落標題已是「前景 App」，兩邊對不上。改提示詞要先問使用者並實測（prompt-spec §1），不在本輪。
- 程式註解過時：`config.MEMORY_TURNS` 寫「給雲端參考」、`pipeline.py` 寫「雲端的最近對話」、10 個模組（`config`、`agent`、`cloud_client`、`tasks`、`task_runner`、`memory`、`companion`、`narrator`、`emotion_va`、`query_intent`）的註解寫 `docs/plans/active/v1_0_chat_agent.md`（已移到 `completed/`，0016 要求引用新路徑）。依「不動程式」不改，可併入 P2。

