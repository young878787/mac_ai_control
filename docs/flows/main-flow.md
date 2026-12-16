# 主流程：輸入 → 路由 → 執行 → 回報

從三種輸入到執行結果回到桌面角色。Slow Path（LLM 規劃）的細節見 [slow-path.md](slow-path.md)，背景任務見 [agent-tasks.md](agent-tasks.md)；模組依賴見 [module-deps.md](module-deps.md)；圖的寫法見 [README.md](README.md)。

```mermaid
flowchart TD
    Mic["麥克風 MicSource"] --> Stt["SttClient<br/>送音訊到 STT 伺服器 WS :8765<br/>macos-stt 或 xasr_server"]
    Stt --> Endpoint["EndpointDetector<br/>Silero VAD＋completeness.classify（選用 smart-turn）"]
    Endpoint -- "說完了 → flush" --> Stt
    Stt -- "final" --> Router["CommandRouter → WakeGate"]
    DesktopUi["桌面角色 ui_bus :8766"] -- "command／choose" --> Queue
    Router -- "command" --> Queue[("指令佇列")]
    Cli["main.py --text"] --> ProcessVoice
    Queue --> Worker["command_worker<br/>單執行緒依序"]
    Worker -- "str" --> ProcessVoice["process_voice_command"]
    Worker -- "dict" --> Choice["process_choice → pick_choice"]
    ProcessVoice --> Norm["normalize_utterance"] --> Split["split_clauses"] --> Match{"逐子句<br/>FastPathMatcher.match"}
    Match -- "命中" --> Fast["fast 步驟 → pipeline._run_match → run_tool"]
    Match -- "未命中" --> Slow["slow 段 → execute_slow_path_llm<br/>本機 LLM 先，有雲端時只做初級工具<br/>其他交給背景 Agent（agent-tasks.md）"]
    Fast -- "find_file 0 筆且沒有本機證據" --> Escalate["轉交：瀏覽器在前景 → context_search<br/>否則 Slow Path local_miss"]
    Fast --> Run["actions.run_tool → _dispatch"]
    Slow --> Run
    Escalate --> Run
    Choice --> Run
    Run --> Result["result 事件＋commands.jsonl"]
    Result --> Role["角色視窗＋泡泡"]
    Result --> Chat["聊天室視窗<br/>有 expand 時 showInactive"]
```

## A. 輸入來源

階段：STT 執行緒（麥克風）與 `ui-bus` 執行緒（桌面角色）只收輸入、放進佇列；`--text` 在主執行緒直接執行。

三種輸入，最後都匯進同一個佇列（`--text` 除外）。

- **麥克風** `stt/mic.MicSource`（PCM）
  - `stt/client.SttClient` 把音訊送到 STT 伺服器（WS :8765），同時逐窗跑 Silero VAD，交給 `endpoint.EndpointDetector`。伺服器是 macos-stt 或 `stt/xasr_server`（`main.py --stt-engine`、預設 `config.STT_ENGINE`；macOS 預設 macos-stt，Windows 預設 xasr），兩者說同一套 WS 協定，client 與之後的流程不分引擎（[0020](../decisions/0020-stt-engine-xasr.md)）。
  - `EndpointDetector` 是純邏輯，時間由外部注入。它結合 VAD 的 onset／offset 遲滯，以及 partial 文字經 `completeness.classify` 的結果：
    - `classify`：去喚醒詞 → normalize → split_clauses → 每個子句都被 `FastPathMatcher.match` 命中，就算 complete。
    - 收句門檻：complete 靜音 0.35 s；incomplete（句尾接續詞、光動詞）多等；其餘用 default。另有 `asr_stall`、`max_len` 保底。
    - 選用 smart-turn（預設關，[0035](../decisions/0035-smart-turn.md)）：只對 unknown 的句子，靜音 ≥ 0.2 s、說完後 partial 已更新且穩定時，`TurnProbe` 取出整輪音訊交給 `SmartTurn` 問一次；機率夠高就收句（reason=`smart_turn`），否則保底靜音 2.0 s，模型出錯退回 default。complete、incomplete 不受影響。
    - 決定「說完了」時，先送剩下的音訊，再送 `{"type":"flush"}`。一直沒有文字的語音段當噪音放棄。
  - server 事件：partial 只更新偵測器；final 會編上 `utt_id`，計時寫進 `logs/runtime/latency.jsonl`。
  - `assistant.CommandRouter`（STT 執行緒）：
    - partial → 終端顯示；`--ui` 時 publish `{"partial", wake}`。
    - utterance／final → paused 時丟棄，否則交給 `WakeGate.feed`（加鎖）：
      - command（去掉句首喚醒詞，或在會話內）→ `SpokenCommand(utt_id, enqueued_at)` 放進佇列。
      - armed（只說喚醒詞）→ 開 60 s 會話；ignored → 不執行。
