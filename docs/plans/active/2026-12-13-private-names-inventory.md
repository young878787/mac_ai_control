# 跨套件私有名稱盤點（待回頭處理）

- 日期：2026-12-13
- 狀態：**盤點完成，等使用者決定**（2026-12-15，在 eb5059f 上盤點）。目錄上限計畫已[結案](../completed/2026-12-13-dir-file-limit.md)；§5 的「使用者決定」欄還是空的，決定前不改任何程式。
- 來源：目錄上限計畫 §3.2 的流程檢查與 Q9（使用者 2026-12-13 決定：搬檔那一輪只記錄、不改名，另寫這份之後回頭盤點）。
- 執行方式：與目錄上限計畫相同。
  - 蒐集交給 **Haiku subagent**。
  - 主代理審查並記錄。

  見 §4。

## 1. 問題

router 分成子套件後，有 23 條 import 跨子套件使用底線開頭的名稱。

- 執行上沒有影響：Python 不擋，功能、速度都一樣。
- 維護上的問題：
  - 底線表示「檔內使用、可以隨意改」，實際上卻是別的子套件依賴的介面。
  - 改的人以為不會波及，結果改壞別處。
  - 現行 ruff 設定（`F`、`E4`、`E7`、`E9`、`B`）不會警告。

## 2. 現況（2026-12-13 在 5c41d2d 上依新分組用 AST 分析）

| 使用端（套件/模組） | 定義端（套件/模組） | 名稱 |
|---|---|---|
| root/slow_path | exec/exec_context | `_FAIL_PREFIXES` |
| root/slow_path | text/lexicon | `_OPEN`、`_alias_index`、`_alt`、`_compact` |
| root/slow_path | llm/llm_client | `_llm` |
| root/task_runner | macos/proc | `_run` |
| local_tools/answer_tools | exec/exec_context | `_FAIL_PREFIXES` |
| local_tools/answer_tools | state/prefs_db | `_db_call`、`_now` |
| local_tools/find_tools | exec/actions | `_dispatch` |
| local_tools/find_tools | exec/exec_context | `_FAIL_PREFIXES` |
| local_tools/find_tools | state/prefs_db | `_db_call`、`_now` |
| local_tools/find_tools | macos/proc | `_run` |
| local_tools/front_tools | exec/actions | `_dispatch` |
| local_tools/front_tools | exec/exec_context | `_skipped` |
| local_tools/front_tools | macos/proc | `_run` |
| local_tools/music_tools | state/prefs_db | `_db_call`、`_now`、`_rng` |
| local_tools/music_tools | macos/proc | `_run` |
| exec/browser_tools | macos/proc | `_run` |
| exec/exec_context | macos/proc | `_run` |
| exec/screen_tools | llm/llm_client | `_llm` |
| exec/screen_tools | macos/proc | `_run` |
| exec/system_tools | macos/proc | `_run` |
| state/search_prefs | text/lexicon | `_compact` |
| intent/catalog | text/lexicon | `_compact` |
| intent/catalog | macos/proc | `_run` |
| intent/domain | text/lexicon | `_alt`、`_compact` |
| intent/fast_path | text/lexicon | `_FILLERS`、`_LONG_VERB`、`_OPEN`、`_QUIT`、`_VERB`、`_alt`、`_compact` |
| intent/query_intent | text/lexicon | `_OPEN`、`_alt`、`_compact` |
| macos/context | text/lexicon | `_compact` |

套件內的跨模組私有名稱另有 4 條，例如 `front_tools` 用 `music_tools._background_control`。那些不在本次範圍，但盤點時一併列出。

### 2.1 引用數（粗估）

用 `git grep -w` 統計，同名但不同物的也算進去，例如別的模組自己的 `_now`、`_run`。實際數字由 §4 的盤點確認。

| 名稱 | 產品程式檔數 | tests／bench／scripts 出現次數 | rules／rule-tests | 文件 |
|---|---|---|---|---|
| `proc._run` | 13 | 25 | 23 | 11 |
| `lexicon._compact` | 8 | 3 | 0 | 0 |
| `lexicon._alt` | 5 | 0 | 0 | 0 |
| `lexicon._OPEN` | 3 | 0 | 0 | 0 |
| `lexicon._LONG_VERB` | 2 | 0 | 0 | 0 |
| `lexicon._VERB`、`_QUIT`、`_FILLERS`、`_alias_index` | 各 1 | 0 | 0 | 0 |
| `actions._dispatch` | 2 | 3 | 0 | 10 |
| `exec_context._FAIL_PREFIXES` | 4 | 0 | 0 | 1 |
| `exec_context._skipped` | 2 | 0 | 0 | 1 |
| `prefs_db._db_call` | 3 | 0 | 0 | 3 |
| `prefs_db._now` | 3 | 6 | 0 | 5 |
| `prefs_db._rng` | 1 | 2 | 0 | 4 |
| `llm_client._llm` | 2 | 4 | 8 | 4 |

