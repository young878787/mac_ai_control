# 跨套件私有名稱盤點（待回頭處理）

- 日期：2026-12-13
- 狀態：**待盤點**。排在 [目錄上限計畫](../completed/2026-12-13-dir-file-limit.md) 完成之後；開始前要先向使用者確認。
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

（尚未開始。格式：）

| 名稱 | 定義 | 使用處（數） | 測試 patch（數、寫法） | 規則／紅線／ADR | 用途摘要 | 風險 | 建議 | 使用者決定 |
|---|---|---|---|---|---|---|---|---|

### 5.1 審查紀錄

（主代理逐次記錄：subagent 交回的時間、與重跑結果不一致的項目、抽查結果、修正內容。）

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