- **桌面角色**（`--ui`）：`ui_bus`（127.0.0.1:8766、需要 token、不收帶 Origin 的連線）→ `parse_ui_message` 驗證 → `CommandRouter.on_ui_message`。
  - command → 佇列（不經 WakeGate、不續會話）；choose → 佇列（dict）；wake／pause／quit 只改狀態。
- **CLI**：`main.py --text` 直接呼叫 `process_voice_command`，不起服務、不經佇列與喚醒詞。

## B. command_worker

階段：執行階段（`command_worker` 執行緒）。

單執行緒、依序執行；單一指令出例外只記錯，不停下。

- `QueuedJob`（內部工作，例如點歌定時整理）→ 直接 `run()`；不發 executing／result 事件、不寫 `commands.jsonl`，出錯只印錯誤
- str → `pipeline.process_voice_command`
- dict → `pipeline.process_choice` → `run_tool("pick_choice")`（和語音說「第 N 個」走同一個工具）
- 輸出：
  - `result_event`：steps 帶 route／ms；有 expand 才帶這個欄位（見 C.6）→ publish 給 UI。
  - `command_record`：家目錄換成 `~`、不含 choices → `logs/runtime/commands.jsonl`（帶 `utt_id`、`queue_ms`、`expand`）。

## C. process_voice_command

階段：`command_worker` 執行緒；步驟 3 的 `match()` 是比對階段（純函式），其餘是執行階段。決策見 [0038](../decisions/0038-negation-scope.md)（否定守門）、[0039](../decisions/0039-chat-agent-dual-track.md)（背景 Agent）。

否定與敘述的判斷在逐子句比對的最前面，全是純規則，不碰網路和模型。下圖是一個子句從切分到決定走哪條路：

```mermaid
flowchart TD
    Clause["split_clauses 之後的子句"] --> Scope{"_split_scope<br/>前半句被 negation_blocked 擋下，<br/>後面接「了＋把／幫我／幫忙／請／給我」？"}
    Scope -- "是" --> Cut["在「了」之後切成兩個子句<br/>各自再往下判斷"]
    Scope -- "否" --> NegCmd{"_r_negated_command<br/>_NEG_COMMANDS 表命中？"}
    Cut --> NegCmd
    NegCmd -- "命中" --> NegRun["✅ Fast：keep_awake、volume_step、取消靜音、調亮度…"]
    NegCmd -- "沒有" --> Blocked{"negation_blocked<br/>排除假觸發詞後，有否定詞或敘述詞？"}
    Blocked -- "沒有" --> Rest["繼續比對：問句守門 → 其他 _r_* 規則"]
    Blocked -- "有" --> ToSlow["match 回 None → 併進 slow 段"]
    ToSlow --> Guard{"intent_guard（見 slow-path.md D）"}
    Guard -- "reference 且有雲端＋runner：被擋的都是用時間詞指稱對象的請求" --> AgentRef[["launch_agent（opening）<br/>跳過本機 LLM"]]
    Guard -- "reference 但沒有雲端或 runner" --> G1
    Guard -- "no_action" --> G1["💬 G1：有雲端只聊天，沒有雲端回 NO_ACTION_REPLY<br/>不呼叫本機 LLM、不執行工具"]
```


0. 有背景任務執行器（`task_runner.RUNNER`）時，整句包在 `runner.foreground()` 裡：任務的下一步等這句做完、旁白等前景講完；前景不拿資源鎖、不等任務。
   `catalog.DEFAULT.refresh_if_stale()`：已安裝 App 清單超過 60 s 才重掃，在指令執行緒上做。
