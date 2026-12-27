# 模組依賴：`mac_ai/` 的分層、編排流向與已知例外

這份是**結構檔**：只記錄 Python 端「誰可以 import 誰」的現況、例外與結構債；規則本身以 repo 根目錄的 `.importlinter` 為準（`uvx --from import-linter==2.16 --with grimp==3.19 lint-imports`，在 repo 根目錄執行）。執行時的流程見 [main-flow.md](main-flow.md)、[slow-path.md](slow-path.md)；模組職責見 [ARCHITECTURE.md](../../ARCHITECTURE.md)；契約的決策見 [0026](../decisions/0026-import-linter.md)，靜態檢查分工見 [0025](../decisions/0025-static-checks.md)。桌面端（`desktop/`）的分層另由 `layers.test.js` 檢查，不在這裡。

- 本文件的圖裡，箭頭 `A --> B` 表示 **A import B**（包含函式內的 import），邊上的文字是說明。
- 範圍只有 `mac_ai` 套件。`main.py`、`scripts/`、`bench/`、`tests/` 不受契約約束。
- 幾乎每個模組都會 import `config`，圖中省略這些邊。

## 套件分層（C1）

依賴只能往下；同一列用 `｜` 分隔的彼此互不依賴：`assistant｜services` > `stt｜ui_bus` > `wake` > `router` > `db` > `config`。

```mermaid
flowchart TD
    Main["main.py（入口，不受契約約束）"] --> Assistant["assistant"]
    Main --> Services["services"]
    Main --> Stt["stt"]
    Main --> UiBus["ui_bus"]
    Main --> Wake["wake"]
    Main --> Router["router"]
    Assistant --> Stt
    Assistant --> UiBus
    Assistant --> Wake
    Services --> Stt
    Stt -- "completeness 用 wake 的喚醒詞" --> Wake
    Stt -- "completeness 用 fast_path、normalize（0003）" --> Router
    Wake -- "lexicon" --> Router
    Router -- "prefs_db" --> Db["db"]
    Db -- "例外：rebuild 用 music_prefs" --> Router
    Config["config（每一層都可以 import，邊省略）"]
```

| 層 | 模組 | 直接 import（`mac_ai` 內部，不含 `config`） |
|---|---|---|
| 1 | `assistant` | `stt.client`、`stt.completeness`、`stt.endpoint`、`stt.latency_log`、`stt.vad`、`ui_bus`、`wake` |
| 1 | `services` | `stt.latency_log`、`stt.xasr_server` |
| 2 | `stt.client` | `stt.endpoint`、`stt.vad` |
| 2 | `stt.completeness` | `router.intent.fast_path`、`router.text.normalize`、`wake` |
| 2 | `stt.endpoint` | `stt.completeness`、`stt.vad` |
| 2 | `stt.xasr_server` | `stt.xasr_hotwords` |
| 2 | `stt.mic`、`stt.vad`、`stt.latency_log`、`stt.xasr_hotwords`、`ui_bus` | — |
| 3 | `wake` | `router.text.lexicon` |
| 4 | `router.*` | 見下一節 |
| 5 | `db` | — |
| 5 | `db.rebuild` | `db`、`router.state.music_prefs`（例外） |
| 6 | `config` | — |

## router 套件分層（C2、C3）

`router/` 依用途分成 12 個子套件，根目錄只留編排的 3 個模組（2026-12-13 [目錄上限計畫](../plans/completed/2026-12-13-dir-file-limit.md)；2026-12-27 加 `osapi`、`windows`，[0043](../decisions/0043-osapi-platform-layer.md)）。C2 以套件分層，子套件包含底下所有模組；只能往下 import，同一列用 `｜` 分隔的彼此互不 import：

`pipeline` > `task_runner` > `slow_path` > `local_tools` > `exec` > `background` > `chat` > `llm`｜`web`｜`state` > `intent` > `osapi` > `macos`｜`windows` > `text`

