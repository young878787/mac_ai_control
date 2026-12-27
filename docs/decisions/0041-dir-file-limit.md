# 0041 單一資料夾程式檔上限 9；router 依用途分成子套件、契約改成套件分層

- 狀態：採用（修改 [0026](0026-import-linter.md) 的 C2、C3（改成套件分層）、[0028](0028-file-line-limit.md)（同一支腳本多一項檢查）、[0030](0030-router-feature-modules.md)（模組位置改到子套件）；被 [0043](0043-osapi-platform-layer.md) 修改：router 子套件加 `osapi`、`windows`）
- 日期：2026-12-13
- 來源：[目錄上限計畫](../plans/completed/2026-12-13-dir-file-limit.md) §1～§3、§8；使用者 2026-12-13 的決定（Q1～Q9）

## 背景

`mac_ai/router/` 46 個模組平放，職責只能靠檔名後綴與 `.importlinter` 兩張逐檔清單（C2 15 個、C3 31 個）辨認：最底層的 `lexicon`、`proc` 與最上層的 `pipeline` 放在同一層資料夾。`tests/unit`（47）、`tests/flow`（28）、`desktop/test`（22）等也一樣平放。用 AST 實算後，router 的模組其實已經依用途分群，而且群之間的依賴沒有循環，只是沒有反映在目錄上。使用者要求「資料夾直接底下的程式檔超過 9 個就 lint 失敗」，逼程式依用途分類。

## 決定

1. **上限 9**：`scripts/check_file_lines.py` 多一項檢查。同一個指令、同一個 CI job，不另開腳本。
   - 計法：資料夾直接底下的 `.py`、`.js`、`.mjs`、`.cjs`、`.ts`。
   - 不計入：子資料夾、任何位置的 `__init__.py` 與 `conftest.py`、`mac_ai/db/migrations/versions/`、0028 已排除的 `archive/`、`macos-stt/`、`desktop/vendor/`。
   - 範圍是整個 repo（Q1～Q3）。調高上限或新增排除等於改決策，先問使用者。
2. **router 分成 10 個子套件**，根目錄只留編排的 `pipeline`、`task_runner`、`slow_path`。子套件是 `local_tools`、`exec`、`background`、`chat`、`llm`、`web`、`state`、`intent`、`macos`、`text`（Q4、Q8）。
   - `task_runner` 留在根目錄：它 import `slow_path`，放進 `background/` 會形成套件循環。
   - `tools` 放 `llm/`：`TOOLS_SCHEMA` 與 `validate_tool_call` 只為模型而存在。
   - 子套件的 `__init__.py` 只有 docstring，不 import 任何東西，否則熱路徑會連帶載入同套件的其他模組（0029）。
3. **契約改成套件分層**（Q5，修改 0026）：
   - C2 的 layers 是 `pipeline` > `task_runner` > `slow_path` > `local_tools` > `exec` > `background` > `chat` > `llm`｜`web`｜`state` > `intent` > `macos` > `text`。子套件包含底下所有模組。
   - 舊 C3（31 個底層模組逐一列出）被 C2 涵蓋，刪除。改成 C3a、C3b，保留 `local_tools`、`exec` 兩個子套件內部的順序。
   - C4、C5 的 source 與 forbidden 改寫成套件名，範圍只會更嚴：C4 多涵蓋 `hant`、`pinyin`、`catalog`，並多禁 `tools`；C5 多涵蓋 `tools`。
   - 例外仍是 2 條，只改路徑。T11 改成「根目錄模組與子套件都在 C2」。
   - import-linter 2.16 實測：`forbidden` 與 `layers` 遇到子套件都涵蓋底下所有子模組；`layers` 也接受 `intent.fast_path` 這種點號名稱。
4. **只搬檔、不改行為**（比照 0030 第 4、6 條）：函式名稱、內容、執行順序都不變，也不留舊路徑的同名轉出。
   - 23 處以上跨子套件使用底線名稱（`proc._run`、`lexicon._compact`…）這輪不改名，另見私有名稱盤點（Q9）。
   - `intent → macos` 的既有邊不拆（Q6）。
5. **tests、desktop、scripts 一起分類**：tests 依受測對象分子資料夾，名稱對齊 router 子套件；層級 marker 改看 `tests/` 底下第一層目錄。`desktop/main/windows/`、`desktop/test/{lint,motion,engine,app}/`、`scripts/ui/` 也照這個原則分。

## 後果

- 新程式檔要先決定放哪個子資料夾；資料夾滿 9 個時，要先依用途分類才能再加。新增 `mac_ai/` 子套件要先提計畫（屬於哪一層、名稱、`.importlinter` 位置）。
- router 新增模組時，放進既有子套件就不用動 `.importlinter`；新增子套件或根目錄模組才要加進 C2。
- 搬檔前後實測：`match()` p95 0.098～0.099 ms、`import mac_ai.router.pipeline` 中位數約 70 ms，與基線相同。測試集合 4314 筆、unit／flow／runtime 各層數量不變。
- `docs/plans/completed/` 的舊路徑連結不改，那是歷史紀錄（0016）。