1. `normalize_utterance`：NFKC＋空白 → 簡轉繁（詞庫 s2t）→ 誤聽詞（記下 misheard，供還原原話）→ 中文數字（只在數值語境）→ 疊詞。接著 `log_normalization`，只記詞庫造成的改動。
2. `split_clauses`：依標點與「然後／接著／再幫我／順便／還有／並且／以及」切，不以空白切。再看否定範圍（`_split_scope`）：子句是「…了＋把／幫我／幫忙／請／給我…」而且前半句被 `negation_blocked` 擋下時，在「了」之後切開（「我不想再看了｜把 Safari 關掉」）；後半句 Fast 沒命中就和前半句合成一個 slow 段，照舊 G1。
3. 逐子句跑 `FastPathMatcher.match`。這是純比對：不執行、不讀前景、不碰網路或 LLM。順序：
   - 「讓電腦睡眠」固定句 → `canonicalize_clause`（去填充詞與句首應聲〔好、那、OK、對，只在後面接幫我／麻煩／請／可以時〕、「把 X 打開」「把 X 開起來」「叫 X 出來」改成「打開 X」）
   - → `_r_negated_command`（窄的否定即指令，依序比對 `_NEG_COMMANDS` 表；含「不要再放這首」、「聲音不要那麼大」→ `volume_step`、防止睡眠「別讓電腦睡眠（時長）」「電腦先不要睡」與結束「電腦可以睡了」→ 本機工具 `keep_awake`）→ `negation_blocked`（否定／敘述，含「不／沒＋動作動詞」「甭」「免了」；先排除假觸發詞〔別的、特別、有沒有…〕；`_narrative_exempt` 例外）→ None
   - → `_read_screen_re` →「我最常聽什麼」（含「什麼」，所以在問句守門之前，只收這幾句）→ `classify_query(stage="lead")`（「我住 X」、天氣、會變的事實、查／搜尋＋問句或名詞、明說網路；只豁免問句這一關，要在 `negation_blocked` 之後；[0021](../decisions/0021-weather-answer.md)、[0023](../decisions/0023-query-routing.md)、[0024](../decisions/0024-home-city-and-answer-timeout.md)，見 G、I）→ `_route_query` → `_QUESTION_RE`（是問句 → 只有客氣請求〔可以／能不能／可不可以／能＋幫我／把…＋嗎〕去掉頭尾後再跑一次 `match()`，[0036](../decisions/0036-fastpath-coverage.md)；其餘 → None）
   - → `_r_front`（「播放」「暫停」「下一首」這類整句說法先比對）→ `_r_music_feedback`（換一首、我喜歡這首）→ `_r_music`（點歌，比對**原句**，不是 canonicalize 後的）→ `_r_tab` → `_r_project` → `_r_volume`（絕對值與相對的 `volume_step`）→ `_r_mute` → `_r_brightness` → `_r_dark` → `_r_lock`
   - → `_r_find`（`classify_query(stage="find")`）→ `_r_pick` → `_r_site` → `_r_app` → `_r_front_degree`（第一個命中的規則勝出）
   - 例外：背景有待確認的提議（`awaiting`）時，每句開頭 `task_runner.TaskRunner.take_proposal` 取走（只有緊接著的這一句能回答，逾時的作廢）。這句只有一個子句、而且 `sources.is_yes` 認得是肯定回答 → 不跑 `match()`，成一個 approve 步驟（`slow_path.approve_proposal`：核准、Chat opening 應一聲，見 agent-tasks.md L 第 5 點）；其他句子 → `TaskRunner.decline` 安靜作廢，這一句照原路走。
   - 例外：有進行中的任務（`runner.tm.active()`，`origin="chat"` 的要排出步驟後才算；好了沒連規劃中的靜默任務也算）、整句只有一個子句、而且 `query_intent.task_intent` 認得是好了沒／算了 → 不跑 `match()`，成一個 task 步驟（任務控制，見下面 4）。只有規劃中的靜默任務時說「算了」→ 把它們靜默取消（不送 UI、不寫記憶），這一句照原路走。
   - 例外：長尾回答後的待決來源在每句開頭 `sources.STORE.take()` 取走。這句只有一個子句、而且 `sources.is_yes` 認得是肯定回答 → 不跑 `match()`，直接 `open_source`（見 H）。
   - 例外：天氣冷啟動的待答在每句開頭 `weather_followup.STORE.take()` 取走。這句只有一個子句、而且 `parse_city_reply` 認得是縣市回答 → 不跑 `match()`，直接 `get_weather`（見 G）。
   - 命中 → `("fast", [子句], Match)`，各自成一步；未命中 → 併進前一個 slow 段（連續的才合併），否則新開 slow 段。
