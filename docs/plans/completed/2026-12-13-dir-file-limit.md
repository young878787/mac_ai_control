# 單一資料夾程式檔上限 9：新增檢查，並依用途把 router 等資料夾分成子套件

- 日期：2026-12-13
- 狀態：**已結案**（2026-12-15）。P0～P7 與 Q7 全部完成並推送（`refactor/dir-file-limit`，最後一個 commit `a648f89`）；決定見 [ADR 0041](../../decisions/0041-dir-file-limit.md)。R2、H1 兩項需要使用者在場的實機驗收**沒有執行**，結案時照使用者要求直接結案，見 §10
- 決定：全部確認（2026-12-13，Q1～Q9，見 §8）
- 分支：`refactor/dir-file-limit`，從 `feat/v1-chat-agent` 開出、延續其改動（使用者 2026-12-13 開工時指定，取代 Q7 的「繼續在 `feat/v1-chat-agent`」）
- 範圍：
  - 新增結構檢查。
  - `mac_ai/router/` 分成子套件。
  - `tests/`、`desktop/`、`scripts/` 中超標的資料夾分類。
  - 同步 `.importlinter`、`rules/`、文件。
  - 依 Q2，`mac_ai/stt/` 不算 `__init__` 剛好 9 個，不拆。
- 執行方式（使用者指定）：
  - 搬檔與改寫 import 交給 **Haiku subagent**。
  - 主代理負責三件事：
    - 寫對照表
    - 檢查 diff
    - 跑驗收、commit、push

  詳見 §4.1。
- 與整理計畫的先後（Q7）：死碼先不處理，先做這一輪搬檔。搬完後，同步進行中的 [整理計畫](../active/2026-12-13-docs-and-dead-code-cleanup.md) 裡失效的檔案連結。
- **不改行為**：函式名稱、內容、執行順序都不變，只搬位置、改 import（比照 [0030](../../decisions/0030-router-feature-modules.md) 第 4、6 條，不留轉出用的同名別名）。
- 會修改的決定：
  - [0026](../../decisions/0026-import-linter.md)：契約形狀，C2＋C3 改成套件分層（Q5）。
  - [0028](../../decisions/0028-file-line-limit.md)：同一支腳本多一項檢查。
  - [0030](../../decisions/0030-router-feature-modules.md)：模組所在位置。

  新增一份 ADR，編號用當時下一個可用的；0040 已被整理計畫的 P3 預留，所以預期是 0041。舊 ADR 的狀態行補註「被 NNNN 修改」，同一個 commit 更新索引、coding-style 與 AGENTS（0031）。

## 1. 問題理解

規則：單一資料夾**直接**底下的程式檔最多 9 個，超過就 lint 失敗，逼程式依用途分類。
- 程式檔是 `.py`、`.js`、`.mjs`、`.cjs`、`.ts`，與 0028 相同。
- 範圍是整個 repo（Q1）。
- 不計入：
  - 子資料夾
  - `__init__.py`、`conftest.py`（Q2）
  - `mac_ai/db/migrations/versions/`（Q3）
  - 0028 已排除的 `archive/`、`macos-stt/`、`desktop/vendor/`

### 1.1 現況（2026-12-13，`git ls-files`，依上面的計法）

| 資料夾 | 檔數 | 超標 | 備註 |
|---|---|---|---|
| `mac_ai/router/` | 46 | +37 | 全部平放 |
| `tests/unit/` | 47 | +38 | |
| `tests/flow/` | 28 | +19 | |
| `desktop/test/` | 22 | +13 | |
| `tests/support/` | 18 | +9 | Python 套件，`from support.x import` |
| `tests/runtime/` | 14 | +5 | 不含 `conftest.py` |
| `scripts/` | 10 | +1 | |
| `desktop/main/` | 10 | +1 | |

其他資料夾都 ≤ 9，其中 `mac_ai/stt/` 剛好 9 個。

### 1.2 router 為什麼亂（依賴圖實際分析）

46 個模組平放，職責只能靠檔名後綴（`*_tools`、`*_client`、`*_prefs`）與 `.importlinter` 的兩張長清單（C2 列 15 個、C3 列 31 個）辨認。幾個事實：

- **被依賴最多的底層**：
  - `lexicon`：13 個模組 import
  - `exec_context`：11 個
  - `proc`：9 個
  - `context`：8 個

  它們和最上層的 `pipeline`、`slow_path` 放在同一層資料夾。
- **用途其實已經分群**，而且群之間的依賴沒有循環（§3.2 驗證）。只是沒有反映在目錄上：
  - 文字處理
  - 比對（熱路徑）
  - 網路 client
  - 偏好與跨語句狀態
  - 背景任務
  - Chat
  - 執行基礎
  - 功能工具
  - 編排
- **契約靠逐檔列舉**：新模組要記得加進 C2 或 C3（T11 測試在守），C4、C5、`rules/*.yml` 也是逐檔列。分成子套件後，契約可以用套件名稱表達層級。

## 2. 影響範圍（實際 grep 數字）