## 3. 風險分級（初判，盤點後修正）

| 組 | 風險 | 理由 | 初步方向（盤點後由使用者決定） |
|---|---|---|---|
| `lexicon` 的正規式片段與詞表 | **高** | 改一個字會同時改變 Fast Path、範圍判斷、查詢分類、slow_path 的比對，並連動端點偵測（紅線 3） | 收斂成公開的比對 API 或公開常數，集中由 `text/` 提供 |
| `proc._run` | 中 | 它實際上是全專案唯一的外部指令入口；`rules/subprocess-needs-timeout` 等 4 條規則寫死這個名稱 | 改成公開名稱時，同步修改規則與規則測試 |
| `actions._dispatch`、`exec_context._FAIL_PREFIXES`、`_skipped` | 中 | 結果前綴決定 status（紅線 11），改錯會把失敗顯示成成功 | 改成公開名稱，或把共用的判斷收進 `exec` 的公開函式 |
| `prefs_db._now`、`_rng`、`_db_call` | 低 | 0030 第 3 條刻意以模組屬性提供，讓測試整個換掉；改名會讓測試的 patch 失效 | 可能維持現狀，列為正式例外 |
| `llm_client._llm` | 低 | 紅線 2 明訂 LLM 呼叫只走它；規則與文件寫死這個名稱 | 可能維持現狀，列為正式例外 |

## 4. 盤點方法（Haiku subagent 蒐集 → 主代理審查 → 記錄）

### 4.1 分工

| 誰 | 做什麼 |
|---|---|
| Haiku subagent（`model: haiku`，**唯讀**） | 對 §2 的每個名稱（含套件內 4 條），列出以下資料：<br/>• 定義位置（檔案:行）<br/>• 產品程式中每一處使用（檔案:行，以及用途的一句話）<br/>• 測試 patch 它的地方（`monkeypatch.setattr`／`mock.patch`），以及 patch 的寫法是模組屬性還是字串路徑<br/>• `rules/`、`rule-tests/`、`.importlinter`、AGENTS 紅線、ADR、flows 中寫到它的地方<br/>• 同名但不同物的誤判，要明確標出排除<br/>輸出成 §5 的表格格式 |
| Subagent 不得做的事 | 修改任何檔案；commit；猜測用途。看不出用途時寫「不明」 |
| 主代理 | • 用 `git grep`／AST 重跑每個名稱的使用處數量，與 subagent 的表逐項對數字，不一致的自己查<br/>• 抽查每組至少 2 處用途描述<br/>• 依 §3 修正風險分級，提出每組的處理建議<br/>• 寫進 §5，交給使用者決定 |

### 4.2 驗收（盤點這一步本身）

| 項目 | 通過標準 | 失敗時 |
|---|---|---|
| 涵蓋 | §2 的 23 條＋套件內 4 條，每條在 §5 都有一列 | 補齊 |
| 數字可重現 | §5 每列的使用處數量，主代理用附錄 A 的指令重跑結果相同 | 以重跑結果為準，並註明 subagent 錯在哪 |
| 誤判 | 同名不同物的已逐一排除，並註明排除理由 | 修正 |
| 決定 | 使用者對每組選定：改公開名稱／收斂成公開 API／維持現狀並列為正式例外 | 等使用者決定，不自行開工 |

### 4.3 盤點後

- 決定改名或收斂的組，另開實作計畫，照 AGENTS 的流程走：
  - 新增 ADR。
  - 同步 `rules/`、紅線、flows。
  - 每個階段驗證、commit、push。
- 決定維持現狀的組，寫進 `module-deps.md` 的結構債，並註明「刻意保留」的理由。
- 要不要加一條檢查，擋住**新增**的跨套件私有名稱，屆時再決定。可以用 ruff 規則（需先確認 ruff 0.17.6 有沒有可用的規則），或用 ast-grep／import-linter 自寫規則。

## 5. 盤點結果

在 eb5059f 上，用附錄 A 的腳本重跑：`modules 46  upward 0  func_imports 0  private 43`，與搬檔時相同（27 對模組）。套件內的 4 對另外有：`actions → exec_context`、`front_tools → music_tools`、`query_intent → domain`、`normalize → lexicon`。