4. 建立 `ExecContext`（整句共用、不跨語句），依說話順序跑每一段：
   - **fast** → `pipeline._run_match` → `run_tool`（逐個動作）
     - `find_file` 0 筆且不是 `local_only` → `ctx.escalate` → `_escalate_to_llm`（查詢用原話＋`restore_misheard`）
       - 前景是瀏覽器 → `context_search`（不問模型）
       - 否則 → `execute_slow_path_llm(local_miss=…)`（本機 LLM 先，需要時才上雲端，見 D）；LLMError → `local_miss_reply`
     - `remember_home`（「我住 X」，已在背景記下居住地）→ `ctx.escalate`（kind chat）→ `slow_path.chat_lane`：同一步只聊天，不帶工具（見 G）
     - `web_answer` 沒有雲端（不論有沒有搜尋金鑰）→ `ctx.escalate`（kind slow）→ `_escalate_to_llm` 用 `match(answer=False)` 重比：命中就走舊路線（開網頁、找檔案），沒命中交給本機 Slow Path
   - **task** → `pipeline._task_control`：status → `chat_lane("status", board)`（看板含規劃中的靜默任務：「還在看要不要動手」；Chat 照看板實際狀態說，失敗回 `TASK_STATUS_REPLY`）；cancel → `TaskManager.cancel(最新的進行中任務)`（下一次 tick 前生效，做完的不復原）→ `chat_lane("cancelled")`（失敗回 `TASK_CANCEL_REPLY`）。不呼叫 Agent、不執行任何電腦操作。
   - **slow** → `execute_slow_path_llm`（送原句，不是 canonicalize 後的）：本機 LLM 先規劃，有雲端時只執行初級工具、其他交給雲端（`needs_cloud` 只在沒有雲端的路徑），雲端不能再用這一句前面 Fast 步驟用過的工具；沒有雲端時回錯誤，不改用本機模型聊天（見 D，[0037](../decisions/0037-three-tier-routing.md)）
     - LLMError → `_recover_slow_segment`：`match(candidates=True)` 有候選才執行，否則回「AI 無法使用」
   - 每一段做完，`TaskRunner.note_foreground` 把這一段成功的動作記進動作帳（背景任務執行前查，見 agent-tasks.md L 第 6 點）。
   - `step["status"] = _step_status`：`ctx.status` 優先，再看結果字串前綴（❌⚠️ → exec_failed、⏭️ → skipped）。
   - fast 步驟成功、沒有轉交、而且有分類結果 → `record_explicit_search`（明說範圍的找／搜尋記一筆統計，見 I）。
5. `memory.STORE.add`（原句、工具與成敗、回覆；只有 Fast 命中、沒有回話的句子也記；最多 `MEMORY_TURNS`（25 輪），程式執行期間一直保留）；這一句有 `chat_reply` 以外的操作時再 `memory.STORE.add_action`（工具歷程軌道，`origin="fast"`；`fact_summary` 用 `agent.describe` 的事實句，給 Chat 看）→ 回傳 `{stages, steps, replies, total_ms}`，有 expand 才帶。
6. `expand_reason`（聊天室主動展開，只看這一句的 ctx）：`read_screen` 成功 → screen；`ctx.ai_reply`（被採用的雲端文字）→ chat；動作數（`ctx.calls` 不含 `chat_reply`）≥ `EXPAND_MIN_ACTIONS`，或回覆總字數 > `EXPAND_REPLY_CHARS` → complex；都不是就沒有 expand。

## E. 執行

階段：執行階段（`command_worker` 執行緒）；結果顯示在桌面行程（Electron）。

`actions.run_tool` → `_dispatch`（記 `exec_ms`、`ctx.results`、`ctx.calls`）

- `control_mac_app` 開瀏覽器或編輯器 → 記下 `last_browser`／`last_editor`，成功時重置前景快取；失敗 → `ctx.failed`。
- `web_search_or_open_url`／`browser_tab`／`open_project`／`read_screen`：前置失敗就 ⏭️ 略過；對象依序是明說 → 同句剛開 → 前景 → 預設。
- `LOCAL_TOOLS`（`open_folder`、`find_file`、`federated_search`、`pick_choice`、`context_search`、`front_action`、`play_media`、`music_replace`、`music_feedback`、`music_top`、`get_weather`、`remember_home`、`web_answer`、`open_source`、`volume_step`、`keep_awake`）→ 依功能在 `find_tools`、`front_tools`、`music_tools`、`answer_tools`、`system_tools`（由 `local_actions` 登錄）。
- `front_action` → `native.py`（視窗、選單、按鈕、App 指令；最後才送按鍵，送前重讀前景 pid）。
- `read_screen` → `screencapture`；由雲端規劃（雲端路線）且 `CLOUD_VISION_ENABLED` 時，看圖走雲端；本機規劃或補救的 `read_screen` 用本機 VL。

