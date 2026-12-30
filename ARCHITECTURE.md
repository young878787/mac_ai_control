# 架構

Apple Silicon Mac 上的語音助手：麥克風 → 系統語音辨識（macos-stt；備用引擎 X-ASR）→ 路由 → 執行 macOS 動作。語音辨識與 Fast Path 在本機；Fast Path 沒命中的句子交給雲端（前景 Chat 回話＋背景 Agent 動手，[0042](docs/decisions/0042-single-route-chat-agent.md)）。雲端是選用的，沒有金鑰時只剩 Fast Path（[0009](docs/decisions/0009-cloud-optional.md)）。

流程細節：[docs/flows/main-flow.md](docs/flows/main-flow.md)、[docs/flows/slow-path.md](docs/flows/slow-path.md)、[docs/flows/agent-tasks.md](docs/flows/agent-tasks.md)（背景任務）；模組依賴：[docs/flows/module-deps.md](docs/flows/module-deps.md)；圖的寫法：[docs/flows/README.md](docs/flows/README.md)。

## 延遲目標

| 路徑 | 目標延遲 | 備註 |
|---|---|---|
| Fast Path（規則比對→執行） | 數 ms～約 100 ms（含 `mdfind` 的找檔案約 80–130 ms） | 不需要模型，沒有雲端仍可用 |
| 聯合搜尋（`federated_search`） | 門檻 p50 ≤ 1.5 s、p95 ≤ 3.5 s（計畫 U10） | 本機 `mdfind`（`FILE_SEARCH_TIMEOUT_S`）與 Brave（`WEB_SEARCH_TIMEOUT_S`）並行，約等於較慢的一邊；沒有 Brave 金鑰時只等 mdfind（2026-11-23 實測 5 個詞 100～377 ms，沒說範圍的「搜尋 X」開 Google 前多這一段，使用者接受）。**含真實 Brave 的門檻未實測**，[0023](docs/decisions/0023-query-routing.md) |
| Slow Path（前景 Chat 回話 → 背景 Agent） | 前景只等 Chat 一次；規劃與執行在背景。長度由 token 上限控制，只有保險逾時 `CLOUD_SAFETY_TIMEOUT_S`＝60 秒 | 逾時不熔斷，連線／429／5xx 熔斷 30 秒（[0037](docs/decisions/0037-three-tier-routing.md)）；本機 LLM 移除後，以前本機做完的句子也要等 Agent（[0042](docs/decisions/0042-single-route-chat-agent.md)，實測數字在該檔） |
| 點歌（`play_media`，沒快取） | 門檻 p50 ≤ 1.0 s、p95 ≤ 2.0 s | 是**驗收門檻**，2026-11-21 實測（R1，20 首、每句一個程序）p50 946 ms、p95 1175 ms；InnerTube 兩邊並行共用截止時間 `YT_TIMEOUT_S`＝2 秒，最差（兩邊都逾時）約 2 秒會擋住下一句，[0019](docs/decisions/0019-music-play.md) |
| 點歌（有快取） | 門檻 p50 ≤ 0.3 s | 不連網；門檻實測待計畫 R2（找分頁改網址單項實測 p50 197 ms） |
| 天氣（`get_weather`） | 驗收門檻 p50 ≤ 1.0 s、p95 ≤ 2.0 s | 2026-11-23 實測（R1，每句一個程序）：氣象署路線 p50 93 ms、p95 1117 ms；只有 Open-Meteo 路線 p50 845 ms、p95 905 ms。每個來源各 `WEATHER_TIMEOUT_S`＝2 秒，最差（兩個都逾時）實測 4.0 秒會擋住下一句，[0021](docs/decisions/0021-weather-answer.md) |
| 長尾回答（`web_answer`） | 原門檻 p50 ≤ 3.0 s、p95 ≤ 6.0 s（計畫 R2）；實測未達，**使用者接受現況**（W27） | 規劃（雲端，≤ `CLOUD_SAFETY_TIMEOUT_S`）＋Brave 搜尋（≤ `WEB_SEARCH_TIMEOUT_S`，近期沒結果時再搜一次）＋依摘錄回答（≤ `CLOUD_SAFETY_TIMEOUT_S`＝60 秒，逾時不熔斷；2026-12-03 起，[0037](docs/decisions/0037-three-tier-routing.md)）；最差可能超過 2 分鐘擋住下一句；2026-11-23 實測 20 題（加日期、freshness、回答 `max_tokens` 4096 後）：p50 3.8 s、p95 6.5 s、最慢 7.9 s（回答呼叫逾時 6 s 後退回開搜尋頁）；同日其他輪 p50 1.65～3.17 s，雲端波動大，見計畫書 §9.5，[0022](docs/decisions/0022-web-answer.md)。2026-11-25 回答那次單獨 30 次（`bench/web_answer_latency.py`）：p50 2.78 s、p95 20.83 s，10 秒上限逾時 30%（雲端伺服器變慢，推理速度 10～27 tok/s），**使用者接受現況**，[0024](docs/decisions/0024-home-city-and-answer-timeout.md) |
| 端點偵測（說完到開始處理） | 完整指令靜音 0.35 秒就收句 | [0003](docs/decisions/0003-client-endpoint-detection.md)；選用 smart-turn 每個停頓問一次，4 執行緒 p50 15 ms（2026-12-03 本機實測），預設關，[0035](docs/decisions/0035-smart-turn.md) |

