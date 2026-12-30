# 程式守則與常見修改

「快」「準」兩組守則是本專案的紅線，**現行規則以本檔為準**；背後的實測與理由見 `docs/decisions/`（ADR 只記理由，[0031](../decisions/0031-adr-rationale-only.md)；先看[索引](../decisions/README.md)）。兩者衝突時準確優先，但不能讓 Fast Path 退化成要等雲端。

## 「快」的守則

1. **能用規則解決就不要問模型。** 新增常見指令先加 Fast Path（`fast_path.py` 的 `_r_*`），不是加 LLM 工具。Fast Path 不碰網路、不碰模型。
2. **不要破壞 prefix cache。** `CHAT_SYSTEM_PROMPT`、`AGENT_SYSTEM_PROMPT` 與 `TOOLS_SCHEMA`（`agent_tools`）是快取前綴，必須逐字穩定；每個平台一份，Windows 版只差平台用語，改一份就要改另一份（[0047](../decisions/0047-windows-prompts-and-capture.md)）。動態資訊（本機搜尋結果、名稱對照、前景 App、最近對話）放 **user 訊息**，不要塞進 system 或 tools。
3. **不要增大 `TOOLS_SCHEMA`。** 每個工具都會增加每次請求的 prefill。工具描述保持短。
4. **模型呼叫一律走 `cloud_client.chat`**：它處理錯誤分類與熔斷。不要自己 `urlopen`。沒有本機 LLM（[0042](../decisions/0042-single-route-chat-agent.md)）。
5. **沒有雲端時要優雅降級**：Fast Path 照常；slow 段走 `pipeline._no_cloud`（有 Fast 候選才執行，其餘回 `slow_path.NO_CLOUD_REPLY`）。熔斷期間不重試。退回鏈見 [slow-path.md](../flows/slow-path.md) D。
6. **`completeness.classify` 與 `catalog` 會在收音熱路徑上被呼叫**，不可在裡面做 `mdfind`、子程序或網路 IO。已安裝 App 清單在 `main.py` 啟動時先掃、`process_voice_command` 開頭檢查，過期由背景執行緒重掃，單句不等（[0043](../decisions/0043-osapi-platform-layer.md)）。
7. **改 Fast Path 規則會連動端點偵測**：`classify` 用 `FastPathMatcher` 判斷句子是否完整，命中越多、收句越早（靜音 0.35 秒）。新增規則後要跑 `tests/unit/stt/test_completeness.py`、`tests/unit/stt/test_endpoint.py`；擔心截斷句子時調 `config.py` 的 `EP_*`，並附實測依據。
8. 外部指令都有逾時（`_run(..., timeout)`）：`mdfind` 3 秒（Windows 是索引加掃描合計 3 秒）、`osascript` 取決於場景。新增子程序呼叫必須設逾時。
9. 指令是**單執行緒依序**執行（`command_worker`）；同步操作會擋住下一句，所以不要加長時間阻塞，必要時設短逾時。背景 Agent 任務在 `task_runner` 的 `agent-N` 執行緒跑，資源鎖（apps、browser、screen、system）只在任務之間互斥，前景句子用 `foreground()` 讓位（[0039](../decisions/0039-chat-agent-dual-track.md)）。
10. 量測用既有工具：`step["ms"]`、`stages`、`logs/runtime/latency.jsonl`（收音計時）、`logs/runtime/commands.jsonl`（指令路由與各步 ms）、`scripts/stt_bench.py`（`list` 一覽、`report` 比較）、`scripts/ui/ui_perf.py`；log 結構見 README「Logs」，`python scripts/log_view.py` 一行一筆檢視 runtime 紀錄；語音指令的 latency 與 commands 以 `utt_id` 對應（`SttClient` 編號 → `SpokenCommand` 帶進佇列 → `command_worker` 寫入），改這條鏈時要保持。**效能主張要有實測數字**，不要憑感覺。
11. **前景視窗只在執行階段讀，而且用到才讀**（`exec_context.front_context`／`front_app`／`front_site`，同句快取）：`match()` 與 `completeness` 不得讀。只需要 App 用 `lsappinfo`（實測約 11 ms）；瀏覽器網址要 `osascript`（Safari 實測約 170–230 ms），只有站內搜尋與需要網站的快捷鍵才問。
12. **單一路線：Fast Path → 前景 Chat 回話 → 背景 Agent 判斷要不要動手**（[0042](../decisions/0042-single-route-chat-agent.md)）。Fast Path 沒命中的段沒有前置分流：`slow_path.execute_slow_path` 先呼叫一次 Chat（不帶工具），再把原句與回話交給 `runner.launch`；本機搜尋 0 筆的轉交（`local_miss`，[0023](../decisions/0023-query-routing.md) U4）走同一條。工具只由 Fast Path 與 Agent 呼叫；Agent 的完成與否只由 Hook 依工具結果決定，旁白不能謊稱已執行（[0039](../decisions/0039-chat-agent-dual-track.md)）。看畫面只由 Agent 做，看到與查到的內容由 Chat 轉述（失敗送原文）。`match()`、`classify_query`、`completeness` 都不碰雲端。雲端長度由 token 上限控制，時間只有 `CLOUD_SAFETY_TIMEOUT_S` 60 秒保險逾時，**逾時不熔斷**；連線／429／5xx 熔斷 30 秒，401／403 本次執行停用（[0037](../decisions/0037-three-tier-routing.md)）。**沒有金鑰、`CLOUD_ENABLED=False`、`AI_API_URL` 不是 https 時，網路請求 0 次、不建立任務**（`tests/flow/slow/test_route_slow.py`、`tests/flow/agent/test_route_tasks.py`）。
13. **雲端提示詞分兩組**（[0039](../decisions/0039-chat-agent-dual-track.md)）：前景 `CHAT_SYSTEM_PROMPT`（第三人稱純敘事、傲嬌中二，見 [chat-prompt.md](chat-prompt.md)）不帶工具；背景 `AGENT_SYSTEM_PROMPT`＋`agent_tools`（電源與深色模式拆開，`origin="chat"` 看不到電源工具；另有不在 `TOOLS_SCHEMA` 的 `front_action`、`site_search`，見「準」第 19 條）。
14. **金鑰**：只在 `cloud_client` 讀（`config.env_value`）、只放 Authorization header；不得寫進 `os.environ`（`services.py` 會把它傳給子程序）、不得進任何紀錄或錯誤訊息（錯誤只記 `HTTP 401`／`timeout` 這類分類，不記回應內容）。Cloudflare 會擋 `Python-urllib` 預設 User-Agent（403 error code 1010），所以送 `CLOUD_USER_AGENT`。
15. **雲端回覆不可謊稱已執行**：前景 Chat 不帶工具，完成與否只由 Hook 依工具結果決定（[0039](../decisions/0039-chat-agent-dual-track.md)）；Chat 與旁白的文字被 `slow_path.claims_done` 判定為完成宣稱、或承諾的動作（`slow_path.promised_tools`）不在這一句／這個任務的 calls 裡，就換成固定句。順序見 [slow-path.md](../flows/slow-path.md) D 與 [agent-tasks.md](../flows/agent-tasks.md) M。
16. **同一句 fastpath 用過的工具雲端不能再用**（`slow_path.fastpath_tools`，成功或失敗都算；網路查詢類 `web_search_or_open_url`、`site_search`／`context_search`、`federated_search`、`web_answer` 算同一個）：在 `validate_calls(blocked=…)` 擋下、記 `step["cloud_blocked"]`，user 訊息告訴模型哪些已用過。雲端工具清單維持固定，不每句縮減（前綴快取）。不跨句（「再往下滑」是有意重複）。
17. **記憶只放 user 訊息**，不放 system（`memory.STORE` 三條：對話記憶 `MEMORY_TURNS` 25 輪，程式執行期間一直保留，只給「它」的對象 `targets()`，只看 `WAKE_SESSION_S` 內，不送雲端；Chat 讀 Chat 對話軌道與工具歷程軌道；Agent 讀 `render_agent`，不含 Chat 的回覆與旁白，例外是前景對**這一句**的回話，放在 user 訊息的「前景剛說的話」）；不記完整路徑、網址、截圖（本機工具只記名稱）。送雲端的內容範圍見 README「雲端模型」；要擴大（例如加傳視窗標題、檔案路徑）先問使用者。
18. **proxy 有回應快取**：LiteLLM 對相同請求逐字回傳同一份答案（實測 1323→426→400 ms、內容完全相同，連「講個笑話」都會是同一個）。日常使用維持快取；**實測、A/B 比較必須開 `config.CLOUD_NO_CACHE`**（請求 body 帶 `cache:{no-cache:true}`；header 的 Cache-Control 無效），`tests/real/test_cloud_live.py` 已自動開。