| 位置 | 用途 |
|---|---|
| 根目錄 `pipeline`、`task_runner`、`slow_path` | 編排：主流程、背景任務的執行（AgentPool、旁白執行緒、資源鎖、讓位前景）、Slow Path（前景 Chat、`validate_calls`、Agent 實作） |
| `local_tools` | 本機工具（LLM 的 `TOOLS_SCHEMA` 看不到）與登錄處 `local_actions`（載入時把 4 個功能模組的工具放進 `actions.LOCAL_TOOLS`）；`*_tools` 依功能分（[0030](../decisions/0030-router-feature-modules.md)） |
| `exec` | 執行基礎：`actions` 只做分派（`AVAILABLE_FUNCTIONS`、`_dispatch`、`run_tool`），`exec_context` 是所有工具共用的 `ExecContext` 與前景讀取，其餘是 `TOOLS_SCHEMA` 的基本工具 |
| `background` | 背景 Agent 的機制（工具登記表、FSM、任務與 Hook、旁白導演），不碰執行緒 |
| `chat` | 前景 Chat 的材料：敘事組裝、情緒推論、對話記憶 |
| `llm` | 和模型打交道：雲端的呼叫、`TOOLS_SCHEMA`／`validate_tool_call` |
| `web` | 外部網路服務：Brave、天氣、YouTube |
| `state` | 偏好資料庫與跨語句暫存 |
| `intent` | 句子 → 意圖 → 工具呼叫，只判斷不執行（`fast_path` 回傳的 `Match` 只有資料，由 `pipeline` 呼叫工具） |
| `osapi` | 作業系統操作的統一入口：依 `config.WINDOWS` 選 `macos` 或 `windows` 的實作（函式內 import），兩邊對上是同一組函式 |
| `macos` | macOS 底層：子資料夾 `base/`（子程序 `proc`、AX `native`）、常用功能 `uia`、前景讀取 `front`、App 清單與開關 `apps`、音量 `audio`、亮度與深色模式 `display`、睡眠與鎖定 `power`、系統資料夾與檔案搜尋 `files`、音樂 `media`、截圖 `capture` |
| `windows` | Windows 底層：前景與視窗 `front`、開始功能表的 App 與開關 `apps`、`audio`、`display`、`power`、系統資料夾與檔案搜尋 `files`、分頁與常用功能的白名單按鍵 `uia`、音樂 `media`、截圖 `capture`；直接呼叫系統 API，不走 PowerShell |
| `text` | 文字處理：詞庫、正規化、簡轉繁、拼音；前景資料與網站、常用功能的查表 `context`（不讀前景） |

C3 保留兩個子套件裡的順序（C3a、C3b）：

- `local_tools`：`local_actions` > `find_tools` > `front_tools` > `music_tools`｜`answer_tools`
- `exec`：`actions` > `screen_tools`｜`system_tools` > `browser_tools` > `exec_context`

```mermaid
flowchart TD
    Pipeline["pipeline"] --> TaskRunner["task_runner"]
    Pipeline --> SlowPath["slow_path"]
    TaskRunner -- "Agent 的規劃、執行、旁白" --> SlowPath
    Pipeline -- "匯入即登錄本機工具" --> LocalTools["local_tools"]
    SlowPath -- "匯入即登錄本機工具" --> LocalTools
    Pipeline -- "run_tool" --> Exec["exec"]
    SlowPath -- "run_tool" --> Exec
    LocalTools -- "_dispatch、ExecContext" --> Exec
    LocalTools -- "偏好與暫存" --> State["state"]
    LocalTools --> Web["web"]
    SlowPath --> Background["background"]
    SlowPath --> Chat["chat"]
    SlowPath --> Llm["llm"]
    Background -- "tasks 用 memory" --> Chat
    Exec -- "讀螢幕的辨識" --> Llm
    Pipeline -- "比對" --> Intent["intent"]
    Pipeline -- "注入 catalog 的掃描" --> Osapi["osapi"]
    TaskRunner -- "讀前景" --> Osapi
    LocalTools -- "讀前景" --> Osapi
    Exec -- "讀前景" --> Osapi
    Intent -- "SHORTCUT_PHRASES、詞庫" --> Text["text"]
    Osapi --> Macos["macos"]
    Osapi --> Windows["windows"]
    LocalTools -- "尚未搬進 osapi 的操作" --> Macos
    Exec -- "尚未搬進 osapi 的操作" --> Macos
    Macos --> Text
    Windows --> Text
```

圖只畫主要的邊；每個套件都可以 import 它右邊（較低層）的任何套件，完整的依賴見下表。套件之間最多的邊是 `local_tools → exec`、`local_tools → state`（各 10），其餘都 ≤ 8（2026-12-27，`ast` 實算）。