結果 → result 事件 →（`--ui`）`ui_bus` WebSocket :8766 → `desktop/main/`（`bus.js` 是唯一持有連線與 token 的地方）：

- 角色視窗：Electron＋Live2D＋泡泡；有 expand 時，泡泡只顯示「詳細內容在對話視窗」。
- 聊天室：紀錄與開關邏輯在 `desktop/domain/chat-log.js`（只放記憶體，重開清空），視窗在 `desktop/main/windows/chat-window.js`，畫面在 `desktop/renderer/chat/chat-app.js`。這是獨立視窗，平常隱藏；隱藏時不推紀錄，展開前才補送。有 expand 時 `showInactive` 展開，無互動 20 秒（`AUTO_CLOSE_MS`）收回。
- 背景任務的 `task`／`narration` 事件也走同一條匯流排（見 [agent-tasks.md](agent-tasks.md) M）。

## F. 點歌與播放控制

階段：執行階段（`command_worker` 執行緒）；比對（`match()`）只看句子。決策見 [0019](../decisions/0019-music-play.md)。

```mermaid
flowchart TD
    MusicHit["Fast Path：_r_music 命中"] --> PlayMedia["play_media query"]
    PlayMedia -- "query 空字串" --> Favorite["music_prefs.favorite<br/>常聽的歌，不連網"]
    PlayMedia --> Correct["拼音矯正 correct"]
    Correct --> Cache{"queries 快取<br/>30 天內或 pinned"}
    Cache -- "命中" --> OpenVideo
    Cache -- "沒有" --> Search[["youtube_client.search<br/>InnerTube 一般搜尋＋YouTube Music 並行，YT_TIMEOUT_S"]]
    Search -- "挑到" --> OpenVideo["open_music_video<br/>找 list=RD 分頁改網址，沒有才開新分頁"]
    Search -- "兩邊都沒有可播的" --> SearchPage["⚠️ 開搜尋頁"]
    Favorite --> OpenVideo
    OpenVideo --> Record["寫 play 事件、videos、terms、快取"]
```

**點歌 `play_media(query)`**

1. 資料庫還沒準備好（`MUSIC_DB.conn()` 是 None）：跳過矯正、快取與寫入，照常搜尋播放。
2. 矯正（`music_prefs.correct`，每次改寫寫一筆 `correct` 事件）→ 快取。`query` 空字串＝常聽的歌，沒有紀錄回 ⚠️。
3. 沒命中快取：InnerTube 兩邊並行、共用同一個截止時間；YouTube Music 第一筆通過接受規則才採用，再挑官方 MV（`source`＝mv／ytm）；只說歌手（YouTube Music 回歌手卡片）播卡片第一首（ytm）；否則播一般搜尋第一筆（web）。InnerTube 沒有可播的結果就開搜尋頁（page，回 ⚠️，另寫 `fallback` 事件，失敗分類在 `source` 欄位）。InnerTube 回 4xx 只標記 `clientVersion` 需要更新。
4. 開啟成功後寫 `play` 事件，更新 `videos`、`terms`、快取。結果字串前綴照紅線 11（✅ 播放、⚠️ 退回搜尋頁、❌ 開啟失敗）。

**播放控制（`front_action`：play_pause、next_track、prev_track）**

- 前景是 Music／Spotify／YouTube 分頁：照 `app_shortcuts` 的綁定（Music／Spotify 用 App 指令，YouTube 按播放器按鈕）。「暫停」「繼續」帶方向（已是目標狀態回 ✅ 不動作），單說「播放」「播放暫停」是切換。
- 其他前景 → `_background_control`，依序嘗試，前一個成功就停：
  1. Safari 最近使用的視窗目前顯示的是 YouTube 影片分頁 → 輔助使用 API 按該視窗的播放器按鈕（`source=ax`）
  2. Safari 任何視窗任何分頁是 YouTube 影片 → 送媒體鍵（`source=mediakey`，只有 play／next／previous）
  3. 都不成立 → ⚠️「找不到正在播放的音樂」
- 成功後 `_record_control` 寫 next／prev／pause／resume 事件（toggle 與「已經是這個狀態」不寫）；播放後 30 秒內的 next 會讓該影片扣 0.3 分。