數字欄的算法：「產品」是 `mac_ai/` 裡有該名稱的檔案數（不含定義檔，不含同名不同物）；「測試」是 `tests`、`bench`、`scripts` 的行數；「規則」是 `rules`、`rule-tests`、`.importlinter` 的行數；「文件」是 AGENTS、ARCHITECTURE、README、`docs/`（不含 plans）的檔案數。

| 名稱 | 定義 | 產品 | 測試（patch 寫法） | 規則 | 文件 | 用途摘要 | 風險 | 建議 |
|---|---|---|---|---|---|---|---|---|
| `_compact` | `text/lexicon.py:93` | 7 | 3（0 個 patch；`conftest.py:262` 與 `test_domain.py` 直接呼叫） | 0 | 2 | 去掉空白、底線、連字號並轉小寫，所有比對前的正規化 | 高 | 改公開名稱 |
| `_alt` | `lexicon.py:76` | 5 | 0 | 0 | 0 | 詞串轉成正規式交替式（長詞在前） | 高 | 改公開名稱 |
| `_OPEN`、`_QUIT`、`_VERB`、`_LONG_VERB`、`_FILLERS` | `lexicon.py:81-84,73` | 3、1、1、2、1 | 0 | 0 | 0 | 由詞庫組出的動詞、贅詞正規式片段；`fast_path`、`query_intent`、`slow_path`、`normalize` 用 | 高 | 改公開名稱 |
| `_alias_index` | `lexicon.py:132` | 1（`slow_path`） | 0 | 0 | 0 | 回傳 `{_compact(別名): App}` | 低 | 改公開名稱 |
| `_REALTIME_RE`（套件內） | `intent/domain.py:34` | 1（`query_intent`） | 0 | 0 | 0 | 即時性詞彙的正規式 | 低 | 改公開名稱 |
| `_run` | `macos/proc.py:6` | 9 | 25（6 行是模組屬性 patch，0 個字串路徑） | 23 | 8 | 全專案唯一的外部指令入口，回傳 `(ok, text)` | 中 | 改公開名稱，與規則、`dry_run` 同一個階段改（見下） |
| `_dispatch` | `exec/actions.py:33` | 2 | 3（1 個模組屬性 patch） | 0 | 5 | 分派工具呼叫並維護 `ExecContext` | 中 | 改公開名稱 |
| `_FAIL_PREFIXES` | `exec/exec_context.py:11` | 4（含套件內 `actions`） | 0 | 0 | 1 | 失敗前綴 tuple，決定結果 status（紅線 11） | 中 | 改公開名稱 |
| `_skipped` | `exec_context.py:90` | 2（含套件內 `actions`） | 0 | 0 | 1 | 回傳「⏭️ 略過…：前一步失敗」 | 中 | 改公開名稱 |
| `_db_call` | `state/prefs_db.py:16` | 3 | 0 | 0 | 3 | DB 呼叫包裝：`sqlite3.Error` 時記 `db_error` 並回 `None` | 低 | 改公開名稱 |
| `_now` | `prefs_db.py:12` | 3（全部 `prefs_db._now()`，模組屬性） | 6（5 行字串屬性 patch，5 檔） | 0 | 2 | 可注入的時間函式 | 低 | 維持現狀，列為正式例外（0030 第 3 條） |
| `_rng` | `prefs_db.py:13` | 1 | 2（1 個字串屬性 patch） | 0 | 2 | 可注入的亂數產生器 | 低 | 維持現狀，列為正式例外（同上） |
| `_llm` | `llm/llm_client.py:65` | 2 | 4（0 個 patch，測試換的是 `_chat`） | 8 | 5 | 所有 LLM 呼叫的唯一入口（紅線 2） | 低 | 維持現狀，列為正式例外：規則與紅線寫死這個名稱，改名沒有維護上的好處 |
| `_control_op`、`_background_control`、`_record_control`（套件內） | `local_tools/music_tools.py:163,168,346` | 各 1（`front_tools`） | 0 | 0 | 1、5、5 | 播放控制的操作名稱、背景控制、事件記錄 | 低 | 改公開名稱 |

（使用者決定：全部尚未決定。）

### 5.0 要注意的相依