`router/__init__.py` 對外提供 `pipeline`、`slow_path`、`intent.fast_path`、`exec.exec_context`、`exec.system_tools`、`exec.browser_tools`、`exec.screen_tools` 等模組的名稱給 `main.py` 與測試使用，**用到才 import**（PEP 562 的 `__getattr__`），不屬於任何一層。載入任何 router 子模組前 Python 都會先執行它，所以不能在裡面頂層 import 子模組；子套件的 `__init__.py` 也一律只有 docstring，否則 import `text.lexicon` 會連帶載入同套件的其他模組。import-linter 看不到這條路，由 `tests/runtime/test_import_footprint.py` 守住。

| 套件 | 模組 | 直接 import（router 內部，短名稱；不含 `config`、`db`） |
|---|---|---|
| `pipeline` | `pipeline` | `task_runner`、`slow_path`、`find_tools`、`local_actions`、`actions`、`exec_context`、`agent`、`memory`、`cloud_client`、`sources`、`weather_followup`、`catalog`、`fast_path`、`query_intent`、`osapi.apps`、`normalize` |
| `task_runner` | `task_runner` | `slow_path`、`exec_context`、`agent`、`narrator`、`tasks`、`osapi.front` |
| `slow_path` | `slow_path` | `answer_tools`、`local_actions`、`actions`、`exec_context`、`agent`、`companion`、`emotion_va`、`memory`、`cloud_client`、`tools`、`search_client`、`fast_path`、`query_intent`、`context`、`lexicon` |
| `local_tools` | `answer_tools` | `browser_tools`、`exec_context`、`cloud_client`、`search_client`、`weather_client`、`prefs_db`、`profile_store`、`sources`、`weather_followup`、`weather_prefs` |
| `local_tools` | `find_tools` | `front_tools`、`actions`、`browser_tools`、`exec_context`、`search_client`、`choices`、`prefs_db`、`search_prefs`、`osapi.apps`、`osapi.files`、`lexicon` |
| `local_tools` | `front_tools` | `music_tools`、`actions`、`exec_context`、`osapi.apps`、`osapi.front`、`osapi.uia`、`context`、`lexicon` |
| `local_tools` | `local_actions` | `answer_tools`、`find_tools`、`front_tools`、`music_tools`、`actions`、`system_tools` |
| `local_tools` | `music_tools` | `exec_context`、`youtube_client`、`music_prefs`、`prefs_db`、`osapi.media`、`context` |
| `exec` | `actions` | `browser_tools`、`exec_context`、`screen_tools`、`system_tools`、`lexicon` |
| `exec` | `browser_tools` | `osapi.apps`、`osapi.uia` |
| `exec` | `exec_context` | `osapi.front`、`context` |
| `exec` | `screen_tools` | `exec_context`、`cloud_client`、`osapi.capture`、`lexicon` |
| `exec` | `system_tools` | `osapi.apps`、`osapi.audio`、`osapi.display`、`osapi.power`、`lexicon` |
| `background` | `agent` | `tasks`、`cloud_client`、`context` |
| `background` | `narrator` | `tasks` |
| `background` | `tasks` | `memory` |
| `chat` | `companion` | — |
| `chat` | `emotion_va` | — |
| `chat` | `memory` | `tools` |
| `llm` | `cloud_client` | `tools`、`windows_prompts`、`context`、`hant`、`normalize` |
| `llm` | `tools` | `catalog`、`lexicon` |
| `llm` | `windows_prompts` | `tools` |
| `web` | `search_client` | — |
| `web` | `weather_client` | `lexicon` |
| `web` | `youtube_client` | `pinyin` |
| `state` | `choices` | — |
| `state` | `music_prefs` | `pinyin` |
| `state` | `prefs_db` | — |
| `state` | `profile_store` | — |
| `state` | `search_prefs` | `lexicon` |
| `state` | `sources` | — |
| `state` | `weather_followup` | — |
| `state` | `weather_prefs` | — |
| `intent` | `action_plan` | `domain` |
| `intent` | `catalog` | `lexicon` |
| `intent` | `domain` | `lexicon` |
| `intent` | `fast_path` | `action_plan`、`catalog`、`domain`、`query_intent`、`context`、`lexicon`、`normalize` |
| `intent` | `query_intent` | `domain`、`lexicon` |
| `osapi` | `apps` | `macos.apps`、`windows.apps` |
| `osapi` | `audio`、`display`、`power` | `macos` 與 `windows` 的同名模組 |
| `osapi` | `capture` | `macos.capture`、`windows.capture`、`context` |
| `osapi` | `files` | `macos.files`、`windows.files`、`context` |
| `osapi` | `uia` | `macos.uia`、`windows.uia`、`context` |
| `osapi` | `media` | `macos.media`、`windows.media`、`context` |
| `osapi` | `front` | `macos.front`、`windows.front`、`context` |
| `macos` | `apps` | `proc`、`lexicon` |
| `macos` | `audio`、`display`、`power` | `proc` |
| `macos` | `capture` | `macos.front`、`proc`、`context` |
| `macos` | `files` | `proc`、`context`、`lexicon` |
| `macos` | `uia` | `macos.front`、`native`、`proc`、`context` |
| `macos` | `media` | `macos.front`、`native`、`proc`、`context` |
| `macos` | `front` | `proc`、`context`、`lexicon` |
| `macos` | `native` | — |
| `macos` | `proc` | — |
| `windows` | `apps` | `windows.front`、`lexicon` |
| `windows` | `audio`、`display` | `windows.front` |
| `windows` | `capture` | `windows.front`、`context` |
| `windows` | `files` | `windows.apps`、`windows.front`、`context`、`lexicon` |
| `windows` | `uia` | `windows.front`、`context` |
| `windows` | `media` | `windows.apps`、`windows.front`、`context` |
| `windows` | `front` | `context`、`lexicon` |
| `windows` | `power` | — |
| `text` | `context` | `lexicon` |
| `text` | `hant` | — |
| `text` | `lexicon` | — |
| `text` | `normalize` | `lexicon` |
| `text` | `pinyin` | — |