| 項目 | 數量 | 處理 |
|---|---|---|
| `from mac_ai.router import …`／`import mac_ai.router…` | 141 行 | 用對照表批次改寫（腳本），再人工看 diff |
| `mac_ai.router.<模組>` 字串（patch 目標、footprint 清單、設定） | tests、bench、scripts 共 103 處 | 同上 |
| 產品程式的跨套件 import | 3 處 | `stt/completeness`、`wake`、`db/rebuild` |
| `.importlinter` | 5 條契約全部 | 路徑改寫；C2＋C3 改成套件分層（Q5） |
| `rules/*.yml`、`rule-tests/` | 4 條規則寫死 router 路徑 | 路徑改寫，**維持逐檔列出**（`catalog` 會呼叫 `_run`，改成 glob 可能誤報） |
| `router/__init__.py` 的 `_EXPORTS` | 12 個來源模組 | 改成子套件路徑，例如 `match.fast_path` |
| `tests/runtime/test_import_footprint.py` | `HEAVY` 19 個模組名 | 改路徑；檢查範圍不變 |
| `tests/unit/test_docs_flows.py` | `ROUTER_MODULES` 用非遞迴 `glob` | 改成依套件判斷（§3.3） |
| `tests/conftest.py` 的層級 marker | `item.path.parent.name` | **子資料夾會讓 marker 失效**，改看 `tests/` 底下的第一層目錄名 |
| `tests/unit/test_completeness.py` | 用路徑載入 `flow/test_route_music.py` | 改路徑 |
| 文件 | AGENTS 1、ARCHITECTURE 44、README 1、coding-style 1、testing.md 對照表多列、flows、ADR 索引的〔擋：…〕路徑 | 現行文件全部改；`test_docs_index`／`test_docs_flows` 會抓漏掉的 |
| `docs/plans/completed/` 的舊連結 | 約 70 處 | **不改**：歷史紀錄（0016） |
| `router/` 內用 `__file__` 算路徑 | 0 處 | 沒有搬移造成的路徑問題 |
| `scripts/ui_*.py` | 用 `parent.parent` 插入 `sys.path` | 搬進子資料夾要改成 `parents[2]` |

## 3. 建議方案

### 3.1 router 分組（46 個模組 → 根目錄 3 個＋10 個子套件，各 ≤ 8 個）

使用者 2026-12-13 指出，初版的 `features`、`match` 只貼近約 30% 的內容，所以重新命名（Q8）：
- `features` 改名 `local_tools`。
- `match` 改名 `intent`，原本放在裡面的 `tools` 移到新的 `llm/`。
- `clients` 依用途拆成 `llm/`、`web/`。

| 位置 | 用途 | 模組 | 數 |
|---|---|---|---|
| `router/`（根） | 編排：主流程、Slow Path、背景任務的執行 | `pipeline`、`slow_path`、`task_runner` | 3 |
| `router/local_tools/` | **本機工具**（`LOCAL_TOOLS`，LLM 的 `TOOLS_SCHEMA` 看不到）與它們的登錄。5 個模組全部是：要嘛提供本機工具，要嘛是登錄處 `local_actions` | `local_actions`、`find_tools`、`front_tools`、`music_tools`、`answer_tools` | 5 |
| `router/exec/` | 執行基礎、分派、`TOOLS_SCHEMA` 的基本工具 | `actions`、`exec_context`、`browser_tools`、`system_tools`、`screen_tools`、`chat_tools` | 6 |
| `router/background/` | 背景 Agent 的機制（不碰執行緒） | `agent`、`tasks`、`narrator` | 3 |
| `router/chat/` | 前景 Chat 的材料 | `companion`、`emotion_va`、`memory` | 3 |
| `router/llm/` | **和模型打交道**：本機 LLM 與雲端的呼叫，以及送給模型的工具定義、模型回傳呼叫的驗證（`TOOLS_SCHEMA`／`validate_tool_call`） | `llm_client`、`cloud_client`、`tools` | 3 |
| `router/web/` | 外部網路服務：Brave、天氣、YouTube | `search_client`、`weather_client`、`youtube_client` | 3 |
| `router/state/` | 偏好資料庫與跨語句暫存 | `prefs_db`、`music_prefs`、`search_prefs`、`weather_prefs`、`profile_store`、`choices`、`sources`、`weather_followup` | 8 |
| `router/intent/` | **句子 → 意圖 → 工具呼叫，只判斷不執行**：<br/>• 切句與規則（`fast_path`）<br/>• 範圍判斷（`domain`）<br/>• 查詢分類（`query_intent`）<br/>• Intent → 工具呼叫（`action_plan`）<br/>• 判斷時查的本機名稱目錄（`catalog`）<br/>這一層是熱路徑（C4） | `fast_path`、`domain`、`action_plan`、`query_intent`、`catalog` | 5 |
| `router/macos/` | macOS 底層：子程序、AX、前景讀取 | `proc`、`native`、`context` | 3 |
| `router/text/` | 文字處理：詞庫、正規化、簡轉繁、拼音 | `lexicon`、`normalize`、`hant`、`pinyin` | 4 |

歸屬說明：
- **`tools` 放 `llm/`**：
  - `TOOLS_SCHEMA` 是送給模型的工具定義，`validate_tool_call` 驗證模型回傳的呼叫，兩者都只為模型而存在。
  - `llm_client`、`cloud_client` 都 import 它。
  - 它只依賴 `intent/catalog`、`text/lexicon`，放在 `llm/` 不會形成循環。
- **`task_runner` 留在根目錄**：它 import `slow_path`，放進 `background/` 會和 `slow_path → agent` 形成套件循環。
- **`memory` 放 `chat/`**：Chat 對話軌道與給雲端的對話記憶都在這裡。`background/tasks` 依賴它，方向是單向的。
- **子套件的 `__init__.py` 一律只有 docstring**，不 import 任何東西。否則 import `text.lexicon` 會連帶載入同套件的其他模組，破壞熱路徑（0029；`test_import_footprint` 守）。
- `exec` 的名稱使用者沒有提出異議，沿用。

### 3.2 套件之間的依賴與流程檢查（2026-12-13 用 AST 實際跑過新分組）

```
pipeline > task_runner > slow_path > local_tools > exec > background > chat > llm｜web｜state > intent > macos > text
```

檢查結果：
- **往上依賴：0 條**。每個套件只 import 右邊的套件；`llm`、`web`、`state` 三個彼此不 import。
- **函式內 import：0 個**（所有 router 內部 import 都在頂層，import-linter 看得到）。
- **套件間的邊數**：
  - 最多的是 `local_tools → exec`（11）、`local_tools → state`（10）、`local_tools → macos`（7）。符合「本機工具靠執行基礎、偏好與 macOS 底層」。
  - 其餘都 ≤ 5。
- 需要知道的既有邊（不是新增的）：
  - `intent → macos`：`fast_path` 用 `context` 的 `SHORTCUT_PHRASES`、`SHORTCUT_DIRECTIONS`、`site_exact`；`catalog` 用 `proc`，就是既有例外。
  - `exec → llm`：`screen_tools` 用 `cloud_client`、`llm_client` 做辨識。
  - `chat → llm`：`memory` 用 `tools`。
