# 真實環境測試：一律在黑箱隔離環境跑

凡是用到真的模型、真的路由、真的 Electron 或真的辨識引擎的測試與驗收，都照這份。離線測試的分層、指令與「改什麼跑什麼」看 [testing.md](testing.md)。

**黑箱**：從輸入到「決定做什麼」都是真的；會動到使用者電腦的那一端換成記錄器、假的系統 API，或放到使用者看不見的地方。

**為什麼**：使用者在同一台電腦上工作。2026-12-27 測試另開的子程序沒有隔離，兩次真的暫停了使用者的音樂並開 YouTube；同一天使用者決定實機項目改在黑箱驗收，2026-12-30 定為全專案守則。

## 1. 守則

1. **AI 助手不在使用者的電腦上做實機操作**：不真的開關 App、送鍵、改音量或亮度、播放音樂、截圖、鎖定、睡眠、開麥克風，也不在使用者正在用的畫面上開視窗。macOS 與 Windows 都一樣。
2. 計畫或驗收表寫「實機」的項目，改跑對應的黑箱（§2）。黑箱測不到的部分列為「尚未驗證」，由使用者自己操作；不逐項請求實機授權。
3. **黑箱通過不等於實機通過**，回報時分開寫（§6）。
4. 不寫專案正式的 `data/` 與 `logs/runtime/`，資料庫、記憶、執行紀錄都用暫存。測試報告可以寫到 `logs/` 底下各腳本自己的資料夾。
5. 隔離只放在 `tests/support/`、`bench/` 與測試裡，產品程式不加 dry-run 分支（[0037](../decisions/0037-three-tier-routing.md)）。
6. **隔離不等於免費**：黑箱裡的雲端與搜尋是真的，會產生費用，跑之前先告訴使用者大約幾次呼叫並取得同意。
7. 沒有隔離的入口（§4 的「不可代跑」）不能因為「只跑一句」就用。需要時先補隔離，補不了就停下來說明。
8. 跑的時候用低優先權、少量平行，不搶使用者的 CPU；只停自己啟動的程序。

## 2. 選哪一種隔離

| 要驗證 | 用 | 真的部分 | 假的部分 |
|---|---|---|---|
| 路由、守門、雲端選的工具與參數、回話 | **dry-run**：`tests/support/dry_run.py` | Fast Path、Chat、Agent、`validate_calls`、雲端 | 工具函式只記錄；子程序、系統 DLL 等一律擋下 |
| 工具與平台實作（Windows、macOS） | **假系統 API**：離線測試，例如 `tests/unit/windows/`、`tests/unit/exec/` | 路由、工具、平台實作 | 只有系統 API |
| 桌面角色、聊天室視窗（Windows） | **看不見的獨立桌面**（Win32 desktop）跑真的 Electron | Electron、匯流排、視窗行為 | 使用者看不到，也不搶焦點 |
| 語音辨識到路由 | **合成語音檔或假麥克風**＋真的辨識引擎，後面接 dry-run | 辨識引擎、喚醒、路由 | 麥克風、喇叭、工具 |

- 工具本體在 dry-run 裡不會執行。改到工具或平台實作時，只跑 dry-run 不夠，要加假系統 API 那一列。
- 獨立桌面目前**沒有現成腳本**（2026-12-27 用的是臨時腳本），也沒有前景視窗，所以「不搶走前景」只能由使用者確認。macOS 沒有對應做法，桌面角色在 macOS 只跑 `node --test`，其餘由使用者執行。

## 3. 防護擋得到什麼

| 防護 | 擋下 | 擋不到，要自己處理 |
|---|---|---|
| `tests/support/dry_run.py` 的 `dry_run()` | 工具函式、`subprocess.run`／`Popen`、`proc._run`、`native` 的操作、`native_guard` 擋的全部；偏好資料庫、對話記憶、正規化／延遲／指令紀錄改用暫存 | 網路（真的會連，也會讀 `.env`）、音訊、另開的子程序、`task_runner.start()` 寫的 `logs/runtime/tasks.jsonl`（自己建 `TaskRunner`，不傳 `log_path`） |
| `tests/support/native_guard.py` 的 `install()` | 產品程式載入系統 DLL、`comtypes`／`winrt`／`Pillow`，以及 `os.startfile`、寫登錄檔；預設也擋經 `proc` 起的子程序 | 安裝之前就載入並快取的 DLL：先裝防護，再呼叫任何 `osapi` |
| `tests/support/native_guard.py` 的 `block_audio()` | 真的 `sounddevice`（一載入就會初始化音訊裝置） | 要在 import `main`、`mac_ai.stt.mic` 之前呼叫 |
| `tests/conftest.py`（離線測試與 `-m cloud` 自動套用） | 上面的系統防護與音訊、前景、已安裝 App、正式的資料庫與紀錄，繞過時測試會失敗；離線測試另外擋網路 | 標了 `app`、`live`、`real_os` 的測試**不套用**系統防護；另開的子程序也不受保護 |