**回饋**：換一首（`music_replace`）改播同一次搜尋的下一個候選並釘選；喜歡／不要再放（`music_feedback`）讀 Safari 音樂分頁目前的 videoId；我最常聽什麼（`music_top`）把前 5 名放進 `ctx.replies`。這幾個都不連網、不呼叫 LLM。

**定時整理**：`MusicMaintenance` 的計時器執行緒（`MAINT_POLL_S` 檢查一次）到期（啟動時一次、之後每 `MUSIC_MAINT_INTERVAL_S`）就把 `QueuedJob` 排進指令佇列，由 `command_worker` 做 `terms` 衰減與刪除；做完另開短命執行緒抓兩個首頁的 `clientVersion`（只做網路），結果再排回佇列寫入 `maintenance` 表。寫資料庫的永遠只有 `command_worker`。

## G. 天氣

階段：執行階段（`command_worker` 執行緒）；比對（`match()`）只看句子，產生 `get_weather(city, day, part)`（「我住 X＋天氣」另帶 `set_home`）或 `remember_home(city)`。決策見 [0021](../decisions/0021-weather-answer.md)、[0024](../decisions/0024-home-city-and-answer-timeout.md)。

```mermaid
flowchart TD
    WeatherHit["Fast Path：classify_query 判成天氣<br/>query_intent._weather，answer_mode_of＝answer"] --> HasCity{"句子有縣市？"}
    HasCity -- "有" --> Record["記一筆 weather_queries<br/>帶 set_home 時也寫 profile.home_city"]
    HasCity -- "沒有" --> Home{"profile.home_city"}
    Home -- "有" --> HasKey
    Home -- "沒有" --> DefaultCity{"default_city"}
    DefaultCity -- "有" --> HasKey
    DefaultCity -- "冷啟動" --> AskCity["⚠️ 請使用者說縣市（不連網）"]
    AskCity --> Pending[("weather_followup.STORE.put(day, part)")]
    Pending -. "下一句只說縣市（60 秒內）" .-> Record
    Record --> HasKey{"有 CWA_API_KEY？"}
    HasKey -- "有" --> Cwa[["氣象署 F-C0032-001"]]
    HasKey -- "沒有" --> OpenMeteo
    Cwa -- "成功且有這個時段" --> Template["套固定模板＋標示來源"]
    Cwa -- "失敗／逾時／沒有這個時段" --> OpenMeteo[["Open-Meteo"]]
    OpenMeteo -- "成功" --> Template
    OpenMeteo -- "失敗／逾時" --> NoData["❌ 查不到（不開網頁）"]
    Template --> Reply["✅ ctx.replies 泡泡"]
```

- 預設縣市：居住地 `profile.home_city` → 最近 90 天明說次數最多（同票取最近）→ 全部歷史 → 冷啟動。用預設補上的縣市不記。`step["weather"]` 記 `default`（`home`／`stats`）。
- 居住地只記使用者明說的（`source`：`said`＝我住 X、`cold_start_reply`＝冷啟動後回答的縣市），再說一次就覆寫；只在本機，不送雲端、不進對話記憶。
- 冷啟動接續：待答在每句開頭取走，下一句不是縣市回答（或有兩個以上子句、超過 60 秒）就作廢。
- 「我住 X」（`remember_home`）：寫居住地與統計，結果行只進 log；接著 `slow_path.chat_lane` 只聊天。有雲端走前景 Chat（不帶工具，note 是敘事句「它已經默默記下使用者住在…」）；沒有雲端、熔斷、`length` 或雲端沒給文字回固定句，不呼叫本機模型（[0037](../decisions/0037-three-tier-routing.md)）。資料庫還沒準備好：回 ⚠️，不說已記住。
- 氣象署的 36 小時資料在凌晨問明天、中午問明晚時沒有那個時段，視同失敗改查 Open-Meteo。
- 錯誤只留分類（timeout、network、http_NNN、bad_json、bad_format、no_data），不含金鑰、網址與回應內容；每個來源各自逾時 `WEATHER_TIMEOUT_S`。
- 資料庫還沒準備好：明說縣市照常回答、不記；沒說縣市當冷啟動。

## H. 長尾回答與來源追問

階段：入口由比對階段（純函式）或雲端規劃決定；搜尋、回答與來源追問是執行階段（`command_worker` 執行緒）。決策見 [0022](../decisions/0022-web-answer.md)、[0023](../decisions/0023-query-routing.md)。