## 行程

```
main.py ─┬─ macos-stt（獨立 repo，.app bundle 內 start.py serve，WS :8765；Windows 是 X-ASR、:8767）
         │    或 xasr_server（mac_ai.stt.xasr_server，sherpa-onnx，同一個埠、同一套協定；兩者擇一，[0020](docs/decisions/0020-stt-engine-xasr.md)）
         ├─ ui_bus（127.0.0.1:8766，token）── Electron 桌面角色（desktop/）
         └─ 收音迴圈（STT 執行緒）→ 指令佇列 → command_worker（單執行緒依序）
                                                   └─（選用）雲端 LiteLLM proxy（https，.env）
```

## 模組職責

| 路徑 | 職責 |
|---|---|
| `main.py` | 入口；起 STT／UI 服務、收音迴圈；`--text` 繞過服務直接跑；`--stt-engine {macos,xasr}` 選語音辨識引擎（預設 `config.STT_ENGINE`） |
| `mac_ai/config.py` | **所有**路徑、埠號、逾時、端點偵測、雲端參數、點歌參數、語音辨識引擎與 X-ASR 參數（單一來源，數值旁有實測理由註解）；`env_value()` 讀 `.env`（雲端端點／模型／金鑰） |
| `mac_ai/services.py` | 子程序管理：沿用已健康的服務、`/health` 就緒檢查、SIGINT→SIGTERM→SIGKILL 收尾；`stt_service()`（macos-stt）與 `xasr_stt_service()`（缺模型檔就丟 `ServiceError`、ready 要求 `/health` 的 `engine` 是 `xasr`） |
| `mac_ai/wake.py` | `WakeGate`：喚醒詞（預設關閉；`--ui` 開啟）＋ 60 秒會話，每句重新計時 |
| `mac_ai/ui_bus.py` | 桌面角色的事件匯流排：本機 WebSocket 伺服器（127.0.0.1、token、不收帶 `Origin` 的連線）；`publish()` 不阻塞（每個連線有上限的佇列，滿了丟最舊的）；UI 送回的訊息一律經 `parse_ui_message` 驗證（`UI_MESSAGE_TYPES` 白名單） |
| **`mac_ai/router/` 根目錄：編排**（子套件依用途分，依賴只能往下：`pipeline` > `task_runner` > `slow_path` > `local_tools` > `exec` > `background` > `chat` > `llm`｜`web`｜`state` > `intent` > `macos` > `text`，見 [module-deps.md](docs/flows/module-deps.md)） | |
| `mac_ai/router/pipeline.py` | 一句話的編排：`process_voice_command`（正規化 → 切句 → 逐子句 Fast／Slow，依說話順序執行；整句包在 `foreground()` 裡讓背景任務讓位）、`process_choice`（清單點選）、slow 段 `_slow_segment`、沒有雲端時的候選補救 `_no_cloud`、轉交 `_escalate`（依 `ctx.escalate`）、任務控制 `_task_control`（好了沒／算了）、聊天室主動展開 `expand_reason`、寫對話記憶；流程見 [main-flow.md](docs/flows/main-flow.md) C |
| `mac_ai/router/task_runner.py` | 背景任務的執行：`TaskRunner`（每個任務一條執行緒 `agent-N`，最多 `AGENT_MAX_CONCURRENT` 個並行、其餘排隊）、旁白執行緒（每 `NARRATE_POLL_S` 跑 promises.poll＋narrator.tick）、資源鎖（只在任務之間互斥）、讓位前景（`foreground()`＋`TalkerGate`）、`drain(timeout)`（`--text` 等背景做完）、`shutdown()`；把 `ThinAgentFSM` 與 Hook 接到 `slow_path`（含 `front_action` 的前景視窗漂移否決）；`threaded=False` 給測試逐步推進 |
| `mac_ai/router/slow_path.py` | Fast Path 沒命中的段（[0042](docs/decisions/0042-single-route-chat-agent.md)）：`execute_slow_path`（前景 Chat 回話一次、不帶工具 → `runner.launch` 把原句與回話交給背景 Agent；同一句 Fast Path 用過的工具封鎖 `fastpath_tools`；Chat 失敗回 `NO_CLOUD_REPLY`、任務照樣啟動）、前景 Chat `chat_lane`（`claims_done` 擋完成宣稱、`promised_tools` 擋對不上的承諾）、背景 Agent 的規劃／驗證／補救／執行／旁白實作（`agent_plan`、`agent_preflight`、`agent_fallback`、`agent_execute`、`narration_text`）、共用驗證 `validate_calls`、對象守門 `target_error` |
| **`router/local_tools/`：本機工具**（LLM 的 `TOOLS_SCHEMA` 看不到）與登錄 | |
| `mac_ai/router/local_tools/local_actions.py` | 第二層的入口：載入時把下面各功能模組的本機工具登錄進 `actions.LOCAL_TOOLS`（LLM 看不到；含 `system_tools.volume_step`、`system_tools.keep_awake`）；`pipeline`、`slow_path` 在頂層 import 它 |
| `mac_ai/router/local_tools/find_tools.py` | 找東西：開資料夾、檔案搜尋 `find_file`（排序、清單；搜尋與開檔規則在 `osapi.files`）、選擇清單 `pick_choice`、聯合搜尋 `federated_search`（本機搜尋與 Brave 並行、合併清單、讀寫常搜名詞統計）與 `record_explicit_search` |
| `mac_ai/router/local_tools/front_tools.py` | 前景視窗的工具：站內搜尋 `context_search`、常用功能 `front_action`（詞庫 `app_shortcuts`）；播放控制在前景不支援時交給 `music_tools` 控制背景音樂，成功後寫控制事件 |
| `mac_ai/router/local_tools/music_tools.py` | 音樂：點歌 `play_media`、開啟 YouTube 合輯分頁（`open_music_video` → `osapi.media`）、背景音樂控制（`_background_control`）、控制事件（`_record_control`）、`music_replace`、`music_feedback`、`music_top` |
| `mac_ai/router/local_tools/answer_tools.py` | 直接回答：天氣 `get_weather`（記縣市、預設依序是居住地→常問縣市→冷啟動、冷啟動時登記待答、呼叫 `weather_client`、結果放 `ctx.replies`）與 `remember_home`（背景記下居住地，接著只聊天）、長尾回答 `web_answer`（搜尋→雲端摘要→退回開搜尋頁；沒有搜尋金鑰時開搜尋頁；沒有雲端時照沒有這個功能的路線）與 `open_source`、`today_taipei` |
| **`router/exec/`：執行基礎、分派與 `TOOLS_SCHEMA` 的基本工具** | |
| `mac_ai/router/exec/actions.py` | 工具的分派：`AVAILABLE_FUNCTIONS`（`TOOLS_SCHEMA` 的工具）、`LOCAL_TOOLS`、`_dispatch`（記住剛開的瀏覽器／編輯器與網頁、前置失敗就略過）、`run_tool` |
| `mac_ai/router/exec/exec_context.py` | 執行基礎：`ExecContext`、前景的讀取（`front_context`／`front_app`／`front_site`，用到才讀、同句快取）、`mark_page`、外部指令逾時 `EXTERNAL_TIMEOUT_S`／`POLL_TIMEOUT_S`；不引用任何工具 |
| `mac_ai/router/exec/system_tools.py`、`browser_tools.py` | `TOOLS_SCHEMA` 的系統工具（開關 App、音量、亮度、深色模式／睡眠／鎖定、開專案；另有本機工具 `volume_step`：相對調整音量，與 `keep_awake`：防止睡眠（預設 60 分鐘、上限 8 小時，助手結束時一起結束），都只有 Fast Path 呼叫）與瀏覽器工具（開網址或搜尋、分頁操作）；實際操作在 `osapi` |
| `mac_ai/router/exec/screen_tools.py` | 讀畫面 `read_screen`（等網頁載入、截圖與縮圖 `osapi.capture`、雲端看圖）；只有背景 Agent 會呼叫（[0042](docs/decisions/0042-single-route-chat-agent.md)） |
| **`router/background/`：背景 Agent 的機制**（不碰執行緒） | |
| `mac_ai/router/background/agent.py` | 背景 Agent：`AGENT_TOOL_SPECS`（資源、事實句模板、`yield_to_replan`）、`describe`、`visible_tools`（規劃／執行／終態遮罩，origin=chat 不含電源工具）、`Breaker`（`length`、token 預算、同一動作連續 3 次）、`safety_veto`（目前這一步、看得到、沒被封鎖）、`ThinAgentFSM.tick()`（注入 plan／preflight／execute；最多 6 步、重新規劃最多 1 次，計畫停在 `read_screen`／`web_answer` 時帶著結果重新規劃） |
| `mac_ai/router/background/narrator.py` | 旁白導演（純邏輯、時鐘注入，Chat 呼叫與送出由上層注入）：門檻（progress salience ≥ 0.5、每個任務 progress／slow／終態各一則）、節流 `NARRATE_TASK_GAP_S`（含前景開場）、合併 `NARRATE_MERGE_S`、`TalkerGate` 讓位與 `NARRATE_TTL_S`（只丟 progress）；`read_screen`／`web_answer` 是任務最後一步時，結果當成事實交給 Chat 轉述（失敗送原文）、「找不到」直接送；Chat 失敗時終態送固定文字 |
| `mac_ai/router/background/tasks.py` | 背景任務的狀態與事件：`TaskManager.transition` 是唯一改狀態的入口（先更新看板再 emit）、`cancel`（下一次 tick 生效）、`attach_promise`（任務已先結束成 EMPTY → 補發 unmet）、`board()`；`EventBus` 依優先序同步執行 Hook、`before_run` 否決（例外＝否決）；board（UI `task` 事件＋`TASK_LOG`）、promises（`AGENT_SLOW_S` → 一次 slow）、memory（終態寫工具歷程軌道）Hook |
| **`router/chat/`：前景 Chat 的材料** | |
| `mac_ai/router/chat/memory.py` | 對話記憶 `STORE`（最近 `MEMORY_TURNS`＝25 輪，程式執行期間一直保留；「它」的對象只看 `WAKE_SESSION_S` 內；原句、工具與成功與否、回覆摘要；非 `TOOLS_SCHEMA` 工具的參數不留），只給「它」的對象守門（`targets`），不送雲端；另有兩條只在記憶體的滑動視窗，是雲端 user 訊息的記憶來源：Chat 對話軌道 `chat_turns`（`CHAT_HISTORY_TURNS`，只放前景 Chat 採用的回話）與工具歷程軌道 `action_history`（`ACTION_HISTORY_LEN`，附 `ACTION_HISTORY_TTL_S`；只放電腦操作；Agent 由 `render_agent` 讀），都加鎖 |
| `mac_ai/router/chat/companion.py` | 前景 Chat 的 user 訊息：純敘事、第三人稱（兩條記憶軌道、看板、場景句 `SCENES`、`COMPANION_MOOD` 投影、V／A 白話直覺、開場別重複）；純函式，嵌進去的文字去掉網址、路徑、標記與狀態符號 |
| `mac_ai/router/chat/emotion_va.py` | 使用者句子的 valence／arousal（BERT ONNX INT8，`EMOTION_MODEL_DIR`）：同一句只推論一次，缺檔或失敗回 None、只警告一次；數值不送雲端、不進路由，C4 禁止熱路徑引用 |
| **`router/llm/`：和模型打交道**（呼叫、工具定義與驗證） | |
| `mac_ai/router/llm/cloud_client.py` | 雲端 `/v1/chat/completions`（`urllib`）、`.env` 設定判斷、錯誤分類、獨立熔斷（保險逾時 `CLOUD_SAFETY_TIMEOUT_S`，逾時一律不熔斷，meta 記 `breaker`）、提示詞：背景規劃 `AGENT_SYSTEM_PROMPT`＋`agent_tools`／`agent_schemas`（由 `CLOUD_TOOLS`＝`TOOLS_SCHEMA`＋`CLOUD_ONLY_TOOLS` 衍生，有搜尋金鑰時加 `WEB_ANSWER_TOOL`）、前景 Chat 與旁白 `CHAT_SYSTEM_PROMPT`、長尾回答依摘錄回答那次的 `CLOUD_SYSTEM_PROMPT`（`web_answer_messages`）、雲端看圖 `CLOUD_VISION_SYSTEM_PROMPT`；`agent_prompt`、`chat_prompt`、`answer_prompt`、`vision_prompt` 依平台取用；**`AI_API_KEY` 只在這裡讀** |
| `mac_ai/router/llm/windows_prompts.py` | Windows 版的提示詞與工具描述：獨立的字面常數，只差平台用語（[0047](docs/decisions/0047-windows-prompts-and-capture.md)） |
| `mac_ai/router/llm/tools.py` | `TOOLS_SCHEMA`（LLM 看得到的工具）與 `validate_tool_call`（唯一信任邊界） |
| **`router/web/`：外部網路服務** | |
| `mac_ai/router/web/youtube_client.py` | 點歌搜尋：InnerTube 一般搜尋＋YouTube Music 搜尋並行（`urllib`、共用截止時間）、YouTube Music 接受規則與挑 MV（只說歌手播歌手卡片第一首）、`clientVersion` 讀取、`valid_video_id`；**只做網路與解析，不碰資料庫與子程序；不用金鑰**（[0019](docs/decisions/0019-music-play.md)） |
| `mac_ai/router/web/weather_client.py` | 天氣查詢：氣象署（有 `CWA_API_KEY`）→ 失敗改 Open-Meteo → 都失敗回「查不到」；兩個來源整理成同一種 12 小時時段再套固定模板；**只做網路與解析，不碰資料庫與子程序；金鑰只放請求標頭**（[0021](docs/decisions/0021-weather-answer.md)） |
| `mac_ai/router/web/search_client.py` | 長尾回答的網頁搜尋（Brave Search API，`urllib`）：query → 最多 5 筆摘錄；**只做網路與解析，不碰資料庫與子程序；金鑰 `BRAVE_API_KEY` 只在這裡讀、只放標頭；摘錄只活在記憶體**（[0022](docs/decisions/0022-web-answer.md)） |
| **`router/state/`：偏好資料庫與跨語句暫存** | |
| `mac_ai/router/state/prefs_db.py` | 偏好資料庫 `MUSIC_DB` 與可注入的 `_now`、`_rng`、`_db_call`；點歌、聯合搜尋、天氣共用，其他模組一律用 `prefs_db.<名稱>` 存取（測試會整個換掉） |
| `mac_ai/router/state/choices.py` | 多筆搜尋結果清單（`STORE`，跨語句、60 秒 TTL；UI 只拿到 `~` 縮寫路徑，完整路徑不出本程序）；項目可以是本機路徑或網路結果 `WebItem`（UI 只拿到標題與網域） |
| `mac_ai/router/state/search_prefs.py` | 常搜名詞統計（執行階段、`command_worker` 執行緒）：`record` 記明說範圍與從清單選的那一邊（本機連同路徑，網路不記網址）、`lean` 依 90 天內的次數決定偏哪一邊與要不要直接執行 |
| `mac_ai/router/state/weather_prefs.py` | 天氣偏好（執行階段、`command_worker` 執行緒）：記明說的縣市、統計常問縣市當預設、冷啟動訊息 |
| `mac_ai/router/state/profile_store.py` | 常駐資料 `profile`（執行階段、`command_worker` 執行緒）：目前只有居住地 `home_city`，只記使用者明說的，再說一次就覆寫；只在本機，不送雲端、不進對話記憶（[0024](docs/decisions/0024-home-city-and-answer-timeout.md)） |
| `mac_ai/router/state/weather_followup.py` | 天氣冷啟動後的待答 `STORE`（記憶體、60 秒、每句開頭取走）：存原本要問的 day、part，下一句只說縣市就接著回答 |
| `mac_ai/router/state/music_prefs.py` | 點歌偏好（執行階段、`command_worker` 執行緒）：事件、計分、常聽的歌、`terms` 詞表與拼音矯正（拼音在 `pinyin.py`）、快取 `queries`、定時整理的排程邏輯 |
| `mac_ai/router/state/sources.py` | 回答後「要打開來源嗎？」的待決來源 `STORE`（記憶體、60 秒、每句開頭取走）與肯定回答的判斷 `is_yes` |
| **`router/intent/`：句子 → 意圖 → 工具呼叫，只判斷不執行**（熱路徑，C4） | |
| `mac_ai/router/intent/fast_path.py` | `canonicalize_clause`、安全守門 `negation_blocked`（看否定範圍，[0038](docs/decisions/0038-negation-scope.md)）、各類 regex 規則 `_r_*`；天氣、搜尋、找的規則呼叫 `classify_query`，由 `_route_query` 換成動作；`answer_mode()`（包裝 `query_intent.answer_mode_of`）；回傳只有資料的 `Match`（要呼叫的工具與參數，帶 `query`＝分類結果），由 `pipeline` 執行 |
| `mac_ai/router/intent/query_intent.py` | 查詢分類的唯一一處（[0023](docs/decisions/0023-query-routing.md)）：`classify_query` → `QueryIntent`（target knowledge／local／either、mode show／answer、evidence…），會變的事實 `verify_query`、開網頁或回答 `answer_mode_of`、「我住 X」`_home_city`、冷啟動後的縣市回答 `parse_city_reply`（[0024](docs/decisions/0024-home-city-and-answer-timeout.md)）；詞表在詞庫 `query_cues`；**純函式，不碰網路、LLM、子程序、資料庫、前景** |
| `mac_ai/router/intent/domain.py` | 第一層：範圍判斷（App／專案／資料夾／檔案／網頁），**純函式、無副作用** |
| `mac_ai/router/intent/action_plan.py` | 範圍判斷結果（`Intent`）→ 工具呼叫的對應表 `ACTION_TABLE`／`plan_actions`；純資料轉換，比對階段使用 |
| `mac_ai/router/intent/catalog.py` | 詞庫 App＋已安裝 App 清單（快取）。掃描函式由 `pipeline` 注入；每指令開始檢查是否逾 60 秒，過期在背景更新，更新中與更新失敗都沿用舊清單 |
| **`router/osapi/`：作業系統操作的統一入口**（依 `config.WINDOWS` 選實作，[0043](docs/decisions/0043-osapi-platform-layer.md)） | |
| `mac_ai/router/osapi/front.py`、`apps.py`、`audio.py`、`display.py`、`power.py`、`files.py`、`uia.py`、`media.py`、`capture.py` | 讀最前面的 App 與瀏覽器 host；App 清單、開、關；音量；亮度與深色模式；睡眠、鎖定、防止睡眠；系統資料夾、檔案搜尋與開檔；常用功能與分頁；音樂；截圖與縮圖。**只在執行階段呼叫**，動作回（成功?, 說明） |
| **`router/macos/`：macOS 底層**（子程序、AX、前景讀取） | |
| `mac_ai/router/macos/front.py` | `lsappinfo` 讀最前面的 App（含 pid）、`osascript` 讀瀏覽器 host |
| `mac_ai/router/macos/base/native.py` | 常用功能的底層執行：ctypes 直接呼叫輔助使用 API（視窗操作、按選單項目、按視窗裡的按鈕）與 CGEvent 送鍵（含媒體鍵，只允許 play／next／previous）；不經 osascript、不需額外套件、不拋例外 |
| `mac_ai/router/macos/apps.py` | Spotlight（`mdfind`）列出已安裝 App；`open -a`、AppleScript 開關 App |
| `mac_ai/router/macos/audio.py`、`display.py`、`power.py` | 音量、亮度、深色模式、鎖定用 AppleScript；睡眠用 `pmset`；防止睡眠用 `caffeinate` |
| `mac_ai/router/macos/media.py` | 音樂：一支 osascript 找含 `list=RD` 的分頁並改網址（沒有才 `open -a` 開新分頁）、Safari 背景音樂的按鈕與媒體鍵、讀分頁網址 |
| `mac_ai/router/macos/uia.py` | 瀏覽器分頁；常用功能依詞庫綁定選做法（視窗、選單、按鈕、App 指令，最後才送按鍵），底層是 `native.py` |
| `mac_ai/router/macos/files.py` | 系統資料夾；檔案搜尋（`mdfind`、範圍過濾）；在 Finder 中顯示與開檔（危險檔不開） |
| `mac_ai/router/macos/capture.py` | 截圖：`screencapture`（瀏覽器視窗截不到時退回整個主螢幕）、`sips` 縮圖與轉 JPEG、查 Chrome 載入狀態 |
| `mac_ai/router/macos/base/proc.py` | 外部指令的共用呼叫 `_run`（逾時、結束碼、錯誤訊息）；只依賴標準庫 |
| **`router/windows/`：Windows 底層**（ctypes、comtypes、winrt，不走 PowerShell） | |
| `mac_ai/router/windows/front.py` | 前景視窗、視窗列舉、執行檔 → 標準名稱、COM 初始化；桌面與工作列當成沒有前景；最前面是本專案自己的視窗時，對象是它後面的視窗（[0050](docs/decisions/0050-windows-own-window-front.md)）。瀏覽器 host 用 UI Automation 讀網址列 |
| `mac_ai/router/windows/apps.py` | 開始功能表（`shell:AppsFolder`）的 App：名稱、AUMID、執行檔（AUMID 只留在這一層）。開 App：已開著就切到最前面，否則用 AUMID 啟動；關 App：對每個視窗送 `WM_CLOSE`，不結束程序，視窗還在或程式留在背景都如實回報 |
| `mac_ai/router/windows/audio.py` | 預設輸出裝置的音量與靜音（Core Audio），設定後讀回確認 |
| `mac_ai/router/windows/display.py` | 亮度（內建螢幕走 WMI、外接走 DDC/CI，全部螢幕一起調）、深色模式（寫使用者主題設定並廣播），設定後讀回確認 |
| `mac_ai/router/windows/media.py` | 音樂：系統播放控制 GSMTC（分別送播放、暫停，來源不明不動作）、先暫停再開播放頁、讀歌名與歌手（[0045](docs/decisions/0045-windows-browser-and-music.md)） |
| `mac_ai/router/windows/uia.py` | 瀏覽器分頁與常用功能：關閉、最小化對視窗編號下指令；快捷鍵用 `SendInput`，只送白名單裡的鍵，送前確認前景、權限、修飾鍵與輸入法（[0044](docs/decisions/0044-windows-front-action.md)） |
| `mac_ai/router/windows/files.py` | 系統資料夾用 `SHGetKnownFolderPath` 查實際位置（可能被搬到 OneDrive），移到家目錄外就不開；「應用程式」開 `shell:AppsFolder`。檔案搜尋先問 Windows Search 再掃描不在索引內的資料夾，只開白名單類型（[0046](docs/decisions/0046-windows-file-search.md)） |
| `mac_ai/router/windows/capture.py` | 截圖：單一視窗用 `PrintWindow`（被擋住也截得到）、整個主螢幕用 Pillow；指定的視窗截不到就失敗，不退回整個螢幕（[0047](docs/decisions/0047-windows-prompts-and-capture.md)） |
| `mac_ai/router/windows/power.py` | 睡眠、鎖定；防止睡眠由專屬執行緒持有 `SetThreadExecutionState` |
| **`router/text/`：文字處理**（熱路徑會載入） | |
| `mac_ai/router/text/lexicon.py` | 詞庫 `LEXICON`（讀 `vocab/lexicon.json`）與名稱解析：`resolve_app`、`resolve_project`（拉丁字母名稱的模糊比對與歧義判斷）、給模型的名稱對照 `build_hint_lines` |
| `mac_ai/router/text/context.py` | 前景資料 `FrontContext` 與 `sites`／`app_shortcuts` 的查表、綁定判斷；純函式，不讀前景 |
| `mac_ai/router/text/normalize.py` | NFKC、簡轉繁、誤聽詞、中文數字（只在數值語境）、疊詞 |
| `mac_ai/router/text/hant.py` | 簡轉繁（系統內建 ICU，Windows 用 `icu.dll`，ctypes）：只換 Big5 編不出來的字與一份精選的「只有簡體才這樣寫」清單，繁體字不動（整句轉換會把「退回路徑」改成「退迴路徑」）；雲端回覆經 `cloud_client.clean_text` 套用，**熱路徑（`normalize`、`completeness`）不得呼叫** |
| `mac_ai/router/text/pinyin.py` | 拼音比對（系統內建 ICU，Windows 用 `icu.dll`，ctypes）：點歌接受規則與偏好矯正共用；純文字處理 |
| `mac_ai/db/` | 偏好資料庫 `data/music.sqlite3`（點歌、天氣常問縣市、常搜名詞 `search_terms`、常駐資料 `profile` 共用；不入版控、永久保存）：`ensure_schema`（備份、在複本上升級、損毀改名）、`MusicDb`（背景準備、每執行緒一條連線）、`migrations/`（Alembic，只在 `ensure_schema` 內載入，日後可移除）、`rebuild.py`（從 `events` 重算 `terms`） |
| `desktop/` | 桌面角色（Electron）。依行程與層次分目錄，規則與依賴方向見下方「桌面前端分層」 |
| `mac_ai/assistant.py` | 收音迴圈、`CommandRouter`、`command_worker`；`QueuedJob`（內部工作，不發事件、不寫指令紀錄）與 `MusicMaintenance`（點歌定時整理的計時器，只負責排進指令佇列） |
| `mac_ai/stt/` | `mic`、`client`（WS＋重連）、`vad`（Silero ONNX）、`endpoint`（純邏輯，時間由外部注入）、`completeness`（句子完整度）、`smart_turn`（選用、預設關：smart-turn v3.2 判斷整輪講完沒，`TurnProbe` 取整輪音訊，[0035](docs/decisions/0035-smart-turn.md)）、`latency_log` |
| `mac_ai/stt/xasr_server.py`、`xasr_hotwords.py` | 備用辨識引擎：獨立子程序，說與 macos-stt 相同的 WS 協定 v1（`/stream`、`/health`），用 sherpa-onnx 串流解碼；`SherpaEngine` 包住模型，`XasrServer` 處理協定、錯誤碼、安全網 `server_vad`；熱詞由 `stt_hints.txt` 轉成 token（`encode_hotwords`）。**只被 `services.xasr_stt_service()` 以子程序啟動；`SttClient`、端點偵測、路由不知道引擎是哪一個**；`sherpa_onnx` 是延遲 import，macOS 預設路徑不需要安裝 |
| `vocab/lexicon.json` | **詞庫單一來源**：App、別名、誤聽、動詞、資料夾、檔案類型、喚醒詞 |
| `archive/` | 舊版單檔實作，**唯讀參考，不要改、不要 import** |