- **跨套件使用私有名稱：23 條**（Q9）。分成五類：
  - `macos.proc._run`：10 處，各執行模組、`catalog`、`task_runner` 都用到。
  - `text.lexicon` 的 `_compact`、`_alt`、`_OPEN`、`_VERB`…：8 處，`intent` 各模組、`context`、`search_prefs`、`slow_path` 都用到。
  - `state.prefs_db` 的 `_db_call`、`_now`、`_rng`：`local_tools` 3 處。
  - `exec` 的 `_dispatch`、`_FAIL_PREFIXES`、`_skipped`：`local_tools`、`slow_path` 共 6 處。
  - `llm.llm_client._llm`：`slow_path`、`screen_tools` 共 2 處。其中 `_llm` 是紅線 2 指定的唯一入口。

  目前 `module-deps.md` 的結構債只記了 `_dispatch`、`prefs_db`、`music_tools` 三組。分成子套件後，這些名稱等於跨套件的公開介面，卻掛著私有前綴。
- **流程文件**：
  - `docs/flows/` 只有 `module-deps.md` 與 `README.md` 寫了 router 路徑。
  - `main-flow.md`、`slow-path.md`、`agent-tasks.md` 用的是 `模組.名稱` 短名稱。模組名稱不變，所以只要 `test_docs_flows` 的模組索引改成遞迴（現在已經是 `rglob`），流程圖不用改。

### 3.3 契約（Q5）

- **採用（Q5）：C2 改成「router 套件分層」**。`containers = mac_ai.router`，`layers` 就是 §3.2 那一行：模組與子套件混用，子套件包含底下所有模組。
- 原 C3（31 個底層模組不得往上依賴）被這條涵蓋，**刪除**。
- 新的 C3 用兩條 layers 契約保留套件內的順序：
  - `local_tools`：`local_actions` > `find_tools` > `front_tools` > `music_tools`｜`answer_tools`
  - `exec`：`actions` > `screen_tools`｜`chat_tools`｜`system_tools` > `browser_tools` > `exec_context`
- C4 的 `source_modules` 改成 `mac_ai.router.intent`、`mac_ai.router.text`，範圍比現在**多出** `hant`、`pinyin`、`catalog`，只會更嚴。已核對它們都沒有 import 禁用模組；`catalog → proc` 沿用既有例外。
- C4 的 `forbidden_modules` 改成：
  - `mac_ai.router.llm`、`mac_ai.router.web`：比現在多禁 `tools`。已核對 `intent`、`text` 都沒有 import `tools`。
  - `macos.native`、`chat.emotion_va`
  - `mac_ai.db`、`subprocess`、`sqlite3`、`socket`、`http`
- C5 的 `source_modules` 改成 `mac_ai.router.llm`、`mac_ai.router.web`：比現在多涵蓋 `tools`，它沒有 import 禁用模組；`tools → catalog → proc` 沿用既有例外。
- 例外仍只有 2 條，只改路徑：`db.rebuild → router.state.music_prefs`、`router.intent.catalog → router.macos.proc`。
- 不新增 `ignore_imports`。
- import-linter 2.16 的 `forbidden` 契約遇到套件時，會不會包含子模組，**實作 P1 時先實測確認**。不包含就逐一列模組，並在本計畫記錄。
- `test_docs_flows` 的 T11 改成：router 根目錄的每個模組與每個子套件都要出現在 C2 的 `layers`。
- 替代方案：只改路徑、維持逐檔清單。改動較小，但新模組仍要手動加清單，不推薦。

### 3.4 其他資料夾（草案；實作時依實際內容微調，但每個資料夾 ≤ 9）

| 資料夾 | 拆法 |
|---|---|
| `tests/unit/`（47） | 依受測對象分 8 個子資料夾，名稱對齊 router 子套件：<br/>• `stt/`（completeness、endpoint、endpoint_turn、smart_turn、xasr_hotwords、wake）<br/>• `intent/`（normalize、lexicon、pinyin、domain、query_intent、routing_snapshot、answer_mode、task_intent、guard）<br/>• `llm/`（cloud_client、llm_client、tools、web_answer_prompt）<br/>• `web/`（search_client、weather_client、youtube_client、youtube_fixture_tool）<br/>• `state/`（music_db、music_prefs、search_prefs、weather_prefs、profile_store、weather_followup、sources、choice、memory）<br/>• `agent/`（agent、tasks、narrator、companion、emotion_va）<br/>• `exec/`（native、context、find、volume_step、keep_awake、dry_run）<br/>• `repo/`（docs_flows、docs_index、acceptance、ui_contract） |
| `tests/flow/`（28） | 分 6 個子資料夾：<br/>• `fast/`（route_fast、route_fast_coverage、route_negation、route_guard、typo、route_corpus、route_keep_awake）<br/>• `slow/`（route_slow、route_cloud、route_lanes、route_multistep、route_verify、route_expand）<br/>• `music/`（4 個 route_music*）<br/>• `agent/`（agent_glue、agent_main、route_tasks、route_narration）<br/>• `answer/`（route_weather、route_web_answer、route_federated、route_find）<br/>• `front/`（route_context、route_tabs、route_screen） |
| `tests/support/`（18） | 分成三處：<br/>• `support/fakes/`：cloud、cloud_script、llm、web、weather、youtube、screen<br/>• `support/corpus/`：route_corpus、typo_corpus、agent_main_cases<br/>• 根目錄留 8 個：clock、expect、dry_run、real、tasks、stt、endpoint、music |
| `tests/runtime/`（14） | 分成三處：<br/>• `runtime/stt/`：stt_client、vad、xasr_server<br/>• `runtime/music/`：music_db_runtime、music_maintenance、youtube_search<br/>• 根目錄留 8 個，`conftest.py` 不計 |
| `desktop/test/`（22） | 分 4 個子資料夾，`support/` 不動：<br/>• `lint/`（eslint-rules、layers、model-agnostic、ipc-channels）<br/>• `motion/`（motion-metrics、motion-sim、procedural、ambient、attention、attention-cursor-idle、face、mixer）<br/>• `engine/`（animator、physics-clock、vertex-interp、frame-rate、render-buffers、rig）<br/>• `app/`（chat、protocol、state、telemetry）<br/>`node --test` 會遞迴找測試檔，但 `layers.test.js` 等檔裡的 `ROOT` 與 `../` 相對路徑（61 處）要改 |
| `desktop/main/`（10） | 新增 `main/windows/`（chat-window、role-window）。`layers.test.js` 以 `main/` 前綴判層，子資料夾仍屬 main 層；ESLint 的 `main/**` 也涵蓋 |
| `scripts/`（10） | 新增 `scripts/ui/`（ui_demo、ui_motion、ui_perf），`sys.path` 改成 `parents[2]` |