兩條入口：會變的事實與查／找＋問句由 Fast Path 直接產生 `web_answer`（不經規劃）；其他問句在本機 LLM 沒有完整做完（有雲端時本機只做初級工具，`slow_path.local_primary`）之後，由 `cloud_lanes`（只看原句）的 answer 線或背景 Agent 選（Agent 沒明說要開的開網頁類一律改成 `web_answer`）；同一句已經開過搜尋頁時 `web_answer` 被封鎖（網路查詢類算同一個工具）。`match()` 不看金鑰，缺金鑰怎麼退回由 `web_answer` 執行時決定（見 I）。

```mermaid
flowchart TD
    FastHit["Fast Path：會變的事實、查／找＋問句"] --> Brave
    Question["Fast Path 沒命中、守門沒擋的問句<br/>本機不是只做初級工具就交給雲端"] --> Lanes{"cloud_lanes"}
    Lanes -- "原句是會變的事實（answer 線）" --> Brave
    Lanes -- "其他" --> AgentPlan[["背景 Agent 規劃（工具含 web_answer）<br/>空計畫且是會變的事實：agent_fallback 補 web_answer"]]
    AgentPlan -- "web_answer 或開網頁類" --> Validate{"validate_calls：查與開（explicit_open）"}
    Validate -- "原句明說要開" --> OpenPage["web_search_or_open_url → 開 Google 頁"]
    Validate -- "沒明說要開" --> Brave[["Brave 搜尋，只送 query（原句有「最近／今天／今年…」時加 freshness；近期沒結果就不過濾再搜一次）"]]
    Brave -- "失敗／逾時／沒有結果" --> Fallback["⚠️ 開 Google 搜尋頁"]
    Brave -- "摘錄" --> Answer[["第二次雲端呼叫（不帶工具）：依摘錄回答 1～2 句"]]
    Answer -- "失敗／逾時／查不到／被 max_tokens 截斷" --> Fallback
    Answer -- "答案" --> Reply["✅ 答案＋要打開來源嗎？<br/>前景放 ctx.replies；背景任務由旁白直接送"]
    Reply --> Sources[("sources.STORE：第一筆網址")]
    Sources -.-> Next{"下一句"}
    Next -- "單一子句且是「好／要／打開來源」，60 秒內" --> OpenSource["open_source：開第一筆來源（不呼叫任何模型）"]
    Next -- "其他任何一句／過期" --> Discard["作廢"]
```

- 待決來源在每句開頭 `sources.STORE.take()`（取走就清掉），所以下一句不是肯定回答就作廢；沒有待決時，「好」照平常的路由走。
- 摘錄只在這次呼叫的記憶體裡：不寫 log、不進資料庫與對話記憶；送雲端的只有標題、摘要與網頁日期（`date` 屬性，Brave 的 `page_age`；XML 跳脫、不含網址）。回答那次推理照雲端設定（`low`），`max_tokens`＝`WEB_ANSWER_MAX_TOKENS`（4096），逾時是雲端共用的保險逾時 `CLOUD_SAFETY_TIMEOUT_S`（60 秒）。逾時不熔斷（meta `breaker`＝`skipped`），下一句照常走雲端；連線失敗、429、5xx 照舊熔斷（[0024](../decisions/0024-home-city-and-answer-timeout.md)、[0037](../decisions/0037-three-tier-routing.md)）。
- 延遲與錯誤分類記在 `step["web"]`（`search_ms`、`results`、`freshness`、`fresh_retry`、`answer_ms`、`cloud`（含 `finish_reason`）、`error`），寫進 `commands.jsonl`。

## I. 查詢路由與聯合搜尋

階段：分類 `query_intent.classify_query` 是比對階段（純函式），Fast Path 用它決定路線；聯合搜尋與統計是執行階段（`command_worker` 執行緒）。決策見 [0023](../decisions/0023-query-routing.md)。