## 後端（`mac_ai/`）分層

決策見 [0026](docs/decisions/0026-import-linter.md)、[0029](docs/decisions/0029-deps-converge.md)、[0030](docs/decisions/0030-router-feature-modules.md)。依賴只能往下；同一層的兩個模組互不 import。

| 層 | 模組 | 內容 | 可以 import |
|---|---|---|---|
| 1 | `assistant`、`services` | 收音迴圈與指令執行緒；啟動與清理子程序（STT、UI） | 以下全部 |
| 2 | `stt/`、`ui_bus` | 收音、端點偵測、辨識引擎；桌面匯流排 | `wake`、`router`、`db`、`config` |
| 3 | `wake` | 喚醒詞與會話 | `router`、`db`、`config` |
| 4 | `router/` | 路由、規劃、執行；根目錄是編排，其餘依用途分成 10 個子套件並再分層（`pipeline` > `task_runner` > `slow_path` > `local_tools` > `exec` > … > `intent` > `macos` > `text`，完整順序見 [module-deps.md](docs/flows/module-deps.md)） | `db`、`config` |
| 5 | `db/` | 點歌資料庫的 schema、migration、維護 CLI | `config`（例外：`db.rebuild` 用 `router.state.music_prefs`） |
| 6 | `config` | 設定與常數 | 無 |