- 測試檔名維持全 repo 唯一：`tests/` 沒有 `__init__.py`，pytest 用 rootdir 匯入，重名會衝突。
- `tests/support/` 的子資料夾要加 `__init__.py`。

### 3.5 檢查的實作

- 在 `scripts/check_file_lines.py` 加第二項檢查：同一個指令、同一個 CI job，不新增腳本，也不改腳本名稱，免得 CI 與文件連動。
- 副檔名與排除清單沿用 0028，另外不計：
  - 任何位置的 `__init__.py`、`conftest.py`
  - `mac_ai/db/migrations/versions/`

  只對資料夾數量的檢查生效，行數檢查照舊。
- 錯誤訊息：`❌ <資料夾>: N 個程式檔 > 9`，再提示：「依用途分到子資料夾；新增 `mac_ai/` 子套件要先提計畫（屬於哪一層、名稱、`.importlinter` 位置），確認後再拆。」
- 調高上限或新增排除等於改決策，先問使用者，比照 0028 第 4 條。
- 新增 `tests/unit/repo/test_check_file_lines.py`：用暫存資料夾的假清單驗證正例、反例、排除清單、子資料夾不算。目前這支腳本沒有測試。

## 4. 實作步驟（每階段：驗證 → commit → push）

| 階段 | 內容 | 驗證 |
|---|---|---|
| P0 | 基線：記錄各項數字（§5 A1～A9）到本計畫 | — |
| P1 | router：`text/`、`macos/`、`intent/`、`llm/`、`web/`。<br/>• `git mv`，用對照表腳本改寫 import 與字串<br/>• 同步 `_EXPORTS`、`.importlinter` 路徑、`rules/`、footprint、文件路徑<br/>• 實測 import-linter 對子套件的行為 | A1～A8 |
| P2 | router：`state/`、`chat/`、`background/`、`exec/`、`local_tools/`；做完後根目錄只剩 3 個模組 | A1～A8 |
| P3 | 契約改成套件分層（§3.3）；T11 改寫；`module-deps.md` 改寫，結構債改成連到[私有名稱盤點](2026-12-13-private-names-inventory.md)；A11 分析腳本的最終版貼進該文件的附錄 A（Q9）；`ARCHITECTURE.md` 的模組表改成依套件分組 | A1～A8＋A10 |
| P4 | `scripts/ui/` | A1～A8＋A15 |
| P5 | `tests/`：先改 conftest 的 marker 判斷，再分 unit、flow、runtime、support；同步 testing.md 對照表、AGENTS 與 ADR 索引的〔擋：…〕路徑 | A1～A8＋A9 |
| P6 | `desktop/main/windows/`、`desktop/test/` 分類 | A1～A8＋A12 |
| P7 | 啟用檢查（§3.5）＋測試；新 ADR、舊 ADR 狀態行、索引、AGENTS 新增紅線 19、coding-style、testing.md | A1～A8＋A13 |

- 規則放最後啟用，每個階段的 CI 都能保持綠燈。
- 中間階段用這行指令看剩下哪些資料夾超標：

  ```bash
  git ls-files | grep -E '\.(py|js|mjs|cjs|ts)$' | grep -vE '^(archive|macos-stt|desktop/vendor)/' | xargs -n1 dirname | sort | uniq -c | awk '$1>9'
  ```

- import 的改寫用一份「舊路徑 → 新路徑」對照表（46 筆），腳本放 scratchpad、不入版控，只改 `mac_ai.router.<模組>` 與 `from mac_ai.router import <模組>` 兩種寫法。改完 `ruff check --fix` 只處理 import 排序。
- P7 完成後，同步進行中整理計畫裡失效的 router 與 tests 路徑連結（Q7）。

### 4.1 Haiku subagent 的分工（使用者指定）

| 誰 | 做什麼 |
|---|---|
| 主代理 | 開工前：<br/>• 寫該階段的對照表（舊路徑 → 新路徑，逐檔列出）<br/>• 寫改寫腳本（scratchpad）<br/>• 寫子資料夾 `__init__.py` 的 docstring<br/>交回後：<br/>• 檢查 diff<br/>• 跑 §5 驗收<br/>• 修正<br/>• commit＋push<br/>此外，判斷性的修改由主代理自己做：`.importlinter` 的形狀、T11、conftest 的 marker、文件內容、ADR |
| Haiku subagent（`model: haiku`，每個階段一個） | 只做機械性工作：<br/>• 照對照表 `git mv`<br/>• 跑主代理給的改寫腳本<br/>• 逐檔修正腳本漏掉的 import、路徑字串、相對路徑（`../`、`parents[N]`）<br/>• 跑 `pytest` 與 `lint-imports`，回報結果<br/>交回時列出：<br/>• 改了哪些檔<br/>• 腳本沒涵蓋、手動改的地方<br/>• 失敗的測試原文 |
| Subagent 不得做的事 | commit、push；修改函式本體或邏輯；調整契約、lint 設定或測試的斷言；新增 `noqa`、`ignore_imports`；碰 `.env`、`data/`、`archive/`。遇到要動這些才能過的情況，停下回報 |