## 4. 現有入口能不能跑

| 入口 | 可否代跑 | 說明 |
|---|---|---|
| `pytest`（離線，預設） | 可 | 已隔離 |
| `python bench/tool_calls.py fast` | 可 | dry-run，不呼叫雲端 |
| `python bench/routing_latency.py` | 可 | 唯讀掃描已安裝 App，不執行動作 |
| `python bench/tool_calls.py agent`／`compare`、`bench/chat_dispatch.py`、`bench/agent_main.py` | 可，先問費用 | dry-run＋真雲端 |
| `python bench/agent_probe.py`、`bench/chat_prompt.py`、`bench/web_answer_latency.py` | 可，先問費用 | 只呼叫雲端（最後一個加搜尋），不執行工具 |
| `python bench/web_answer.py` | 可，先問費用 | 自帶系統防護與假的開網頁；正規化紀錄仍可能寫進 `logs/runtime/` |
| `pytest -m live`、`scripts/stt_bench.py` | 可 | 靜音或音檔餵辨識伺服器，不碰麥克風、不執行動作；使用者自己的助手正在用 8765 埠時不要跑 |
| `pytest -m cloud`（含 `scripts/acceptance.py run --cloud`） | 可，先問費用 | 系統操作一律擋下，繞過時測試會失敗（`tests/runtime/test_cloud_guard.py`）。期望值照 macOS 的指令寫，Windows 上代名詞與看圖兩項不會通過 |
| `pytest -m app`（含 `scripts/acceptance.py run --app`） | **不可代跑** | 真的操作 Safari、Finder、Terminal、VS Code |
| `python main.py`（含 `--text`、`--ui`） | **不可代跑** | 真的執行動作、打真的雲端、寫正式 `data/` |
| `scripts/ui/ui_demo.py`、`ui_motion.py`、`ui_perf.py` | 只能在獨立桌面 | 直接跑會在使用者的畫面上開視窗 |
| `scripts/record_human.py` | **不可代跑** | 真的麥克風 |

新增或修改入口的隔離方式時，同一個 commit 更新這張表。

## 5. 寫新的黑箱腳本

一次性的腳本放在 repo 外的暫存資料夾；要重複跑的放 `bench/`。Fast Path 的最小骨架（第一個參數是 repo 根目錄）：

```python
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from support import native_guard
native_guard.block_audio()  # 要在載入產品程式之前

from mac_ai.router import pipeline
from mac_ai.router.osapi import front as os_front
from support.dry_run import dry_run

with dry_run() as run, \
        mock.patch.object(os_front, "read_front", lambda: None), \
        mock.patch.object(os_front, "read_host", lambda app: ""):  # 前景固定，不讀使用者的視窗
    pipeline.process_voice_command("打開小算盤")
    calls, blocked = list(run.calls), list(run.blocked)

assert calls == [("control_mac_app", {"app_name": "Calculator", "action": "open"})], calls
assert blocked == [], blocked
```

- 會走到雲端 Chat 或背景 Agent 的句子，用 `bench/chat_dispatch.py` 的 `Session`：它已經處理好 `TaskRunner`、前景與已安裝 App。
- **另開的 Python 子程序不會繼承任何防護**，要在子程序的程式碼裡自己裝：先 `native_guard.block_audio()`，再 `native_guard.install(setattr, touched, subprocesses=False)`，固定 `config.WINDOWS`，把 `subprocess.run` 與 `urlopen` 換成假的，資料庫指到暫存，最後檢查 `touched == []`。範例見 `tests/runtime/music/test_music_db_runtime.py`。
- 新增會碰作業系統的入口時，先確認防護擋得到（在 `tests/unit/exec/test_dry_run.py` 加攔截案例），再寫功能。

## 6. 通過標準與回報

黑箱結果要同時符合：

1. **隔離成立**：`run.blocked`（或 `touched`）是空的。不是空的代表有路徑繞過記錄器，就算動作結果正確也判不通過，先查出是哪條路徑。
2. **行為正確**：工具名稱、參數與次數符合預期；不該動作的句子是 0 次。
3. **內容另外核對**：模型的回話要看過，不能只看結束碼。
4. **收乾淨**：沒有殘留的程序、埠號與暫存檔，`git status` 沒有多出檔案。

回報分三段寫：

- **黑箱通過**：跑了哪個入口、哪一種隔離、幾句、結果。
- **尚未驗證（實機）**：黑箱測不到的部分，例如 App 真的打開、喇叭真的變大聲、真人語音。
- **沒跑**：原因，例如費用未同意、沒有隔離方式、缺模型檔。