## 「準」的守則

1. **安全守門在 Fast Path 最前面**（`negation_blocked`、`_QUESTION_RE`）：否定（不要／別…，「不／沒」直接接動作動詞、「甭」、整句「免了」也算）、敘述（昨天／剛剛／…了）、提問句一律不走 Fast。唯一例外：`找昨天下載的 PDF` 的「昨天」是檔案時間條件（`_narrative_exempt`）。放寬守門前先想誤觸發案例。守門只限制 Fast Path；沒命中的句子由前景 Chat 回話、背景 Agent 判斷要不要動手（[0038](../decisions/0038-negation-scope.md)、[0042](../decisions/0042-single-route-chat-agent.md)）。
   - 假觸發詞（`_PSEUDO_NEG_RE`：別的、特別、區別、分別、告別、有沒有、沒關係）先排除再找否定詞；問法（要不要、能不能）、「別人」（轉述）、「別忘」（提醒）不加進去。
   - 否定範圍在「了＋請求詞（把／幫我／幫忙／請／給我）」結束（`split_clauses` 的 `_split_scope`），而且前半句要被擋才切；切開的後半句 Fast 沒命中就走一般的 slow 段。
   - `_NEG_RE` 依開頭字分組寫（「不」開頭一組、「沒」開頭一組…），不要照字面一條條列：熱路徑實測慢 5 倍。
   - 守門前只放行窄的「否定即指令」（`_r_negated_command` 的 `_NEG_COMMANDS` 表：不要靜音了、螢幕不要那麼亮、聲音不要那麼大、不想用深色模式、電腦先不要睡）。
   - 提問守門唯一的客氣請求例外（`_r_polite`，[0036](../decisions/0036-fastpath-coverage.md)）：句首「可以／能不能／可不可以／能」＋「幫我／幫忙／麻煩／請／把」、句尾「嗎」，去掉頭尾後整句命中其他規則才算，去掉之後照常過守門；「可以打開 Chrome 嗎」「你會開 Safari 嗎」「可以存檔嗎」仍是問句。
   - **沒命中的否定、敘述、提問**：有雲端時跟其他句子一樣走 Chat＋Agent，由 Agent 判斷不動手（提示詞規則 8），Chat 的完成宣稱（`claims_done`）換成固定句；沒有雲端時不執行，回固定句。Agent 誤執行的數字用 `python bench/chat_dispatch.py l2` 量，不要在 slow 段加規則守門（[0042](../decisions/0042-single-route-chat-agent.md)）。