```mermaid
flowchart TD
    Classify["classify_query"] -- "明說網路" --> WebSearch["web_search_or_open_url／context_search"]
    Classify -- "本機證據" --> FindFile["find_file 等（0005）"]
    Classify -- "天氣" --> Weather["get_weather"]
    Classify -- "會變的事實、查／找＋問句" --> Keys{"web_answer：金鑰"}
    Keys -- "兩把都有" --> BraveAnswer[["Brave＋雲端回答（H）"]]
    Keys -- "只有雲端" --> GooglePage["⚠️ 開 Google 搜尋頁<br/>web_fallback=no_search_key"]
    Keys -- "沒有雲端" --> Escalate["_escalate_to_llm：match(answer=False) 舊路線或本機 AI"]
    Classify -- "查／找＋名詞、沒有證據" --> Federated{"federated_search"}
    Federated -- "前景是詞庫網站／同句剛開瀏覽器" --> ContextSearch["context_search"]
    Federated -- "U8 偏本機且路徑還在" --> Reveal["Finder 顯示記錄的路徑"]
    Federated -- "U8 偏網路" --> ContextSearch
    Federated -- "其餘" --> Parallel["mdfind ∥ Brave（沒有金鑰＝一筆 Google 搜尋）"]
    Parallel -- "只剩 1 筆，或本機 1 筆＋只有 Google" --> Direct["直接執行"]
    Parallel -- "多筆" --> Choices[("choices 清單：本機 ≤ 3＋網路 ≤ 2")]
    Choices -. "第 N 個／點選" .-> Pick["pick_choice：本機顯示，網路用瀏覽器開；記 picked"]
```

- **統計** `search_terms`（`data/music.sqlite3`）：只記 picked（從清單選的那一邊，本機連同路徑）與 explicit（Fast Path 成功、明說範圍）。網路不記網址。`lean` 要同一個詞 90 天內同一邊 ≥ 2 次、另一邊 0 次才直接執行，沒達門檻的只決定清單順序。資料庫還沒準備好時當成沒有歷史。
- **不寫進紀錄的**：Brave 的標題與網址只在記憶體的清單裡（60 秒）。log 的清單行只寫「（網路）」，`commands.jsonl` 不寫 `choices`，`step["federated"]` 只記筆數、毫秒、lean、錯誤分類。

## J. 量測鏈

階段：STT 執行緒編號、`command_worker` 執行緒寫入。

語音指令的 latency 與 commands 紀錄以 `utt_id` 對應：`SttClient` 編號 → `SpokenCommand` 帶進佇列 → `command_worker` 寫入。改這條鏈時要保持。

## N. 桌面端事件流

階段：`ui-bus` 執行緒（後端）、桌面行程（Electron 主程序與兩個畫面行程）。決策見 [0012](../decisions/0012-chat-window-expand.md)、[0014](../decisions/0014-desktop-layers.md)。

`--ui` 時，後端事件經 `ui_bus` 送到 `desktop/main/bus.js`（唯一持有 token 與連線的地方），主程序再用 IPC 轉給角色視窗與聊天室；使用者打字或點選反方向送回後端。

```mermaid
sequenceDiagram
    participant Back as 後端（command_worker／agent-N／旁白執行緒）
    participant UiBus as ui_bus :8766
    participant Main as desktop/main（bus.js、index.js）
    participant ChatWin as chat-window.js＋domain/chat-log.js
    participant Role as 角色視窗（renderer/role）
    participant ChatView as 聊天室畫面（renderer/chat）
    UiBus->>Main: hello（連線後第一則，帶 paused）
    Back->>UiBus: publish(partial／executing／result／task／narration…)
    UiBus->>Main: WebSocket（每個連線有上限的佇列，滿了丟最舊的）
    Main->>Role: IPC bus（泡泡、動作；有 expand 時泡泡只提示看聊天室）
    Main->>ChatWin: handleBus → chat-log.handle
    ChatWin->>ChatView: 有 expand：showInactive＋chat-show（不搶焦點）
    ChatWin->>ChatView: chat-state（只在顯示時推；隱藏時展開前才補送）
    ChatView->>Main: chat:send（只認自己的 webContents、長度檢查）
    Role->>Main: send（command／choose／wake／pause／quit）
    Main->>UiBus: bus.send（只送 UI_MESSAGE_TYPES 白名單）
    UiBus->>Back: parse_ui_message → CommandRouter.on_ui_message → 指令佇列
```

- 合約（訊息型別、`expand` 原因、`narration` 場景、`task` 狀態）在 `desktop/shared/contract.js`，後端是來源，`tests/unit/repo/test_ui_contract.py` 比對兩邊。
- 聊天室主動展開沒人理會時，由主程序每 0.5 秒的 `cw.tick()` 收回；`task` 事件在聊天室顯示任務狀態列（等點頭的提議顯示「等你點頭：計畫」），終態保留一段時間後移除。
- 主程序把每則事件的收到時間與畫面套用時間寫進 `ui.jsonl`（`telemetry.js`），用 `run_id` 與後端的 latency／commands 紀錄對應。