熱路徑（C4）是 `intent`、`text` 兩個套件與 `stt.completeness`、`stt.endpoint`、`wake`：不得 import（含間接）`llm`、`web`、`osapi`、`macos`、`windows` 五個套件、`emotion_va`、`db`、`subprocess`、`sqlite3`、`socket`、`http`。沒有例外：`catalog` 的掃描函式由 `pipeline` 注入（`catalog.use_scanner(osapi.apps.scan_installed)`）。網路與模型 client（C5，`llm`、`web` 兩個套件）不得 import `osapi`、`macos`、`windows`、`db`、`sqlite3`、`subprocess`。`urllib` 無法用 import-linter 區分 `parse` 與 `request`，網路呼叫的範圍由 ast-grep 的 `urlopen-only-in-clients` 檢查。

## 循環

沒有循環（2026-11-26 依賴收斂：`_run` 移到底層的 `proc`，現在在 `macos/base/`）。

## 例外（`.importlinter` 的 `ignore_imports`）

這張表要和 `.importlinter` 所有契約的 `ignore_imports` 完全一致。新增或刪除例外要先問使用者；依賴消失後一定要刪掉例外，否則 `lint-imports` 會報 `No matches for ignored import`。

| 依賴 | 契約 | 原因 | 何時刪除 |
|---|---|---|---|
| `mac_ai.db.rebuild -> mac_ai.router.state.music_prefs` | C1 | 重算 `terms` 的維護 CLI（`python -m mac_ai.db.rebuild`）重用 `music_prefs` 的計分邏輯 | 計分邏輯不在 `router` 時 |

## 結構債（記錄現況，不在任何計畫內處理）

- **`LOCAL_TOOLS` 靠 import 副作用登錄**：`local_actions` 載入時登錄，會呼叫 `run_tool` 的 `pipeline`、`slow_path` 都在頂層 import 它（`tests/runtime/test_import_footprint.py` 檢查）。
- **跨套件用私有名稱**：分成子套件後，有 30 個底線開頭的名稱（2026-12-27 `ast` 實算，18 組「使用端模組 → 定義端模組」）被別的子套件 import，例如 `proc._run`、`lexicon._compact`、`actions._dispatch`、`prefs_db._db_call`；同套件內另有 `front_tools` 用 `music_tools` 的 `_background_control`、`_control_op`、`_record_control`。搬移時沒有改名（[0030](../decisions/0030-router-feature-modules.md)），清單與之後的處理見私有名稱盤點。
- **`slow_path` 職責過多**（約 500 行，上限 800）：`validate_calls`、前景 Chat（`chat_lane`、`narration_text`）與背景 Agent 實作（`agent_plan`、`agent_preflight`、`agent_fallback`、`agent_execute`）都在這裡；`task_runner` 只為了 Agent 實作而依賴它。拆分要新增模組，另開計畫（2026-12-13 盤點）。
- **工具轉交 pipeline 靠字典協定**：工具設 `ctx.escalate`（`kind`＝`chat`／`slow`，沒有 `kind` 是本機 0 筆），由 `pipeline._escalate` 依字串分派（2026-12-13 盤點）。