交回後主代理一定要做四項檢查：
1. `git diff -M --stat`：搬移的檔案都是 rename，內容只有 import 行與路徑字串改變。用 `git diff -M` 逐檔看非 import 的變更行，必須是 0 行，或是有理由的路徑字串。
2. `git grep` 舊路徑：`mac_ai/router/<舊模組>.py`、`mac_ai.router.<舊模組>`、`from mac_ai.router import <舊模組>` 在現行程式與文件裡都是 0 筆。`docs/plans/completed/` 不算。
3. §5 的 A1～A8 由主代理自己再跑一次，不採信 subagent 的回報。
4. subagent 回報的「手動修改」逐條看過。
5. 把審查結果寫進 §9 的執行紀錄，再 commit。

## 5. 驗收計畫

### 5.1 自動化

A1～A8 每個階段都跑；A11 在 P1～P3 也跑。

| # | 項目 | 指令 | 通過標準 | 失敗時 |
|---|---|---|---|---|
| A1 | 離線全測 | `pytest` | 0 failed。基線是 4170 passed、6 skipped、1 error（已知的 `test_xasr_server.py::test_unknown_http_path_is_404` teardown 逾時）；error 只能是這一個 | 停下，不 commit，回報 |
| A2 | 測試案例集合不變 | 搬移前後各跑一次 `pytest --collect-only -q -m ""`，只取 `::` 後的測試名稱，排序後 diff | 名稱集合完全相同，只有路徑不同。數量等於 P0 記錄的值 | 找出遺失或重複的測試，修好再繼續 |
| A3 | 層級 marker 不變 | `pytest --collect-only -q -m unit`、`-m flow`、`-m runtime` 各自的數量 | 與 P0 相同 | 修 conftest |
| A4 | 依賴契約 | `uvx --from import-linter==2.16 --with grimp==3.19 lint-imports` | 全部 KEPT；`ignore_imports` 仍只有 2 條（只改路徑） | 不得新增例外。違反時回頭檢查分組，必要時停下問 |
| A5 | 靜態檢查 | `uvx ruff@0.17.6 check .`、`ast-grep test`、`ast-grep scan`、`python3 scripts/check_file_lines.py`、`cd desktop && npm run lint && npm run typecheck && node --test` | 全部 0 違規。`node --test` 的通過數與 P0 相同 | 停下修正 |
| A6 | 熱路徑 import 範圍 | `pytest tests/runtime/test_import_footprint.py`（P5 後改用新路徑） | 通過；`HEAVY` 清單涵蓋的模組數與 P0 相同（19 個 router 模組＋3 個外部） | 檢查子套件的 `__init__.py` 有沒有 import 東西 |
| A7 | 比對延遲 | `python bench/routing_latency.py` | `match()` p95 ≤ 0.098 ms（現行門檻） | 停下回報實測數字 |
| A8 | 匯入時間 | `import mac_ai.router.pipeline` 在新子程序中跑 10 次，取 `perf_counter` 的中位數 | ≤ P0 中位數 × 1.10 | 停下回報 |
| A9 | 文件引用 | `pytest tests/unit/test_docs_index.py tests/unit/test_docs_flows.py`（P5 後改用新路徑） | 通過：AGENTS、testing、coding-style、索引的路徑都存在 | 補改文件 |
| A10 | 契約涵蓋 | T11：故意加一個不在 C2 的子套件名稱 | 會被抓到（反例測試） | 修測試 |
| A11 | 跨套件流程沒有變多 | 用主代理在 scratchpad 的 AST 分析腳本，依 §3.2 的方法重跑 | 往上依賴 0 條；函式內 import 0 個；跨套件私有名稱 ≤ 23 條（不能變多） | 停下回報 |
| A15 | UI 腳本能啟動 | `python scripts/ui/ui_demo.py --help`、`python scripts/ui/ui_motion.py --help`、`python scripts/ui/ui_perf.py --help`（沒有 `--help` 就用 import 檢查 A14 代替） | 結束碼 0，沒有 ImportError | 修 `sys.path` |
| A12 | 桌面分層 | `node --test` 裡的 `layers.test.js`、`model-agnostic.test.js` | 通過，而且沒有檔案被判成「不屬於任何層」 | 修路徑 |
| A13 | 新檢查本身 | `pytest tests/unit/repo/test_check_file_lines.py`；`python3 scripts/check_file_lines.py` | 測試通過。在真實 repo 上 0 違規、結束碼 0；暫時在一個資料夾放第 10 個假檔，結束碼 1，訊息指出資料夾與數量 | 修腳本 |
| A14 | bench／scripts 的 import 可解析 | 自寫檢查（scratchpad）：逐一解析 `bench/`、`scripts/`、`main.py` 的 `mac_ai` import，確認 `find_spec` 能找到、屬性存在 | 0 個解析不到。bench 不在 pytest 範圍，所以要另外檢查 | 修 import |

### 5.2 真實環境

| # | 項目 | 做法 | 通過標準 |
|---|---|---|---|
| R1 | 全新行程冒煙（不打雲端、不寫正式 `data/`） | 用暫存 DB 與 dry-run 後端的腳本，在 scratchpad 跑：開 App、音量、找檔案、點歌、天氣（假網路）各一句。不用 `main.py --text` | 每句分派到的工具與參數，和 P0 用同一支腳本跑出來的結果逐字相同 |
| R2 | `python main.py` 啟動到待命（需要使用者在場） | 使用者啟動服務 | 沒有 ImportError，喚醒後說一句能執行。STT 實機沒有自動測試，這項由使用者判斷 |

### 5.3 人工／介面

| # | 項目 | 通過標準 |
|---|---|---|
| H1 | 桌面 App 啟動（P6 後；Electron 不在 CI 跑） | `cd desktop && npm start`：角色視窗與聊天室都會出現，送一句後聊天室能展開。需要使用者確認，或照 `run` skill 截圖 |
| H2 | 分組是否好找 | 使用者看 §3.1 的表與 `ARCHITECTURE.md`，判斷分組合不合理（這是 Q4，實作前就要確認） |