2. **`validate_tool_call` 是唯一的信任邊界**：未知工具／參數、缺必填、型別錯、enum 不符一律拒絕；App 名稱必須在詞庫或已安裝清單；專案只能從白名單解析；editor 必須是編輯器類 App。**LLM 編出來的名稱不能直接拿去 `open -a`。**
3. **LLM 看不到的工具要保持看不到**：`browser_tab`、`open_folder`、`find_file`、`pick_choice`、`context_search`、`front_action`、`play_media`、`volume_step`（及 `music_replace`、`music_feedback`、`music_top`）刻意不在 `TOOLS_SCHEMA`（加了會誤判，例如「開深色模式」→ `toggle_dark_mode`）。本機工具登錄在 `actions.LOCAL_TOOLS`（由 `local_actions` 登錄）。例外只有雲端（「準」第 19 條）。
4. **搜尋意圖守門**（`_search_intent_error`）：句子沒有「搜／查／找／天氣…」等字，LLM 的 `web_search_or_open_url` 會被拒絕（防模型對糾正句亂開搜尋頁）。
5. **範圍判斷順序固定**（`domain.resolve_intent`）：網頁範圍詞 → 專案 → 資料夾 → App → 即時資訊 → 檔案 → 預設。**本機優先**。查詢句先經 `query_intent.classify_query`（[0023](../decisions/0023-query-routing.md)）：明說網路 → 網頁；有本機證據 → 本機；會變的事實、查／找＋問句 → `web_answer`；沒說範圍的找／搜尋／查 → 聯合搜尋（`federated_search`）；「找我的 X」0 筆才轉交 Chat＋Agent。判斷結果寫入 `step["intent"]`，錯判時從這裡追查。
6. **找檔案的安全規則不可放寬**：預設只「在 Finder 中顯示」，使用者明說「打開」才開檔；`DANGEROUS_EXT` 與無副檔名的可執行檔一律只顯示（開檔等於執行）；搜尋只限家目錄、排除 `~/Library`、隱藏資料夾、`node_modules`、`.app` 內部、符號連結逃出家目錄的結果。Windows 反過來用白名單，只開詞庫 `file_kinds` 的類型，搜尋、顯示、開檔都核對最終路徑（`windows/files.py`，[0046](../decisions/0046-windows-file-search.md)）。
7. **多筆結果**：`pick_choice` 檢查 `list_id`、TTL、序號範圍；新搜尋取代舊清單。
8. **模糊比對只用在拉丁字母名稱**（門檻 0.80、前兩名差 < 0.05 視為歧義、長度 ≥ 5）；中文差一字常是另一個詞，不做模糊。歧義時 Fast 不執行，只在沒有雲端的補救路徑（`pipeline._no_cloud`）當候選。
9. **高風險動作維持窄入口**：睡眠只接受固定句「讓電腦睡眠」；鎖定螢幕、深色模式各有嚴格 regex。
10. **前置步驟失敗要略過依賴它的步驟**（`ExecContext.failed`：開瀏覽器失敗 → 略過搜尋／分頁／讀畫面）。
11. **看畫面不能讓模型編內容**：Agent 沒規劃 `read_screen` 的「看畫面」說法由 `slow_path.agent_fallback`（`_is_look_at_screen`）補上；看到的內容當成事實交給 Chat 轉述，Chat 失敗才送原文。Windows 截不到指定的視窗就回報原因，不改截整個螢幕、不送圖片（[0047](../decisions/0047-windows-prompts-and-capture.md)）。
12. **誠實回報**：結果字串前綴 ✅／❌／⚠️／⏭️ 決定 step status（`_step_status`），UI 依此顯示。不要把失敗寫成 ✅。
13. 給 Fast Path 的 `canonicalize_clause` 只用在比對；**送給 LLM 的永遠是原句**（填充詞要留給模型判斷語氣）。
14. `ExecContext` **不跨語句**；要跨語句的狀態（如選擇清單）放在獨立的 store。
15. 桌面角色匯流排：只綁 127.0.0.1、連線需 token 且不得帶 `Origin`（擋網頁）、UI 訊息一律經 `parse_ui_message` 驗證。Electron 的 `app://` 只經 `resolveAppFile` 白名單。這些不要放寬。聊天室視窗同理：有自己的預載腳本（不開放 menu、拖曳、穿透）、送出的文字經主程序驗證且只能是 `command`、IPC 只認自己的 webContents、CSP 不放 `unsafe-inline`／`unsafe-eval`、紀錄不寫硬碟。**主動展開一律 `showInactive()`，不得搶焦點**（前景 App 會決定 `front_action`、分頁、看畫面的對象）；`result.expand` 是選用欄位，沒有就不帶。
16. **對象的優先順序固定**：句子明說的 → 同句剛開的（`last_browser`／`last_editor`）→ 前景視窗 → 預設。前景讀不到就退回預設，不猜。桌面角色自己在前景時，macOS 當成讀不到；Windows 改用它後面第一個沒縮小的視窗，那個視窗是置頂或被對話框擋著就當成讀不到，送按鍵前要確認對象真的在最前面（[0050](../decisions/0050-windows-own-window-front.md)）。
17. **常用功能只走 `front_action`，以底層直接執行為主**（`native.py`，對前景 App 的 pid 下指令，不經鍵盤與輸入法）：
   - 詞庫 `app_shortcuts` 的每個綁定擇一：`window`（關閉鈕／最小化／全螢幕屬性）、`path`（依選單標題，各語言名稱並列）、`char`＋`mods`（依快捷鍵找 App 自己的選單項目，和介面語言無關）、`button`（視窗裡說明文字符合的按鈕，例如 YouTube 播放器）、`script`（App 自己的指令，例如 Music 的 playpause）。
   - 找不到選單項目才送按鍵（`code`），送之前重讀前景確認 pid 沒變；**送按鍵只允許 ⌘ 組合鍵與翻頁鍵**（實測注音輸入法會吃掉 ⌃` 與單一字母鍵）；唯一的例外是系統媒體鍵（`native.post_media_key`，只允許 play／next／previous），只在播放控制鏈最後一步、而且 Safari 有 YouTube 影片分頁時才送（[0019](../decisions/0019-music-play.md)）。
   - Windows 的按鍵白名單在 `windows/uia.py`（[0044](../decisions/0044-windows-front-action.md)），詞庫寫在 `windows` 欄位；新增按鍵要先確認不是結束程式、刪除或打字，送之前的確認不可省略。
   - Windows 的音樂只用 `windows/media.py` 的系統播放控制（[0045](../decisions/0045-windows-browser-and-music.md)）：不送切換、不送媒體鍵；不確定是哪個來源、哪一首就不動作、不寫偏好。
   - 功能不支援目前的 App 時什麼都不做（有 fallback 才執行原動作）。不做任意打字、不在終端機輸入指令；結束程式、刪除類不放進表。`step["context"]` 只記 App、host 與做法（`method`）。
18. **「它／剛剛那個」的對象守門**（`slow_path.target_error`）：句子有代名詞而模型決定了 App／專案時，對象必須出現在本句，或最近幾輪（`memory.STORE`）／同句前面步驟成功的操作裡，否則拒絕。`剛剛`開頭的說法（「把剛剛開的關掉」）Fast Path 不接，由 Agent 判斷，對象一樣要過這道守門。
19. **雲端也不能繞過任何守門**：雲端的 `tool_calls` 走 `validate_calls`（`validate_tool_call` → 對象守門 → 搜尋意圖守門 → 本機優先導向）；`LOCAL_TOOLS` 對雲端同樣看不到，**唯二例外**（2026-11-17 使用者同意）是 `cloud_client.CLOUD_ONLY_TOOLS`：`front_action(id)`（id 限詞庫有說法的常用功能、不收 `fallback`；句子有「關掉／關閉／退出…」時不得是 `minimize`〔`_CLOSE_RE`〕，「收起來」最小化可以）與 `site_search(query)`（過搜尋意圖守門與本機導向後換成 `context_search` 執行），驗證用 `cloud_client.agent_schemas`（順序見 [slow-path.md](../flows/slow-path.md) K）。
20. **開網站的放行是「只放寬、不改變既有結果」**：`_search_intent_error` 原本會拒絕的 `web_search_or_open_url`，只有同時符合（句子沒有搜尋字詞、不是資訊提問、有開啟動詞、只明說一個詞庫網站〔名稱／別名，「YouTube Music」不算〕、query 的網域屬於該網站）才放行，而且**改成網站首頁**（不用模型給的網址，避免深層連結）；原本放行的（有搜尋字詞、字面網址）原樣不動。
21. **天氣直接回答**（理由見 [0021](../decisions/0021-weather-answer.md)、[0023](../decisions/0023-query-routing.md)、[0024](../decisions/0024-home-city-and-answer-timeout.md)）：
   - 一句話只有一種結果：開網頁或直接回答，由 `query_intent.answer_mode_of` 依原句決定（`fast_path.answer_mode` 是它的包裝），LLM 不決定；明說要看畫面（瀏覽器、上網、google 一下、在 X 搜尋…）→ 開網頁，兩種線索同時出現時開網頁優先。「搜尋台北天氣」「找台北天氣」是回答。
   - 窄規則 `query_intent._weather`（`classify_query(stage="lead")`，見 [main-flow.md](../flows/main-flow.md) C、G）整句符合才命中，產生 `get_weather(city, day, part)`；strong 主題（天氣、會不會下雨、下雨嗎、下雨機率、氣溫、溫度）單獨就算，weak（幾度、多少度）要同時說縣市或時間；「下雨」一定要帶疑問。句首可以先有語氣詞（那麼、好那、那、好、嗯、欸、對了），但後面一定要接幫我、查／告訴我、縣市或時間；「我住 X」後面接天氣也收（另說了不同縣市就不收）。不收：打開天氣、天氣之子、今天天氣好熱、兩個不同的縣市或時間、超過 36 小時。
   - 規則在 `negation_blocked` 之後，只豁免提問這一關；否定、敘述照舊擋下、不呼叫任何模型。`match()` 不碰網路、資料庫、子程序，也不看金鑰。
   - 來源：有 `CWA_API_KEY` 先查氣象署，沒有金鑰、失敗、逾時或缺時段改查 Open-Meteo，各自逾時 `WEATHER_TIMEOUT_S`；兩個都失敗回 `❌ 查不到`，**不開網頁**。不經過 LLM，回覆結尾標來源。
   - 沒說縣市時的預設順序：明說 → 居住地 `profile.home_city` → 統計常問（`weather_prefs.default_city`）→ 冷啟動（`COLD_START_MESSAGE`）。只記句子明說的縣市，用預設補上的不記。
   - 冷啟動接續：`weather_followup.STORE` 只放記憶體 60 秒、每句開頭 `take()`；緊接著的那一句只有一個子句、`parse_city_reply` 認得是縣市回答時，接著回答原本的 day／part 並記成居住地。待答狀態由 pipeline 判斷，不放進 Fast Path 規則。
22. **長尾回答 `web_answer` 的啟用與退路**（理由見 [0022](../decisions/0022-web-answer.md)、[0023](../decisions/0023-query-routing.md)、[0024](../decisions/0024-home-city-and-answer-timeout.md)）：
   - `AI_API_KEY` 與 `BRAVE_API_KEY` 都有 → `web_answer`；有雲端、沒有搜尋金鑰 → 開 Google 搜尋頁並回 ⚠️（`step["web_fallback"]="no_search_key"`）；沒有雲端（不論有沒有搜尋金鑰）→ 與沒有這個功能時逐字相同（`ctx.escalate` 後 `match(answer=False)` 重比）。
   - 會變的事實（人物、新聞、比分賽果、營業時間、價格）一律查證，不憑記憶回答：原句符合 `query_intent.verify_query`、不是否定或敘述，而背景 Agent 第一份計畫是空的時，由 `slow_path.agent_fallback` 補 `web_answer`。
   - 摘錄是不可信的資料：放在 user 訊息的 `<search_results>` 並跳脫，回答那次不帶工具。任何一步失敗（搜尋、雲端、被截斷、摘錄沒有答案）都退回開 Google 搜尋頁並回 ⚠️，不謊稱查到。
   - 依摘錄回答那次和其他雲端呼叫一樣，只有保險逾時 `CLOUD_SAFETY_TIMEOUT_S`＝60 秒、逾時不熔斷（[0037](../decisions/0037-three-tier-routing.md)）；長度由 `WEB_ANSWER_MAX_TOKENS` 控制。
23. **常駐資料 `profile`**（理由見 [0024](../decisions/0024-home-city-and-answer-timeout.md)）：
   - **只記使用者明說的**（`source`＝`said`「我住 X」或 `cold_start_reply`），不從統計推，不給模型寫入工具；只在 `command_worker` 讀寫，只在本機，不送雲端、不進對話記憶。
   - 「我住 X」（`query_intent._home_city`，在 `negation_blocked` 之後；原句含不、沒、以前、之前、曾、嗎、？或主詞是別人都不收）→ 本機工具 `remember_home` 在背景記下，同一步只聊天：雲端**丟棄模型提出的所有工具呼叫**，只採用文字；沒有雲端或雲端失敗回固定句；資料庫沒準備好或寫入失敗回 ⚠️，不說已記住。

## 常見修改怎麼做

| 目標 | 做法 |
|---|---|
| 新增 App／別名／誤聽詞／資料夾／檔案類型 | 只改 `vocab/lexicon.json`（別重複寫在程式裡）；misheard 條目要標 `source`（`observed` 實測／`seed` 預設）；再跑詞庫相關測試 |
| 新增一類語音指令（常見的） | `fast_path.py` 加 regex 與 `_r_*`，在 `match()` 的規則清單排對位置；執行函式寫在對應功能的 `*_tools.py`（系統 `system_tools`、瀏覽器 `browser_tools`…），在 `actions.py` 登錄 `AVAILABLE_FUNCTIONS`／`_dispatch`；加離線測試（命中、不命中、被守門擋下） |
| 新增 LLM 可用工具（少見） | 先確認 Fast Path 做不到；會讓 `TOOLS_SCHEMA` 變大，超過 `tests/unit/llm/test_tools.py` 的字數上限（紅線 2）要先問使用者；有意改 `TOOLS_SCHEMA` 後更新同檔的 `TOOLS_SCHEMA_SHA256`；`tools.py` 加 schema 與驗證；Agent 自動沿用（`CLOUD_TOOLS` 由 `TOOLS_SCHEMA` 產生），跑 `pytest -m cloud -s` 與 `python bench/chat_dispatch.py l1` |
| 調雲端提示詞 | 背景規劃只動 `cloud_client.AGENT_SYSTEM_PROMPT`（寫法見 [prompt-spec.md](prompt-spec.md)），用 `python bench/agent_main.py` 與 `python bench/chat_dispatch.py l1`、`l2` 比改動前後；角色口吻只動 `cloud_client.CHAT_SYSTEM_PROMPT`（逐字取自 [chat-prompt.md](chat-prompt.md) §1，前景 Chat、旁白共用），跑 `python bench/chat_prompt.py`。Windows 版（`windows_prompts.py`）照 prompt-spec §1.1 一起改，用 `python bench/tool_calls.py compare` 比較兩個平台（最少 12 次、最多 27 次呼叫）。都會產生費用，數字附在 commit 或計劃書 |
| 補 Fast Path 沒命中的常用說法（捲動短說法、同義說法、錯字、網站、句首語氣詞） | 先看詞庫能不能解決（`app_shortcuts` 的 `phrases`、`term_misheard`、`sites`、`fillers`、`query_cues`、`music`）；不行再在 `fast_path.py` 的 regex 補，**只收整句沒有歧義的說法**（會同時出現在聊天裡的不收，[0036](../decisions/0036-fastpath-coverage.md)）。在 `tests/flow/fast/test_route_fast_coverage.py` 同時加應命中與不應命中的句子；連動跑 `test_completeness.py`、`test_endpoint.py`、`test_routing_snapshot.py`（有差異先把「舊→新」逐句列給使用者確認，再用 `ROUTING_SNAPSHOT_UPDATE=1` 重產）；補成規則的句子要從 `tests/support/corpus/route_corpus.py` 移出並補同類、仍未命中的新句子，維持 `MIN_COUNT` |
| 新增本機（不給 LLM）工具 | 寫在對應功能的模組（`find_tools`、`front_tools`、`music_tools`、`answer_tools`、`system_tools`；都不合適就先提計畫），在 `local_actions.py` 登錄 `LOCAL_TOOLS`，在 `action_plan.ACTION_TABLE` 加對應；不要放進 `TOOLS_SCHEMA` |
| 新增站內搜尋網站／常用功能快捷鍵／可開啟的網站 | 只改 `vocab/lexicon.json` 的 `sites`（`search_url` 站內搜尋、`home` 首頁、`aliases` 別名）／`app_shortcuts`（說法要整句完全相同才命中）；`home` 有填的網站，「打開／上／去＋名稱」會由 Fast Path（`_r_site`）開首頁，Agent 規劃的開網站呼叫也靠它放行（`slow_path.site_open_home`）；跑 `tests/flow/front/test_route_context.py`、`tests/unit/exec/test_context.py` 與 `tests/unit/stt/test_completeness.py`，確認新說法不是其他指令的前半句 |
| 改點歌規則／接受規則 | 規則在 `fast_path._r_music`、詞庫 `music`（比對原句、純比對、不碰 IO；守門不放寬，先列誤觸發案例並加進 `tests/flow/music/test_route_music.py` 的反例）；改了要連動跑 `test_completeness.py`、`test_endpoint.py`、`test_route_music.py`。搜尋的接受規則與挑 MV 在 `youtube_client.accept_music`／`pick`：先用 `tests/fixtures/youtube/` 的真實回應或衍生案例補測試（已知風險：YouTube Music 回中文歌手名時，英文說法如「Jay Chou 晴天」對不到歌手而被拒、改播一般搜尋第一筆，見計畫書 §9）；動 `youtube_client` 不得碰資料庫與子程序，videoId 一律過 `valid_video_id`。偏好資料庫改 schema 要新增 Alembic revision（結尾 `PRAGMA user_version`），不改舊的 |
| 新增程式檔、資料夾已有 9 個程式檔 | 先依用途分到子資料夾（Python 套件要加只有 docstring 的 `__init__.py`；`tests/unit`、`flow`、`runtime` 的子資料夾不加，測試檔名要全 repo 唯一）；搬檔不改內容，`Path(__file__)` 的層數與相對 import 要跟著改；新增 `mac_ai/` 子套件先提計畫（[0041](../decisions/0041-dir-file-limit.md)） |
| 調整範圍判斷 | 只動 `domain.py`（純函式）；要有 Intent 層的測試（`tests/unit/intent/test_domain.py`、`tests/flow/answer/test_route_find.py`） |
| 調端點偵測參數 | 動 `config.py` 的 `EP_*`／`VAD_*`；用 `scripts/stt_bench.py` A/B 比對再決定 |
| 改 UI 協定 | `ui_bus.py`／`config.py` 與 `desktop/shared/contract.js`、`domain/`、`main/` 一起改（`tests/unit/repo/test_ui_contract.py` 會比對合約、`desktop/test/lint/ipc-channels.test.js` 比對 IPC 頻道），兩邊測試都要跑；跑 `python scripts/ui/ui_demo.py --chat-test` |
| 調聊天室主動展開的條件 | 只動 `config.EXPAND_*` 與 `pipeline.expand_reason`；案例在 `tests/flow/slow/test_route_expand.py` |
| 調桌面角色的注視／聆聽演出（擬人化） | 常數在 `desktop/renderer/animation/{ambient,face,mixer}.js` 與 `desktop/domain/attention.js`（來源與理由見 [擬人化計畫](../plans/completed/2026-11-20-humanize.md) §5、§12.3）；參數所有權在 `procedural.js`；跑 `node --test`（`motion-sim.test.js` 是 T2／T3 模擬指標）與 `python scripts/ui/ui_demo.py --capture <dir>`（含情境比對）；改到幀迴圈、更新頻率或時序時才另跑 `python scripts/ui/ui_motion.py`；以 PASS／FAIL 判定，人眼最準但不是通過條件（[0018](../decisions/0018-visual-checks-quantitative.md)）；指標定義與門檻在 `dev/motion-metrics.js`，不得為了過關放寬 |
| 新增或修改作業系統操作（開 App、視窗、音量、按鍵、檔案…） | `router/osapi/` 放入口（函式內 import 選實作），`router/macos/`、`router/windows/` 放同名、同參數的實作；上層只 import `osapi`，不看 `sys.platform`。Windows 直接呼叫系統 API，DLL 用 `ctypes.WinDLL(...)`、套件在函式內 import（測試防護才攔得到）。兩平台函式一致由 `tests/unit/windows/test_osapi.py` 檢查（[0043](../decisions/0043-osapi-platform-layer.md)） |
| 新增 Python 模組、改 import | 先決定屬於哪一層（`ARCHITECTURE.md`「後端分層」）；`router/` 的新模組放進用途相同的子套件（`local_tools`、`exec`、`state`…，見 `docs/flows/module-deps.md`），放進既有子套件不用改 `.importlinter`；新的根目錄模組或子套件才加進 C2，`local_tools`、`exec` 裡的新模組要排進 C3a、C3b 的順序；更新 `docs/flows/module-deps.md` 的依賴表；跑 `lint-imports` 與 `tests/unit/repo/test_docs_flows.py`。違規時改依賴方向；**新增例外（`ignore_imports`）或放寬契約要先問使用者**（[0026](../decisions/0026-import-linter.md)） |
| 新增／修改專案規則（紅線的語法檢查） | Python 寫在 `rules/<id>.yml`（`message` 寫 ADR 編號、`note` 寫正確做法，用 `files`／`ignores` 限範圍），在 `rule-tests/<id>-test.yml` 加 valid／invalid 各至少 2 例，跑 `ast-grep test -U` 更新快照，再跑 `ast-grep scan` 確認現有程式 0 違規（有違規先問使用者）；JS 寫成 `desktop/eslint-rules/` 的 ESLint 規則並加到 `desktop/test/lint/eslint-rules.test.js`。分工與例外規則見 [0025](../decisions/0025-static-checks.md)；放寬既有規則先問使用者 |
| 換桌面角色的 Live2D 模型／新增動作、表情、手勢的語意名稱 | 模型路徑加進 `config.UI_CHARACTERS`（`--character` 切換，預設 `rushia`）。契約只有 `desktop/rig/contract.js` 一份：動作、參數必要，表情、手勢選用，由契約決定，profile 改不了（[0033](../decisions/0033-rig-contract.md)）。照約定名稱做的模型不用 profile（啟動時警告要配置）；名稱不同、版面要調或動作檔標了循環但只該播一次時，在 `desktop/rig/` 新增 profile（只寫有差的 `motions`／`expressions`／`gestures`／`params`，加上 `layout`（`headCenter` 選填，預設 0.16）、`once`），在 `rig/index.js` 依模型檔名登錄（[0032](../decisions/0032-switchable-character.md)）；語意名稱在 `domain/character.js` 的 `MOTIONS`／`EXPRESSIONS`／`GESTURES`，要和契約一起改，`desktop/test/engine/rig.test.js` 會檢查；`node --test` 與 `python scripts/ui/ui_demo.py --capture <dir>` 都要跑 |
| 新增桌面角色的動作變體 | 不改程式：照 [character-motion.md](character-motion.md) §3 產生檔案、`npm run lint:motion` 修到 0 違規、給使用者看預覽並標記、`approve`。新增意圖要改 `shared/motion-library.js` 的 `INTENTS` 與 `domain/character.js` 觸發的地方，先問使用者。改到 `dev/motion-gate/` 的檢查器要跑 `cli.js selftest`（漏掉 0 個），核可過的都要重新核可；門檻不得為了過關放寬（[0051](../decisions/0051-motion-library-gate.md)） |
| 改桌面角色的前端表現（`renderer/`、`domain/`、`dev/`） | 模型裡的名稱（動作、表情、手勢、參數 ID）只從解析後的 rig 拿，不寫常值、不用字串組；模型差異（名稱、版面、比例）寫進 `rig/` 的 profile 或契約，前端不出現特定模型的名字，也不直接 import 個別 profile。`npm run lint`（`local/model-agnostic`）擋常值，`desktop/test/lint/model-agnostic.test.js` 用換名模型擋執行時的寫死；新增程序層用的參數要加到契約並補進這個測試（[0034](../decisions/0034-model-agnostic-frontend.md)）。數值調參是在 RushiaHD 上調的，換模型時要目視確認 |

## 不要碰／注意

- `macos-stt/` 是**獨立 git repo**（在 `.gitignore`），自有 venv、不在本 repo 提交範圍；語音授權必須在它的 `.app` bundle 內，只能經 `start.py serve` 啟動。
- 不入版控、不要提交：`AI_models/`、`Rushia_hd/`（Live2D 模型，個人使用）、`Hiyori/`（Live2D 官方範例模型，受其授權條款約束）、`desktop/vendor/`（Live2D Cubism Core 專有授權）、`desktop/node_modules/`、`logs/`、`data/`、`bench/synth/`、`*.wav`、`.env*`。不要修改 `.env`、production 設定或外部服務。
- `mac_ai/router/__init__.py` 不在頂層 import 子模組：Python 載入任何 router 子模組前都會先執行它，熱路徑會跟著載入整個執行器與網路 client。新的對外名稱加進 `_EXPORTS`；`tests/runtime/test_import_footprint.py` 會檢查（[0029](../decisions/0029-deps-converge.md)）。
- `ENDPOINT_MODE="client"`（預設）需要 `AI_models/silero_vad.onnx`；沒有這個檔案時才改成 `"server"`。
- smart-turn（`EP_SMART_TURN_ENABLED`，預設關）只補強 unknown 的句子，不得否決 Fast Path 命中的 complete；`endpoint.py` 只收注入的 `turn_probe`，不 import onnxruntime（0035）。
- `WAKE_WORD_ENABLED` 預設 `False`；`--ui` 會強制啟用喚醒詞。
- 本機專屬路徑（如 `project_roots`、`projects` 的 `path`）在 `vocab/lexicon.json`，改動前確認是否為使用者個人設定。
- 文件結構與放置規則見 [0016](../decisions/0016-docs-structure.md)、[0031](../decisions/0031-adr-rationale-only.md)。