- 規則寫在 `.importlinter`（import-linter，C1～C5：後端分層、router 套件分層、`local_tools`／`exec` 內部順序（C3a、C3b）、熱路徑不碰 IO、網路 client 只做網路與解析），本機與 CI 都會擋；函式內的 import 也算。
- **新模組先決定層**；`router/` 的新模組放進對應的子套件；新的根目錄模組或子套件要加進 C2（`tests/unit/repo/test_docs_flows.py` 會檢查）。例外與結構債見 [module-deps.md](docs/flows/module-deps.md)；新增或放寬契約、例外要先問使用者。

## 桌面前端（`desktop/`）分層

決策見 [0014](docs/decisions/0014-desktop-layers.md)。

| 目錄 | 層 | 內容 | 可以 import |
|---|---|---|---|
| `shared/` | 資料 | 與後端的合約（訊息型別、上限、expand 原因）；後端是來源。`motion-library.js`：動作詞庫的格式、調性比例與指紋算法（檢查器寫、主程序讀） | 無 |
| `rig/` | 資料 | `contract.js`：所有模型共用的契約（語意名稱→約定的模型名稱、標準參數 ID、必要或選用）；`check.js` 的 `checkRig` 拿模型對契約檢查並回傳解析後的 rig；各模型的 profile 選填，只寫和約定不同的名稱、版面、只播一次的動作、動作檢查器要知道的參數（`fullrig03.js`、`hiyori.js`），由 `index.js` 的 `rigFor` 依模型檔名挑 | 無 |
| `domain/` | 純邏輯 | 角色狀態機（只說語意名稱）、注意力導演 `attention.js`（情境→注視計畫，亂數注入）、演出抽選 `repertoire.js`（意圖→動作詞庫的一支，[0051](docs/decisions/0051-motion-library-gate.md)）、聊天室紀錄、幀率閘門；時間注入，不碰 DOM／PIXI／Node／Electron | `shared/` |
| `renderer/engine/` | 渲染 | `stage`（Cubism Core 就緒、PIXI 應用程式、讀像素）、`load-model`（載模型並依固定順序裝修補、讀動作表情檔）、`loop`（rAF／停格計時器、逐幀統計）、PIXI／pixi-live2d-display 的修補（`compat/`，含 `render-orders`）、物理時鐘、頂點內插 | `rig/` |
| `renderer/animation/` | 動畫 | 程序層（擬人化）：`mixer`（彈簧、角度上限）、`ambient`（頭身曲線、掃視、漂移）、`face`（眨眼、眼皮與眉毛事件）、`procedural`（依參數所有權寫參數陣列）、`animator`（語意名稱→動作／表情／手勢三個佇列、進退場、每個計算幀的參數疊加到物理與 pose3 部件切換）；時間、亂數與語意名稱由外部注入，不 import `domain/`（導演的計畫與 `idle`／`none` 名稱由 `app.js` 轉交） | `engine/`、`rig/` |
| `renderer/role/`、`renderer/chat/` | 畫面 | DOM 與事件接線，唯一能碰 `document` 的層。`role/app.js` 只做組裝（`applyEffects`、每幀順序、後端事件）；`pointer`（點擊穿透、拖曳）、`probe`（`window.__ui` 與動作軌跡）、`widgets` | 以上全部 |
| `main/` | main 行程 | 視窗、平台差異（`platform.js`）、匯流排連線（唯一持有 token）、IPC、`ui.jsonl`、除錯鉤子、動作詞庫的載入（`motion/library.js`：只載入核可後演出檔、模型、檢查器都沒變的，內容經 `config` 頻道交給畫面） | `domain/`、`shared/` |
| `preload/` | sandbox | 只做 contextBridge；sandbox 不能共用常數檔，頻道名稱靠測試比對 | 無 |
| `dev/` | 量測 | 軌跡指標、動作詞庫的硬檢查與命令列（`motion-gate/`，用正式的動畫器與物理離線重播），正式執行不載入 | `domain/`、`shared/`、`rig/`、`renderer/engine/`、`renderer/animation/` |

- 依賴只能往下。`domain/` 與 `engine/` 互不認識，只透過 effect 物件（資料）和 rig（資料）溝通。規則由 `desktop/test/lint/layers.test.js` 掃原始碼檢查，**新檔先決定屬於哪一層**，放在規則以外的位置會直接失敗。
- 畫面行程能讀到的檔案只有 `main/app-protocol.js` 的 `appRoutes` 列的（`renderer/`、`domain/`、`shared/`、`rig/`、`vendor/`、`/model/` 與兩個函式庫單檔）；新增目錄給畫面用時，要加進白名單並在 `protocol.test.js` 補案例，`main/`、`preload/`、`dev/` 不得加。
- 主程序不拼 DOM 選擇器：除錯鉤子讀畫面的 `window.__ui.probe()`／`window.__chat.probe()`。
- 型別檢查 `npm run typecheck`（JSDoc＋`checkJs`，不開 `strict`，不允許新增 `@ts-ignore`）。