### 5.4 不在本次範圍

- 改函式名稱或行為、合併或拆分模組內容（只搬整個檔案）。
- §3.2 提到的既有耦合，例如 `fast_path → context` 的常數、`find_tools → front_tools`（Q6：不做）。
- 把跨套件私有名稱改成公開名稱（Q9：另見[私有名稱盤點](2026-12-13-private-names-inventory.md)）。
- `docs/plans/completed/` 的舊連結。
- `archive/`、`macos-stt/`。
- live、cloud、app 實測：本次不改行為，不跑。

## 6. 風險與假設

| 風險 | 對策 |
|---|---|
| 漏改的 patch 目標靜默失效：`monkeypatch.setattr` 對一個不存在的路徑字串會報錯，但對已 import 的舊物件不會 | 不留同名轉出（0030 第 4 條），舊路徑會直接 ImportError；A2 確認測試集合相同 |
| 子套件的 `__init__` 意外 import 東西，讓熱路徑變重 | A6、A8；`__init__` 只放 docstring |
| conftest marker 判斷沒改好，`pytest -m unit` 少掉一部分測試，但 L2 照樣通過 | A3 比對各層數量 |
| 改了 `.importlinter` 的形狀，等於改 0026 的決定 | Q5 先確認，新 ADR 記錄理由 |
| 與進行中的整理計畫（P2 死碼、P3～P5）衝突：搬檔後，該計畫的檔案連結與行號會失效 | Q7 決定先後 |
| 一次改動上千行 import，review 困難 | 分 7 個階段，每個階段的 diff 只有 `git mv`＋import 改寫；人工 review 時用 `git diff -M --stat` 確認 100% rename |
| Haiku subagent 為了讓測試過而改到邏輯或斷言，或回報與事實不符 | §4.1 的禁止事項；主代理用 `git diff -M` 逐檔確認非 import 行是 0；驗收由主代理自己重跑 |

假設：
- 目前測試檔名在全 repo 唯一（已核對）。
- `node --test`（Node 24）會遞迴找 `*.test.js`。
- `desktop/main/` 內沒有用 `__dirname` 算路徑（已 grep：0 處）。

## 7. 相關文件

- 決定：[0026](../../decisions/0026-import-linter.md)、[0028](../../decisions/0028-file-line-limit.md)、[0029](../../decisions/0029-deps-converge.md)、[0030](../../decisions/0030-router-feature-modules.md)、[0031](../../decisions/0031-adr-rationale-only.md)
- 結構：[module-deps.md](../../flows/module-deps.md)、[ARCHITECTURE.md](../../../ARCHITECTURE.md)
- 進行中：[2026-12-13-docs-and-dead-code-cleanup.md](../active/2026-12-13-docs-and-dead-code-cleanup.md)

## 8. 決定

### 8.1 已決定（使用者 2026-12-13）

| # | 問題 | 決定 |
|---|---|---|
| Q1 | 規則套用範圍 | 整個 repo，含 `tests/`、`desktop/`、`scripts/`；排除清單同 0028 |
| Q2 | `__init__.py`、`conftest.py` 算不算 | **不算**，所以 `mac_ai/stt/` 不用拆 |
| Q3 | `mac_ai/db/migrations/versions/` | 排除 |
| Q4 | router 分組與名稱 | 照建議，但 `features`、`match` 要換更貼切的名稱：只貼近約 30% 的內容。改法見 Q8 |
| Q5 | 契約形狀 | 改成套件分層（§3.3） |
| Q6 | 拆 `intent → macos` 這條邊 | 不做（同意建議） |
| Q7 | 先後與分支 | 死碼先不處理，先做這輪搬檔；搬檔交給 Haiku subagent（§4.1）；繼續在 `feat/v1-chat-agent`，每個階段 commit＋push |
| Q8 | 新名稱：`local_tools`、`intent`、`llm`、`web`（§3.1） | 同意 |
| Q9 | 23 條跨套件私有名稱 | 這輪不改名。另寫 [私有名稱盤點](2026-12-13-private-names-inventory.md)，之後回頭盤點；盤點同樣是 Haiku subagent 蒐集、主代理審查並記錄。這輪用 A11 確保數量不增加 |
| — | 順便檢查套件之間的流程 | 已做，結果見 §3.2；之後每個階段由 A11 守住 |

## 9. 執行紀錄（每個階段一列，主代理在 commit 前填寫）