- **`_run` 與 `dry_run`**：[dry_run.py:96](../../../tests/support/dry_run.py#L96) 掃 `sys.modules`，只替換 `mod.__dict__.get("_run") is proc._run` 的模組，[test_dry_run.py](../../../tests/unit/exec/test_dry_run.py) 也依賴它。改名時這一行要同步，否則 dry-run 會靜默找不到目標、**真的呼叫外部指令**。改完要用 dry-run 測試確認替換有生效（不是只看測試通過）。
- **`_run` 與規則**：`rules/subprocess-needs-timeout.yml`、`hot-path-no-io.yml`、`no-sleep-in-router.yml` 與對應 rule-tests、快照寫死這個名稱（23 行）。放寬規則不行，只能同步改名並重生快照。`subprocess-needs-timeout` 的 regex 有個 `actions` 分支，產品程式沒有對應，改名時順便確認要不要留。
- **`_dispatch` 的 patch**：[test_completeness.py:86](../../../tests/unit/stt/test_completeness.py#L86) patch 的是 `actions._dispatch` 這個模組屬性，`find_tools`、`front_tools` 是 `from … import _dispatch`，綁的是匯入當下的函式，所以這個 patch 不影響它們。該測試的目的是「分類不執行動作」（`classify` 本來就不呼叫 `_dispatch`），所以目前不會出錯，但改名時 patch 的字串要一起改。
- **`lexicon` 的 `_alt`、`_compact` 改名**：`compact`、`alt` 是很短的名稱，改公開名稱時要先確認使用端沒有同名的區域變數，並跑 `test_completeness.py`、`test_endpoint.py`（紅線 3）與 Fast Path 的 p95 基準。
- **強制檢查**：試過 ruff 0.17.6 的 `PLC2701`（`--preview`）。它只抓「從另一個第一方套件 import 私有名稱」，對 `mac_ai` 內部跑 `mac_ai/router` 結果是 0 筆（實測），不能用。要擋新增的跨套件私有名稱，只能自寫 ast-grep 規則或測試，是否做由使用者決定（§4.3）。

### 5.1 審查紀錄

- 2026-12-15：Haiku subagent（唯讀）交回 20 個名稱的清單。
- 主代理用 `git grep -w`（腳本在 scratchpad）與附錄 A 的腳本獨立重跑，與 subagent 逐項對數字：
  - 一致：測試、規則、文件三欄全部一致。
  - 產品程式檔數有三處原始值不同，原因都是 `-w` 會抓到非引用，subagent 已排除，我確認過：
    - `_run`：raw 13 檔，其中 4 檔是 `self._run` 方法（`db/__init__.py`、`web/youtube_client.py`、`ui_bus.py`、`stt/xasr_server.py`），排除後 9。
    - `_compact`：raw 8，多的 1 檔是 migration 的 SQL 註解，排除後 7。
    - `_dispatch`：raw 3，多的 1 檔是 `exec/__init__.py` 的 docstring，排除後 2。
- 抽查：
  - 讀原始碼確認 `_run`、`_FAIL_PREFIXES`、`_control_op`、`_background_control`、`_alias_index` 的定義與用途描述正確。
  - 讀原始碼確認 `slow_path` 的 `_compact` 用法、`front_tools` 對 `_dispatch`／`_record_control` 的使用。
  - 讀 [dry_run.py:96](../../../tests/support/dry_run.py#L96) 與 [test_completeness.py:86](../../../tests/unit/stt/test_completeness.py#L86)，確認 subagent 標為「推論」的兩項相依屬實（讀程式碼確認，沒有改名實驗）。
- 與 §3 初判不同：
  - `_alias_index`、`_REALTIME_RE`、`_control_op` 等只有 1 個使用端、0 測試、0 規則，風險降為低。
  - `_db_call` 沒有被測試 patch，與 `_now`、`_rng` 不同組，可以直接改名。
  - `_llm` 的測試不 patch 它（換的是 `_chat`），維持現狀的理由是「規則與紅線寫死」。

## 附錄 A：重跑分析的方法

- 搬檔完成後，套件就是 `mac_ai/router/` 底下的第一層子資料夾；根目錄的模組視為 `root`。
- 用 `ast` 掃 `mac_ai/router/**/*.py` 的兩種寫法：
  - `from mac_ai.router.<套件>.<模組> import <名稱>`
  - `from mac_ai.router.<套件> import <模組>` 之後的 `<模組>.<名稱>`
- 列出「使用端套件 ≠ 定義端套件，而且名稱以 `_` 開頭」的組合。
- 目錄上限計畫的 A11 用的是同一個方法。下面是它的最終版本（目錄上限計畫 P3，2026-12-13）。
  - 用法：把內容存成 scratchpad 的 `a11.py`，在 repo 根目錄執行 `python a11.py .`。
  - 依模組短名稱對應到分組，所以搬檔前後都能跑。新增或搬移 router 模組時，要同步更新 `GROUP` 與 `RANK`。
  - 輸出第一行是 `modules 46  upward 0  func_imports 0  private 43`（P0～P3 都相同）。`PRIV` 各行是「使用端 定義端 名稱」。
  - 計法：同一個名稱在同一對模組之間只算一次，所以是 43 個名稱、27 對模組。§2 的 23 條是較早的計法。

```python
"""A11：router 套件間依賴分析（搬檔前後都能跑：以模組短名稱對應到新分組）。
印出：往上依賴條數、router 內函式內 import 數、跨套件私有名稱條數與清單。"""
import ast, sys
from collections import defaultdict
from pathlib import Path

GROUP = {
    "pipeline": "root/pipeline", "slow_path": "root/slow_path", "task_runner": "root/task_runner",
    **{m: "local_tools" for m in "local_actions find_tools front_tools music_tools answer_tools".split()},
    **{m: "exec" for m in "actions exec_context browser_tools system_tools screen_tools chat_tools".split()},
    **{m: "background" for m in "agent tasks narrator".split()},
    **{m: "chat" for m in "companion emotion_va memory".split()},
    **{m: "llm" for m in "llm_client cloud_client tools".split()},
    **{m: "web" for m in "search_client weather_client youtube_client".split()},
    **{m: "state" for m in "prefs_db music_prefs search_prefs weather_prefs profile_store choices sources weather_followup".split()},
    **{m: "intent" for m in "fast_path domain action_plan query_intent catalog".split()},
    **{m: "macos" for m in "proc native context".split()},
    **{m: "text" for m in "lexicon normalize hant pinyin".split()},
}
RANK = {"root/pipeline": 0, "root/task_runner": 1, "root/slow_path": 2, "local_tools": 3, "exec": 4,
        "background": 5, "chat": 6, "llm": 7, "web": 7, "state": 7, "intent": 8, "macos": 9, "text": 10}
ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".") / "mac_ai" / "router"
files = {p.stem: p for p in ROOT.rglob("*.py") if p.stem != "__init__"}
assert set(files) == set(GROUP), (set(files) ^ set(GROUP))


def target(modpath):
    """mac_ai.router[.sub].name → 短名稱；不是 router 模組回 None"""
    if not modpath or not modpath.startswith("mac_ai.router"):
        return None
    last = modpath.split(".")[-1]
    return last if last in GROUP else None


upward, func_imports, private = [], [], []
edges = defaultdict(int)
for name, path in sorted(files.items()):
    tree = ast.parse(path.read_text())
    src = GROUP[name]
    top = set(id(n) for n in tree.body)
    alias = {}  # 區域名稱 → 被 import 的 router 模組短名稱
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        deps = []  # (短名稱, 匯入的名稱或 None)
        if isinstance(node, ast.ImportFrom):
            t = target(node.module)
            for a in node.names:
                if t:
                    deps.append((t, a.name))
                elif node.module in ("mac_ai.router",) or (node.module or "").startswith("mac_ai.router."):
                    sub = target(f"{node.module}.{a.name}")
                    if sub:
                        deps.append((sub, None))
                        alias[a.asname or a.name] = sub
        else:
            for a in node.names:
                t = target(a.name)
                if t:
                    deps.append((t, None))
                    alias[a.asname or a.name.split(".")[0]] = t
        if deps and id(node) not in top:
            # 頂層 try/if 內也算頂層以外；這裡只看是否在函式內
            func_imports.append((name, ast.unparse(node)))
        for t, imported in deps:
            dst = GROUP[t]
            if dst == src:
                continue
            edges[(src, dst)] += 1
            if RANK[dst] <= RANK[src] and not (src.startswith("root") and dst.startswith("root") and RANK[dst] > RANK[src]):
                upward.append((name, t))
            if imported and imported.startswith("_"):
                private.append((f"{src}/{name}", f"{dst}/{t}", imported))
    for node in ast.walk(tree):  # 模組別名上的私有屬性：proc._run
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in alias \
                and node.attr.startswith("_") and not node.attr.startswith("__"):
            t = alias[node.value.id]
            if GROUP[t] != src:
                private.append((f"{src}/{name}", f"{GROUP[t]}/{t}", node.attr))

# 函式內 import：不在模組 body 頂層，且位於 FunctionDef 內
fi = []
for name, path in sorted(files.items()):
    tree = ast.parse(path.read_text())
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for n in ast.walk(fn):
                if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("mac_ai.router"):
                    fi.append((name, ast.unparse(n)))
                if isinstance(n, ast.Import) and any(a.name.startswith("mac_ai.router") for a in n.names):
                    fi.append((name, ast.unparse(n)))
private = sorted(set(private))
print(f"modules {len(files)}  upward {len(upward)}  func_imports {len(fi)}  private {len(private)}")
for u in upward: print("  UP", u)
for f in fi: print("  FI", f)
for p in private: print("  PRIV", *p)
```