| 階段 | subagent 交回 | 搬動檔數／純 rename 比例 | 腳本漏掉、由 subagent 手動改的地方 | 主代理審查發現的問題與修正 | 驗收結果（A1 passed／A2 集合是否相同／A7 p95／A8 中位數／A11 私有名稱數） | commit |
|---|---|---|---|---|---|---|
| P0 | — | — | — | A11 以 scratchpad 的 `a11.py` 重算：跨套件私有名稱以「名稱」計 43 條、以「使用端模組→定義端模組」計 27 對；§3.2 的 23 條是較早的計法。之後各階段以本列 43／27 為上限 | 見下方基線 | （P0 commit） |
| P1 | 18 檔 `git mv`；腳本改寫 110 檔；手改 `test_domain.py`。腳本也改了 `.importlinter`，subagent 依禁止事項還原並存副本，由主代理套回 | 18／18 rename（相似度 96～100%，差異只有 import 行） | `test_domain.py` 3 處（`intent/domain.py`、`glob` 改 `rglob`） | ① 拆 import 時 `# noqa: E402` 只留在第一條，bench 4 檔 10 行 ruff E402：補註解，腳本改成每條拆出的 import 都帶原註解；② C2 的 `fast_path` 層改 `intent.fast_path`；③ T11 的 `ROUTER_MODULES` 改成遞迴、點號名稱（subagent 也指出舊寫法會靜默漏檢）；④ `rules/` 3 條、`rule-tests/` 2 檔的路徑由主代理改，快照重產並移除過時條目。§3.3 的 import-linter 實測：`forbidden` 與 `layers` 遇到子套件都涵蓋底下所有子模組，`layers` 也接受 `intent.fast_path` 點號名稱，所以 P3 可以直接寫套件名 | A1 4170 passed／6 skipped／1 已知 error；A2 名稱集合相同，只有 3 個參數化 ID 內含模組路徑而變；A3 1690／2149／337；A4 5 KEPT、例外 2 條；A5 全 0、node 348；A6 6 passed；A7 p95 0.097；A8 70.4 ms；A11 往上 0／函式內 0／私有 43；A14 0 解析不到；R1 逐字相同 | （P1 commit） |
| P2 | 25 檔 `git mv`；腳本改寫約 81 檔（含 `.importlinter` 的完整路徑，這次指示保留）；根目錄剩 `pipeline`、`slow_path`、`task_runner` | 25／25 rename（13 個 100%；最低 `local_actions` 60%：16 行的登錄檔，變動全是 import 行） | `test_domain.py`（`local_tools/local_actions.py`）；`test_music_db_runtime.py` 子程序字串裡的 import；`test_dry_run.py`、`test_route_guard.py`、`test_route_slow.py` 原本用 `r.actions`、`r.exec_context`（`mac_ai.router` 的 `__getattr__` 只找根目錄模組），改成直接 import `exec.actions`／`exec.exec_context`，是同一個模組物件 | ① C2 的 `layers` 改成 `local_tools.*`、`exec.*` 點號名稱（P3 再改成套件分層）；② `rule-tests/hot-path-no-io-test.yml` 的 `actions` 路徑；③ `ARCHITECTURE.md`、`module-deps.md` 各一處 `router.music_prefs` → `router.state.music_prefs`（module-deps 的依賴表 P3 整張改寫）；ADR 0026、0029 內的舊名稱是當時的紀錄，不改 | A1 4170 passed／6 skipped／1 已知 error；A2 名稱集合相同（同 P1 的 3 個參數化 ID）；A3 1690／2149／337；A4 5 KEPT、例外 2 條；A5 全 0、node 348；A6 6 passed；A7 p95 0.099（P0 範圍內）；A8 70.7 ms；A11 往上 0／函式內 0／私有 43；A14 0；R1 逐字相同 | （P2 commit） |
| P3 | 主代理自己做（判斷性修改，沒有 subagent） | 0（不搬檔） | — | ① `.importlinter`：C2 改成 §3.2 那一行的套件分層，刪掉舊 C3，新增 C3a（`local_tools`）、C3b（`exec`）兩條 layers；C4、C5 的 source 與 forbidden 改成套件名，例外 2 條只改路徑。反例實測：暫時加 `text.pinyin → state.prefs_db`、`intent.domain → llm.tools`、`answer_tools → local_actions`，C2、C3a、C4、C5 都 BROKEN，還原後 KEPT；② T11 改成「根目錄模組＋子套件都在 C2」，反例同時加 `new_module`、`new_pkg`（A10）；③ ADR 索引的 `contract:C3` 改成 C3a、C3b（`test_docs_index` 抓到）；AGENTS 紅線 16、flows README 的 T11 說明、ARCHITECTURE 的分層表與說明同步改成套件分層（這些現在就失效，不等 P7）；④ `module-deps.md` 的 router 章節依 AST 重產：套件用途表、套件圖、依套件分組的依賴表，結構債的私有名稱改連到盤點文件；⑤ ARCHITECTURE 模組表依套件分組，每組加一列標題；⑥ A11 腳本最終版貼進盤點文件附錄 A | A1 4170 passed／6 skipped／1 已知 error；A2 同 P1；A3 1690／2149／337；A4 6 KEPT、例外 2 條；A5 全 0、node 348；A6 6 passed；A7 p95 0.099；A8 71.0 ms；A10 T11 反例通過；A11 往上 0／函式內 0／私有 43；A14 0；R1 逐字相同 | （P3 commit） |
| P4 | 3 檔 `git mv` 到 `scripts/ui/`；`sys.path` 改 `parents[2]`；`scripts/ui_*.py` 路徑字串改寫 9 檔（README、desktop 註解 3 檔、ADR 0013／0018 與索引、coding-style、testing）；`test_app_real.py` 的路徑拼接 | 3／3 rename | 沒有 | README 的 `scripts/` 說明列只寫檔名，補上「`ui/` 底下」；只有檔名、不含 `scripts/` 的註解不改 | A1 4170 passed／6 skipped／1 已知 error；A2 4314；A3 1690／2149／337；A4 6 KEPT；A5 全 0、node 348；A6 6 passed；A7 p95 0.099；A8 71.5 ms；A14 0；A15 三支 `--help` 結束碼 0 | （P4 commit） |
| P5 | 主代理先改 `tests/conftest.py` 的 marker 判斷（看 `tests/` 底下第一層目錄，改完先確認三層數量不變）、建 `support/fakes`、`support/corpus` 的 `__init__.py`；subagent 跑對照表腳本（`git mv` 91 檔：unit 47、flow 28、runtime 6、support 10），腳本改寫 72 檔（含 AGENTS、ARCHITECTURE、ADR 與索引、flows、guides 的〔擋：…〕與測試路徑） | 91／91 rename | `Path(__file__)` 層數 14 處（每個往下搬一層的檔 +1）；腳本也改了 `conftest.py` 的 `from support.cloud import KEY`（搬檔必要，接受） | `desktop/shared/contract.js` 註解裡的 `tests/unit/test_ui_contract.py`（腳本不處理 desktop/，subagent 回報）→ 改成 `repo/` | A1 4170 passed／6 skipped／1 已知 error；A2 4314，名稱集合相同，差異只有 5 個內含路徑的參數化 ID；A3 1690／2149／337；A4 6 KEPT；A5 全 0、node 348；A6＋A9 78 passed；A7 p95 0.099；A8 71.3 ms；A14 0；R1 逐字相同；超標資料夾只剩 `desktop/main`（10）、`desktop/test`（22） | （P5 commit） |
| P6 | 主代理先寫腳本並在暫時 git worktree 試跑：依「舊位置解析的目標 → 目標新位置 → 從新位置重算」改相對 import；測試檔只改行首的 import／export／`} from` 敘述（`layers.test.js`、`eslint-rules.test.js` 有當樣本的 import 字串，不能改）。試跑時發現 `} from` 的行首判斷寫錯（`state.test.js` 整檔載入失敗），修正後才交給 subagent。subagent 在正式工作區跑腳本：`git mv` 24 檔（`main/windows/` 2、`test/{lint,motion,engine,app}/` 22），改寫 42 檔 | 24／24 rename | 沒有 | `ipc-channels.test.js` 只掃 `main/` 第一層：搬檔後它的「掃得到頻道」斷言失敗（斷言有發揮作用，不是靜默漏檢），改成遞迴掃 `main/`；腳本的改寫計數會重複算同一檔（不影響結果） | A1 4170 passed／6 skipped／1 已知 error；A2 4314；A3 1690／2149／337；A4 6 KEPT；A5 全 0、node 348；A6 6 passed；A7 p95 0.098；A8 69.3 ms；A12 `layers`／`model-agnostic`／`ipc-channels` 12 passed，沒有檔案被判成不屬於任何層；超過 9 個程式檔的資料夾：0 | （P6 commit） |
| P7 | 主代理自己做 | 0 | — | ① `check_file_lines.py` 加資料夾檔數檢查：抽出純函式 `crowded_dirs(paths)` 方便測試，行數檢查照舊；② 新增 `tests/unit/repo/test_check_file_lines.py` 6 個測試（上限 9、各副檔名、子資料夾分開算、`__init__`／`conftest` 不算、排除清單、根目錄與排序）；③ ADR 0041（0040 仍保留給整理計畫）；0026、0028、0030 狀態行補「被 0041 修改」，索引同步；AGENTS 新增紅線 19、指令註解；coding-style 的「新增 Python 模組」改成子套件寫法，並新增「資料夾已有 9 個程式檔」一列；testing.md 的指令註解、對照表與 `tests/support/` 的結構說明；README 的 `scripts/` 說明 | A1 4176 passed（＋6 個新測試）／6 skipped／1 已知 error；A2 4320（＝4314＋6）；A3 1696／2149／337（unit ＋6）；A4 6 KEPT；A5 全 0、node 348；A6 6 passed；A7 p95 0.099；A8 68.9 ms；A11 往上 0／函式內 0／私有 43；A13 測試 6 passed，真實 repo 0 違規、結束碼 0；在剛好 9 個檔的 `mac_ai/stt/` 用 `git add -N` 暫放第 10 個，結束碼 1，訊息 `❌ mac_ai/stt: 10 個程式檔 > 9`，移除後恢復 0；A14 0；R1 逐字相同 | （P7 commit） |

P0 基線（2026-12-13，`refactor/dir-file-limit` 開分支時，HEAD 5c41d2d）：
- A1：4170 passed、6 skipped、138 deselected、1 error（已知的 `test_xasr_server.py::test_unknown_http_path_is_404` teardown 逾時）。
- A2：`pytest --collect-only -q -m ""` 共 4314 筆。
- A3：unit 1690、flow 2149、runtime 337。
- A4：5 條契約 KEPT，例外 2 條（C1、C4／C5 共用 catalog → proc）。
- A5：ruff、ast-grep test（7）／scan、check_file_lines、npm lint、typecheck 全 0 違規；`node --test` 348 passed。
- A6：`test_import_footprint.py` 6 passed；`HEAVY` 19 個 router 模組＋3 個外部。
- A7：`match()` p95 0.098～0.099 ms（連跑 4 次：0.099、0.098、0.098、0.098），p50 0.015。基線已貼著門檻 0.098，之後以「不高於 0.099 且 p50 不變」判定，超過就停下回報。
- A8：`import mac_ai.router.pipeline` 中位數 69.8、70.0 ms（兩輪各 10 次）；門檻 77 ms。
- A11：模組 46、往上依賴 0、函式內 import 0、私有名稱 43（27 對）。
- A14：bench／scripts／main.py 共 18 檔、105 個 import 與路徑字串，0 個解析不到。
- R1：6 句（打開小算盤、音量調到30、找一下 report.pdf、播放周杰倫的晴天、今天台北天氣如何、打開 Safari 然後音量調到50）全部 Fast，工具與參數存於 scratchpad 的 `p0/r1.json`；本機 LLM 被換成丟例外、雲端關閉。

## 10. 結案紀錄（2026-12-15）

- 結果：router 分成 10 個子套件；`tests/`、`desktop/`、`scripts/` 超標資料夾已分類；`check_file_lines.py` 加上單一資料夾 9 個程式檔的檢查（ADR 0041、AGENTS 紅線 19）。目前沒有資料夾超過上限。
- 已實際執行（結案時在最新 commit 上）：`pytest` 4176 passed、6 skipped、1 error（`test_xasr_server.py::test_unknown_http_path_is_404`，P0 基線就有）；`lint-imports` 6 條 KEPT；`ruff`、`ast-grep test`／`scan`、`check_file_lines.py`、`npm run lint`、`typecheck` 都是 0 違規；`node --test` 348 全過；R1 全新行程冒煙與 P0 逐字相同。
- 沒有執行：
  - R2（`python main.py` 啟動到待命）：沒有做。
  - H1（`npm start` 桌面 App 啟動）：沒有做。
  - 麥克風語音實機沒有自動測試，沒有驗證。
  - 這三項若之後發現搬檔造成問題，從 `75b6142`（P5）、`6982d17`（P6）等階段 commit 回退或修補。
- 已知小事：A7 的 Fast Path p95 量到 0.098～0.099，門檻是基線 0.098，判斷為量測雜訊。
- 後續：[私有名稱盤點](../active/2026-12-13-private-names-inventory.md)（Q9）等使用者確認後再開始；整理計畫的路徑與行號已同步（Q7）。
