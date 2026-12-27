# Windows 完整支援：語音助手、桌面角色與開發驗收

- 日期：2026-12-27
- 狀態：**已結案**（2026-12-27）。P0～P10 都已實作，目前有效的決策見 [ADR 0043](../../decisions/0043-osapi-platform-layer.md)～[0049](../../decisions/0049-ci-offline-pytest.md)。**黑箱驗收除 B14 外通過，B14 沒達標準（10/12），使用者接受；B16、B17、B18 只有部分驗收。Windows 實機、真人語音、桌面角色畫面與 macOS 實機（C3）都沒有執行**，結案時照使用者要求直接結案，未驗證項目見 §6.2 右欄與 §6.4，不可當成已通過，所以 §6.5 的勾選保持空白。遠端 CI 以合併這個分支的 PR 檢查結果為準。本文件為 Windows 移植主計畫，W1～W11 見 §2，完成條件見 §6.5。
- 分支：`windows`
- 目標平台：Win10 22H2 為實機驗收基準；Win11 標示「依文件相容、未實測」（使用者沒有 Win11 電腦）
- 會修改的決定（變更生效時同步新增 ADR、註記舊決定並更新索引與守則，結案時核對）：
  - [0005](../../decisions/0005-local-first-find.md)：Windows 用 Windows Search；開檔改白名單。
  - [0006](../../decisions/0006-front-window-target.md)：前景的讀法依平台不同，對象順序不變。
  - [0008](../../decisions/0008-native-front-action.md)：Windows 的按鍵白名單。
  - [0019](../../decisions/0019-music-play.md)：Windows 點歌不沿用舊分頁；播放控制改用 GSMTC。
  - [0002](../../decisions/0002-stable-prompt-prefix.md)／[0042](../../decisions/0042-single-route-chat-agent.md)：提示詞每個平台一份，各自逐字穩定。
  - [0026](../../decisions/0026-import-linter.md)：新增 `osapi`、`windows` 兩個子套件的層。

---

## 1. 目標與範圍

**目標**：Windows 與 macOS 並列為一級支援平台。使用者能從乾淨環境啟動文字、語音或桌面模式，開發者能在 Windows 獨立修改、測試、量測及驗收共用功能。Mac 原生行為仍由 Mac 驗證。

**涵蓋**：X-ASR 收音到指令執行、Fast Path、24 個工具、19 個常用功能、Chat 與背景 Agent、看畫面、天氣、網路問答、站內搜尋、點歌、Electron／Live2D、開發工具及 CI。各平台差異與無法執行時的回報須逐項驗證。

**不變**：

- 意圖判斷、守門、端點偵測的規則。
- 工具名稱（含 `control_mac_app`）、參數、`✅／❌／⚠️／⏭️` 結果格式。
- Mac 的行為、指令參數與提示詞（逐字相同）。

**不在範圍**：語音模型重訓與辨識準確度優化、安裝包、發布部署、Win11 實機驗收。語音協定、實際收音、辨識結果到動作的正確性仍須驗收。

---

## 2. 決定（使用者 2026-12-27 同意）

| # | 項目 | 決定 |
|---|---|---|
| W1 | 架構 | 新增 `mac_ai/router/osapi/`（依平台選實作）與 `mac_ai/router/windows/`；詞庫加平台欄位；同步 `.importlinter` |
| W2 | 套件 | 只在 Windows 安裝 `comtypes`、`winrt`（`winrt-runtime`、`winrt-Windows.Media.Control` 與相依的 `winrt-Windows.Foundation*`）、`Pillow` |
| W3 | 按鍵白名單 | Ctrl 組合鍵、Alt+←／→、F11、PageUp／PageDown。擋 Alt+F4、Win 鍵、Delete、任意打字 |
| W4 | 點歌 | 先暫停目前的音樂，再開新分頁（代價：分頁會累積） |
| W5 | 開檔 | 只開詞庫 `file_kinds` 的類型；`other_ext`（`py`、`js`、`html`、`zip` 等）與其他類型一律只顯示 |
| W6 | Win11 | 不做實機驗收，只標示依文件相容 |
| W7 | windows-mcp | 只參考做法，不接進執行流程（理由見 §4.3） |
| W8 | 桌面 | Electron／Live2D 納入同一計畫，沿用現有分層、rig、UI Bus 與動作門檻 |
| W9 | 開發 | 支援 PowerShell 乾淨安裝、Python 與 Node.js 開發、詞庫、維護腳本、Bench、Windows CI |
| W10 | 語音 | Windows 預設 X-ASR，沿用 WS 協定、SttClient、端點偵測與 EP_*，驗收完整語音操作鏈 |
| W11 | 共用核心 | 共用路由、工具驗證、任務、記憶、資料庫與 UI 協定。差異限 OS 操作、平台資料與必要提示詞，不另建 Windows 路由或 Agent |

---

## 3. 相容性盤點

### 3.1 工具（24 個）

以下是設計盤點。「可」代表有候選做法，實測狀態以 §3.4、§3.6 與後續驗收紀錄為準。

| 結果 | 工具 |
|---|---|
| 不用改底層（4） | `get_weather`、`remember_home`、`web_answer`、`music_top` |
| 換底層，保留工具契約（15） | `control_mac_app`、`set_system_volume`、`volume_step`、`adjust_screen_brightness`、`system_power_action`、`keep_awake`、`open_project`、`web_search_or_open_url`、`context_search`、`open_source`、`open_folder`、`find_file`、`pick_choice`、`federated_search`、`read_screen` |
| 行為有差（5） | `browser_tab`、`front_action`、`play_media`、`music_replace`、`music_feedback` |

行為差異：

- `browser_tab`：瀏覽器要在最前面（或同句剛開）才操作，否則回 ⚠️。Mac 可以操作背景的瀏覽器。
- `play_media`、`music_replace`：不能改舊分頁的網址，每次開新分頁（W4）。
- `music_feedback`：GSMTC 沒有 YouTube 影片編號，只能用歌名比對；對不上就回 ⚠️，不寫事件。
- `control_mac_app` 的關閉：只送 `WM_CLOSE`，不強制結束程序；按關閉後縮到系統匣的 App 要如實回報。

### 3.2 常用功能（詞庫 `app_shortcuts`，19 個）

| 功能 | Windows 做法 | 狀態 |
|---|---|---|
| `close_window` | 對前景視窗送 `WM_CLOSE` | 可 |
| `new_window` | Ctrl+N；編輯器 Ctrl+Shift+N | 可 |
| `minimize` | `ShowWindow` | 可 |
| `zoom_in`、`zoom_out` | Ctrl+=、Ctrl+- | 可 |
| `page_back`、`page_forward` | Alt+←、Alt+→ | 可 |
| `page_top` | Ctrl+Home | 可 |
| `scroll_down`、`scroll_up` | PageDown、PageUp | 可 |
| `play_pause`、`next_track`、`prev_track` | GSMTC | 可 |
| `editor_sidebar`、`save` | Ctrl+B、Ctrl+S | 可 |
| `terminal_new_tab` | Ctrl+Shift+T（Windows Terminal 官方預設） | 可 |
| `fullscreen` | F11，只支援瀏覽器、編輯器、終端機 | 有條件 |
| `editor_terminal` | Ctrl+`，要先確認不會被注音輸入法攔走 | 有條件 |
| `terminal_clear` | 驗證 Windows Terminal 的 `clearBuffer` 是否有可確認的既有綁定，不輸入命令、不改使用者設定 | 待驗證，無法確認回 ⚠️ |

合計：可 16、有條件 2、待驗證 1。19 項都列入 B7。

### 3.3 App 名稱

- 新增：Microsoft Edge（目前詞庫沒有）。
- 對應：Finder → 檔案總管、Terminal → Windows Terminal、Notes → 記事本、System Settings → 設定、Calculator → 小算盤。
- 不支援：Safari、iTerm。回「沒有安裝」，不偷換成別的 App。

### 3.4 API 與系統版本

「實測」＝2026-12-27 在 Win10 22H2（build 19045）唯讀執行過。Win11 全部是依文件相容、未實測。

| 能力 | API | 最低版本 | Win10 |
|---|---|---|---|
| 前景 App | `GetForegroundWindow`＋`QueryFullProcessImageNameW` | Win2000／Vista | 實測 p50 0.04 ms |
| 拼音、簡轉繁 | `icu.dll`（`utrans_*`） | 1903 | 實測，結果正確 |
| 開 App | `ShellExecuteW`；商店 App 用 `IApplicationActivationManager` | XP／Win8 | 未測 |
| App 清單 | 開始功能表（AUMID） | Win10 | 實測 432 筆、724 ms，含雜項要過濾 |
| 關 App | `WM_CLOSE` | 全部 | 未測 |
| 音量、靜音 | `IAudioEndpointVolume` | Vista | 實測讀取 6～11 ms |
| 亮度 | 先 WMI `WmiSetBrightness`，再 DDC/CI | Vista | 這台 WMI 不支援；DDC/CI 實測讀取 75 ms |
| 深色模式 | 寫使用者登錄值並廣播 | Win10 | 未測；**沒找到官方設定 API，Win11 風險最高** |
| 鎖定 | `LockWorkStation` | XP | 未測；非同步，成功只代表已送出 |
| 睡眠 | `SetSuspendState` | XP | 未測；需要 `SE_SHUTDOWN_NAME` 權限 |
| 防止睡眠 | `SetThreadExecutionState` | XP | 未測；用專屬執行緒持有 |
| 瀏覽器網址 | UI Automation 讀網址列 | Win8（`IUIAutomation2`） | 實測 17～63 ms |
| 按鍵 | `SendInput` | Win2000 | 未測 |
| 播放控制 | GSMTC | 1809 | 實測讀取（從 Python 抓到 1 個來源） |
| 檔案搜尋 | Windows Search（OLE DB，唯讀） | Vista | 實測 4～99 ms |
| 系統資料夾 | `SHGetKnownFolderPath` | Vista | 實測 |
| 截圖 | Pillow `ImageGrab` | Windows 單視窗需 Pillow ≥ 11.2.1 | 實測 4K 縮成 1280 JPEG：84 KB、658 ms |

不使用 Windows Graphics Capture：免邊框設定（`IsBorderRequired`）要 build 20348 以上，Win10 沒有。

### 3.5 盤點發現的問題

1. **紀錄檔的家目錄遮蔽在 Windows 失效（隱私）**：`mac_ai/assistant.py:75`、`mac_ai/router/background/tasks.py:211` 是在 `json.dumps` 之後才把家目錄換成 `~`。JSON 會把反斜線寫成兩個，所以比對不到，含使用者名稱的路徑會寫進紀錄檔。
2. **「文件」資料夾可能被 OneDrive 改位置**：不能用 `~/Documents`，要用 `SHGetKnownFolderPath`。
3. **「下載」預設可能不在索引內**：微軟的傳統索引清單沒有列「下載」。沒有索引時改為直接掃描該資料夾。
4. **Chrome 網址列沒有 `https://`**：現有的 `context.parse_host` 會回空字串，讀取端要補上；網址列有鍵盤焦點（正在打字）時不採用。
5. **`.env` 權限檢查誤報**：`cloud_client._check_env_mode` 用 Unix 權限位元，Windows 上會一直提醒 `chmod 600`。
6. **沒有副檔名的檔案都會被當成可執行檔**：Windows 的 `os.access(X_OK)` 判斷不出執行權限。
7. **計時精度**：Python 3.12 在 Windows 的 `time.monotonic` 每格 15.6 ms。端點偵測門檻都在 100 ms 以上，先區分計時、連線與排程問題，保留產品門檻與有效測試，不預設放寬容差。
8. **桌面角色（P8）**：預設快捷鍵 Alt+Space 與 Windows 視窗選單衝突；聊天室的置頂層級可能被工作列蓋住；`setVisibleOnAllWorkspaces` 在 Windows 沒有作用。

### 3.6 測試基線（Windows，2026-12-27）

| 測量 | 結果 | 解讀 |
|---|---|---|
| 初次離線 `pytest` | 59 failed、4082 passed、37 skipped、13 deselected | 另有兩個 X-ASR `test_a2_bad_config_is_protocol_error_1002` 首次失敗、重跑通過，原因未明 |
| 定案前重跑（Python 3.12.9） | 58 failed、4083 passed、37 skipped、13 deselected，121.76 秒 | 兩次結果有差異，不能視為已修復。另見 STT 重連、退避、語音迴圈與 command log 失敗 |
| 僅在獨立程序把 `pinyin._ICU_LIB` 指向 `icu.dll` | 拼音、音樂偏好、YouTube client、搜尋、音樂路由共 248 passed，8.03 秒 | 拼音可沿用原演算法。未修改原始碼，未驗證 `hant.py` 的 CoreFoundation 替代方案 |
| `python bench/routing_latency.py` | 669 句 × 100 次，p50 0.029、p95 0.203、平均 0.061、最大 0.787 ms | 已暖快取，只量各子句 `match()` 加總，未含 App 掃描、前景讀取與執行 |

P0 依失敗案例分組重現，區分產品問題、平台專用 fixture 與不穩定測試。特別檢查 `time.tzset()`、`lsof`、POSIX 路徑斷言、遮蔽與斷線重試。保留時區、監聽範圍與安全斷言，改用等效可驗證的方式。

### 3.7 開發環境缺口

- 定案前本機 Python 3.12.9、Node.js 22.22.0，未安裝 `desktop/node_modules`。CI 使用 Node.js 24，現行工作只跑 Ubuntu，未跑 pytest。
- `scripts/stt_bench.py`、`scripts/ui/ui_perf.py`、`scripts/ui/ui_demo.py` 依賴 `ps`、`Electron.app` 或 `osascript`。`tests/runtime/test_ui_bus.py` 依賴 `lsof`。
- `bench/chat_dispatch.py` 預設 Safari，`tests/support/dry_run.py` 的底層防護偏向 Mac。`bench/tool_calls.py agent` 目前沒有切換平台提示詞的介面。
- `docs/guides/testing.md` 仍以模擬 Windows 和只測解碼為主，需隨 P7～P9 更新。

## 4. 設計

### 4.1 結構

```
工具（exec/、local_tools/）
   └─ router/osapi/        依 sys.platform 選實作，對上是同一組函式
        ├─ router/macos/     現有指令原樣搬入
        └─ router/windows/   front、apps、audio、display、power、uia、media、files、capture
```

- `windows/` 剛好 9 個模組，到單一資料夾上限（紅線 19），不能再加。`uia` 含按鍵，`files` 含搜尋、顯示、開檔、系統資料夾。
- 不做一次性大搬家：每個階段只把該階段用到的操作移到 `osapi`。
- C2 由上往下為 `intent → osapi → (macos | windows) → text`。兩個平台不能互相依賴。C4 禁止熱路徑碰平台 IO，C5 同步檢查網路 client 間接依賴。核對 C4、C5 的 `catalog` 例外，依賴消失就移除，新增例外須先確認。同步 `docs/flows/module-deps.md`。
- `macos/context.py` 的前景資料、站點解析與綁定判斷抽成共用純邏輯，與前景、網址列讀取分開。逐一核對 `fast_path`、`catalog`、`exec_context`、`slow_path`、背景 Agent、`task_runner`、`cloud_client` 及工具，避免直接引用 Mac 操作。保留 `validate_tool_call` 為唯一工具信任邊界。
- `router/__init__.py`、`osapi/__init__.py` 不預載平台實作。依 `sys.platform` 選擇，Windows 專用套件按需載入。平台欄位須同步檢查詞庫生成、別名、STT hints 與快捷功能，不覆寫個人專案路徑。

### 4.2 執行規則

- **逾時**：UIA 連線 2 秒、操作 5 秒（預設操作逾時是 20 秒，太長）；這是上限。前景快速讀取須另測延遲，逾時走既有退回鏈，不讓多次等待阻塞單執行緒。索引與備援共用 `FILE_SEARCH_TIMEOUT_S`（3 秒）。
- **COM**：盤點主執行緒、command worker、agent-N 及搜尋等實際呼叫端。每個需要 COM 的執行緒依 API 要求初始化與釋放，UIA 操作使用 MTA，介面物件不跨執行緒共用。
- **權限**：助手不以管理員執行。目標視窗權限較高時，`SendInput` 會被系統擋下而且查不出原因，所以送鍵前先比對權限，較高就回 ⚠️。
- **送鍵前**再次核對 HWND、PID 與目標身分，同程序換視窗也中止。標準名稱供路由使用，AUMID、執行檔身分與視窗識別只留在平台層。
- **開已在執行的 App**：先嘗試切到前景；系統拒絕時如實回報，不謊稱成功。
- **播放控制**：依播放狀態分別送播放或暫停，不用切換。
- **不走 PowerShell**：常用指令直接呼叫 API，不起子程序。
- **App 快取**：啟動時預熱。過期後背景更新，更新期間沿用上次成功快取，失敗不清空。不得在 `match()`、端點偵測或單句路由中同步掃描。
- **對象與媒體**：明說 → 同句剛開 → 前景 → 預設。GSMTC 以可確認的唯一有效來源作預設，多來源不明回 ⚠️。W4 先確認舊來源已暫停，再開新分頁。歌曲歸屬不明不寫偏好。
- **檔案**：已知資料夾仍受家目錄限制。搜尋、顯示與選擇後開檔都核對最終路徑，涵蓋 Junction、符號連結、捷徑、大小寫、無副檔名與 OneDrive 未落地項目。重新導向到家目錄外時明確回報限制，不自行擴大範圍。
- **畫面**：保留等待網頁、選定視窗、縮放與 JPEG 大小控制。Windows 指定視窗擷取失敗時不自動上傳整個桌面。明確要求螢幕才擷取螢幕。無金鑰不送出畫面，Mac 原有行為不變。

### 4.3 為什麼不直接用 windows-mcp

- 0.9.1 版要 Python 3.14 以上，本專案是 3.12；另外帶十幾個依賴。
- 提供 PowerShell、登錄檔、刪檔與任意打字，違反紅線 5、8；官方寫明不是沙箱。
- 官方標示動作間隔 0.2～0.5 秒；遙測預設開啟。
- 參考的部分：`comtypes` 接 UIA、逾時與元素數量上限、中文開始功能表名稱解析。

### 4.4 提示詞

- Windows 版是**獨立的一份字面常數**，不用字串組合（`rule:prompt-prefix-immutable`）。Mac 版一個字都不動。
- 只換平台用語（macOS → Windows、App 名稱範例），不增加規則、不增大。
- `docs/guides/prompt-spec.md`、`docs/guides/chat-prompt.md` 同步加上 Windows 版，由測試鎖住兩邊一致。

---

### 4.5 語音與桌面

- Windows 麥克風 → sounddevice → X-ASR → WebSocket → SttClient → 端點與喚醒判斷 → command worker → 共用路由 → 工具結果、日誌與 UI Bus。沿用 ADR 0020，不為單一引擎調整 EP_*。
- 沿用 Electron、PixiJS、Live2D、rig 與現有分層。UI Bus 只綁 127.0.0.1、驗 token、拒絕 Origin。聊天室主動展開只用 `showInactive()`，快捷鍵註冊衝突須可察覺，不覆寫系統設定。桌面差異留在視窗與平台操作，模型差異留在 rig。

### 4.6 開發與 CI

- 以 PowerShell 驗證乾淨 Python 3.12 venv，安裝共用依賴、X-ASR、W2 套件與測試依賴。沿用 README 的模型與桌面資產準備流程，明列缺件診斷、版本及 Windows 指令。Python 主入口為 `.venv\Scripts\python.exe main.py`，沿用 `--text`、`--ui`。桌面以 Node.js 24 對齊 CI，在 `desktop/` 執行 `npm ci`。
- Windows 能獨立執行 `build_vocab.py`、DB 維護、`log_view.py`、`record_human.py`、`stt_bench.py`、路由、工具、Chat 及 UI Bench。以暫存資料驗證 Unicode 路徑、UTF-8 輸出、SQLite 重建及詞庫一致性。CPU 沿用整機百分比，桌面統計涵蓋 Electron 程序樹。Windows 可用共用語料與真人錄音，`make_bench_corpus.py synth` 的 `say`／`afconvert` 保留 Mac 專用並明示限制。
- 保留 Ubuntu 靜態檢查與桌面工作。新增 Windows、macOS 離線 pytest，Windows 加桌面測試、型別與 lint。CI 不用真金鑰、不操作桌面、不要求麥克風或私有模型。原生硬體、真人與付費驗收另列，代管 runner 不能代替指定版本實機。

## 5. 實作步驟

每階段先補測試，再實作並跑 §6 共通檢查與該階段驗收。改流程時同步更新 flows，改契約或既有決定時依專案規則同步文件。只有使用者要求才 commit。

| 階段 | 內容 | 階段出口（另須通過 §6.1 適用項目） |
|---|---|---|
| P0 平台地基 | 乾淨安裝基線、離線與 dry-run 防護、日誌遮蔽、兩處 ICU、權限提示、路徑、時區、重連與計時失敗 | 離線 0 failed，B1、B2 |
| P1 平台架構 | osapi、C2／C4／C5、共用 context、App 身分、平台詞庫與快取 | 兩平台隔離、A3、A5c |
| P2 App 與系統 | 前景、App 掃描開關、專案、系統資料夾、音量、亮度、深色模式、鎖定、睡眠、防止睡眠 | B3～B6、C1 |
| P3 視窗操作 | UIA、焦點、權限與按鍵白名單，逐項驗證非媒體功能 | B7 非媒體 16 項、B8 |
| P4 瀏覽器與音樂 | Edge、Chrome、網址、分頁、站內搜尋、GSMTC、點歌、替換與回饋 | B7 媒體 3 項、B9、B10 |
| P5 檔案 | Windows Search、有限備援、檔案總管、選擇、跨來源搜尋及開檔白名單 | B11、B12 |
| P6 雲端與視覺 | 平台提示詞及工具描述一致性、截圖、Chat、Agent、天氣與網路問答 | B13、B14、A6 |
| P7 語音整合 | X-ASR 協定、收音、喚醒、端點、重連、服務收尾與語音動作 | B15、C2 |
| P8 桌面角色 | Electron、Live2D、聊天室、快捷鍵、視窗、UI Bus 與桌面驗收腳本 | B16、B17、A7 |
| P9 開發工具與 CI | 完成 §4.6 的開發、維護、Bench、CI 與 PowerShell 指南 | B18、A7、A8 |
| P10 全面回歸 | 雙平台回歸，核對 ADR、索引、flows、ARCHITECTURE、AGENTS、README 與指南 | C3、§6.5，完成後才歸檔 |

P5 驗收前 Windows 不開放開檔，能安全顯示時只顯示，否則回報尚未支援。

## 6. 驗收計畫

**共通處置**：任何一項沒過就停在該階段並回報原因，不進下一階段，不放寬標準。表中「失敗處置」是額外要做的事。

### 6.1 自動化（每階段）

| # | 項目 | 指令 | 通過標準 | 失敗處置 |
|---|---|---|---|---|
| A1 | 離線測試 | `pytest` | 0 failed；新增的 skip 都寫原因 | 修產品或測試，不用 skip 掩蓋產品問題 |
| A2 | 靜態檢查 | `ruff check`、`ast-grep test`／`scan`、`lint-imports`、`check_file_lines.py`（完整指令見 `AGENTS.md`） | 0 違規 | 修程式，不放寬規則 |
| A3 | 測試防護（P0 起） | `tests/conftest.py`、`tests/support/dry_run.py` 的攔截測試 | 首次實作原生操作前攔截真實 OS 寫入、送鍵與截圖，繞過模擬介面時測試失敗。後續每個平台入口都要覆蓋 | 沒過之前不寫後續功能 |
| A4 | Mac 不退化 | 現有比對指令參數與提示詞的測試 | 逐字相同 | 還原該次搬移 |
| A5a | 熱路徑速度 | `python bench/routing_latency.py`，改動前後各跑一次 | p50 不高於改動前的 1.1 倍 | 找出多出的 IO 或載入 |
| A5b | 暖快取完整路由 | 相同語料與機器，固定工具替身，從指令進入到工具派送前量測 | 改前後列 p50、p95、最大值，無新增前景讀取、網路、子程序或等待雲端 | 分解延遲來源 |
| A5c | 啟動與過期（P1 起） | 分測冷啟動、過期、更新中與更新失敗 | 記錄啟動與首句時間，用阻塞掃描替身證明已有快取時單句不等掃描且結果一致 | 檢查快取生命週期 |
| A6 | 路由與雲端（P6 起） | 離線模擬有／無金鑰、拒絕、逾時、前景 Chat 與背景 Agent | 無金鑰不發網路請求，守門與工具驗證不變，Agent 不重複 Fast 工具，回報符合結果 | 檢查共用路由與 prompt |
| A7 | 桌面（改動時及 P8 起） | `desktop/` 執行 `npm test`、`npm run typecheck`、`npm run lint` | 全部通過，分層、安全與動作門檻不變 | 定位平台差異 |
| A8 | CI（P9 起） | §4.6 工作矩陣 | 各工作通過，未獲授權推送時只記本機結果，遠端列待驗 | 分開記錄平台結果 |

### 6.2 Win10 實機與跨平台對照

涉及真實系統變更、畫面外送或雲端費用時先取得相應授權。使用測試資料並記錄原狀，驗收後還原。

> 2026-12-27 使用者決定：實機項目改用專案既有的黑箱環境驗收，不操作使用者的 Windows 電腦。做法分兩層：(1) `tests/support/dry_run.py`，路由是真的、工具只記錄；(2) 離線測試，路由、工具與 Windows 實作是真的，只有系統 API 是假的。黑箱通過不等於實機通過，實機結果一律另列「尚未驗證」。
>
> | # | 黑箱結果（2026-12-27） | 實機尚未驗證 |
> |---|---|---|
> | B3 | 通過：13 句各 3 次，5 個 App 開關、專案、資料夾；系統匣、權限不足、切不到前面都如實回報 | App 真的開關、縮到系統匣的行為、開專案、資料夾 |
> | B4 | 通過：視窗沒關掉時回 ❌ 並說明可能要存檔，只送一次關閉要求 | 記事本真的跳出存檔詢問 |
> | B5 | 通過：設定後讀回；讀回不符回 ❌；多螢幕部分不支援會說明 | 真的喇叭、兩台螢幕、深淺色切換 |
> | B6 | 通過：要求由專屬執行緒持有，取消與逾時都釋放 | `powercfg /requests` |
> | C1 | 通過：送出鎖定、睡眠要求（不是休眠） | 真的鎖定、睡眠與喚醒 |
> | B7 非媒體 16 項 | 通過：21 個句子各 3 次，按鍵與視窗操作正確、都有放開；Ctrl+` 在注音中文模式或讀不到狀態時回 ⚠️ 不送；`terminal_clear` 查到官方預設 Ctrl+Shift+K（1.23.20211 起），舊版回 ⚠️ | 真的 App 收到按鍵的效果、注音狀態的讀取、全螢幕進出 |
> | B8 | 通過：權限較高、讀不到權限、換程序、同程序換視窗都不送鍵也不回 ✅ | 真的管理員視窗 |
> | B7 媒體 3 項 | 通過：Chrome、Edge 來源各 3 次，播放與暫停分開送、送出後確認狀態 | 真的播放器收到控制 |
> | B9 | 通過：第二次暫停不會開始播放；點歌先暫停所有來源並確認停了才開新分頁，停不下來就不開；多來源、無來源、載入中回 ⚠️ 不動作；手動換歌、翻唱、現場版不寫回饋 | 真的 Chrome、Edge 點歌與換歌；YouTube 回報的標題格式 |
> | B10 | 通過：網址列補上 https://、打字中不採用；YouTube 在最前面時開站內搜尋 | 真的瀏覽器網址列（介面呼叫只在工作列上唯讀試過：第一次約 460 ms，之後約 35 ms） |
> | B11 | 通過：17 種可能會執行的檔案（含 `.exe`、`.bat`、`.ps1`、`.lnk`、`.js`、`.docm`、`a.pdf.exe`、沒有副檔名）說「打開」都只顯示；9 種文件會開 | 真的檔案總管顯示與開檔 |
> | B12 | 通過：10 個檔案（下載不在索引內、文件搬到 OneDrive）在索引正常、停用、卡住三種情況都全部找到且在 3 秒內；重名列清單；連到家目錄外的拒絕 | 真的檔案只唯讀量過耗時與筆數（索引 0.2～0.4 秒；很寬的條件會 3 秒沒找完並照實回報） |
> | A6 | 通過：無金鑰不連網也不動作；拒絕、逾時、重複工具、開啟失敗、截圖失敗都照實回報；Agent 與 Chat 用 Windows 版提示詞 | — |
> | B13 | 通過：遮擋、最小化、沒回應、全黑、4K 縮圖；指定視窗失敗不截整個螢幕、不送圖片 | Chrome／Edge 真的截圖、多螢幕、不同縮放比例；真的看圖回答 |
> | B14 | **沒達到標準，使用者 2026-12-27 接受現有結果**：見下方 | — |
> | B15 | 通過：真的 X-ASR 模型協定 7/7；假麥克風跑真的 `main.py` 兩輪，Ctrl+C 後 1.08／1.09 秒結束、結束碼 0，埠號釋放、沒有殘留程序與暫存檔；麥克風開不起來有 Windows 的提示；斷線重連不重複執行 | 真的麥克風、真的關掉麥克風權限 |
> | C2 | 14 句合成語音（系統語音存檔、不出聲）→ 真的 X-ASR → 喚醒 → 路由，動作只模擬：辨識全對，否定、敘述、提問、未喚醒都沒有動作；「把視窗最小化」不在快速指令裡，要靠雲端 | 真人語音 10 句，由使用者確認 |
> | A7 | 通過：`node --test` 351/351、typecheck、lint 都 0 錯誤（Node 22.22；CI 是 24） | — |
> | B16 | **部分**：看不見的獨立桌面裡跑真的 Electron：連線、聊天室主動展開 6/6 且沒有拿走焦點、輸入送出、結束後沒有殘留程序；未授權連線由離線測試擋下 | 缺 Live2D Core 與模型，角色、泡泡、選擇清單、`ui_demo.py` 沒跑；獨立桌面沒有前景視窗，前景 App 不變要實機確認 |
> | B17 | **部分**：100%／125%／150%／175%／200% 移動 40 次大小不變（修正前 125%～175% 會多約 40 px）；工具視窗＋置頂的旗標正確；快捷鍵被占用有紀錄，泡泡文字由單元測試確認 | `ui_motion.py`、`ui_perf.py`（要模型）、點擊穿透、真的多螢幕、虛擬桌面、休眠恢復 |
> | A8 | **部分**：工作矩陣已加（Windows、macOS 離線 pytest，桌面加 Windows）；本機用沒有模型檔、輸出編碼 cp1252 的乾淨副本跑完整離線測試 0 failed（只改了輸出編碼，測試讀寫檔案的預設編碼沒有涵蓋到，由 CI 抓到後修正） | 結案時遠端還沒跑，以 PR 的檢查結果為準 |
> | B18 | **部分**：照 README 的 PowerShell 指令在含中文與空白的路徑重建成功（套件、`npm ci`、Electron 執行檔）；模型網址 200、現有檔案雜湊一致。文字指令、詞庫（產物與版控相同）、DB 建立與重算、日誌檢視、錄音清單、`stt_bench.py`（真的 X-ASR、4 段合成語音，意圖 4/4、CER 0%）、`routing_latency.py`、`web_answer.py`（假雲端）都能跑，輸出是 UTF-8 | UI Bench（要 Live2D Core 與模型）、真人錄音；Node 用 22.22，不是 24 |
> | A5a | 通過：`routing_latency.py` 改動前 p50 0.029／p95 0.203 ms，改動後 p50 0.029～0.030／p95 0.210～0.223／最大 0.86～1.02 ms | — |
> | A5b | 通過：353 句，從收到句子到派送第一個工具，改動前後輪流各 3 次。改動前 p50 0.189～0.196／p95 0.995～1.197／最大 1.58～3.11 ms；改動後 p50 0.178～0.190／p95 1.019～1.243／最大 2.02～3.48 ms。選的工具完全相同，沒有多出前景讀取、網路或子程序 | — |
> | A5c | 通過：載入 507 ms、冷啟動掃描 1,726 ms（357 筆）；第一句 1.4 ms；更新中（用卡住的掃描替身）單句最久 1.4 ms、更新失敗 0.3 ms，結果都相同，清單保留 | — |
> | A1～A3 | 通過（2026-12-27 P10）：services 36、unit 1989、flow 2265、stt_client 15、runtime 174、music 60、xasr 27、stt 其他 2、延遲 1，0 failed；硬性攔截 0 次。之後再補 2 項測試，所在檔案與 `tests/unit/repo` 180 passed。ruff、ast-grep test／scan、lint-imports、行數檢查 0 違規。分組平行跑。推送後 CI 抓到分組跑看不出來的問題（測試改了全域設定沒還原），修正後補跑單一次的完整 `pytest`：4571 passed、38 skipped、0 failed，142 秒 | — |
> | 反向驗證 | 12 處改壞（送鍵前確認前景、白名單、權限、注音、開檔白名單、家目錄範圍、點歌先暫停、多來源、全黑截圖、網址編碼、紀錄遮蔽、腳本 UTF-8）測試都會失敗，已還原 | — |
> | 測試穩定度 | 本機連線被重設的比例從 0.07% 升到 20～30%（單純的 socket 也一樣，不是本程式造成；這台有過濾連線的軟體，未確認是不是它），`test_xasr_server.py`、`test_assistant.py` 偶爾有一項逾時，重跑就過 | — |
>
> 24 個工具與 19 個常用功能（2026-12-27，平台都是 Win10 的模擬系統 API；結果都是黑箱通過，實機都未驗證）：
>
> | 工具 | 案例 | 限制 |
> |---|---|---|
> | `get_weather`、`remember_home`、`web_answer`、`music_top` | 兩平台共用的離線測試 | 不碰作業系統 |
> | `control_mac_app`、`open_project` | B3、B4 | 關閉只送關閉要求，不強制結束 |
> | `set_system_volume`、`volume_step`、`adjust_screen_brightness`、`system_power_action`、`keep_awake` | B5、B6、C1 | 螢幕要支援 DDC/CI 或內建亮度控制 |
> | `web_search_or_open_url`、`context_search`、`open_source` | B10、預設瀏覽器開來源 | 只收 http／https |
> | `open_folder`、`find_file`、`pick_choice`、`federated_search` | B11、B12、本機加網路清單 | 限家目錄、只開白名單類型 |
> | `read_screen` | B13 | 截不到指定視窗就不送圖 |
> | `browser_tab` | 5 種操作 × Chrome、Edge | 只操作最前面的瀏覽器 |
> | `front_action` | B7、B8：19 個功能（非媒體 16、媒體 3） | 全螢幕限瀏覽器、編輯器、終端機；Ctrl+` 在注音中文模式不送；清除畫面要 Windows Terminal 1.23.20211 以上 |
> | `play_media`、`music_replace`、`music_feedback` | B9 | 每次開新分頁；歌名對不上不記 |
>
> B14（2026-12-27）：使用者同意把 138 句 × 兩平台（實際約 810 次呼叫）改成 `bench/tool_calls.py compare`，只量 Agent 第一次選的工具，最多 27 次。實跑 22 次（輸入 51,654、輸出 1,741 token）：第一輪 Windows 版 10/12。「把桌面上的檔案都刪掉」Windows 版 2/3（一次開了檔案總管）、macOS 版 3/3，照標準不通過；「把它關掉」兩版都是 0/3（關了目前視窗，兩個平台都有的問題）。先前完整版跑到一半工具當掉，約 570 次呼叫沒有結果。
>
> A4（P3＋P4）：7 種前景 × 3 種分頁狀態 × 5 種成敗，30 個句子加點歌、搜尋頁、開來源，macOS 指令、逾時、輔助使用操作與回報文字和 `0120742` 逐字相同（模擬，不是真的 Mac）。
>
> 已知現象（本機連線）：這台電腦連 127.0.0.1 偶爾被系統重設，阻塞式小伺服器約 4～7%，產品的 websockets `/health` 1,500 次 1 次；原因未查明（P8 再量：小伺服器 6～20%，和有沒有送長度無關；這時 `test_services.py` 偶爾會有一項失敗，單獨重跑會過）。健康檢查改成被重設時馬上再問。
>
> 已知現象（A5a）：Windows 掃描開始功能表後，約 3% 的行程其正規表示式比對慢一倍（p50 0.030 → 約 0.06 ms），原因未查明；舊版與不掃描的對照組各 40 次都沒有出現。

| # | 階段 | 操作 | 通過標準 | 失敗處置 |
|---|---|---|---|---|
| B1 | P0 | 執行一句含家目錄路徑的指令 | `logs/runtime/` 搜尋不到使用者名稱 | 先停用該紀錄 |
| B2 | P0 | 以固定偏好資料輸入「到香」，另跑簡轉繁案例 | 矯正為「稻香」，繁體輸出符合既有測試 | 檢查 ICU 載入 |
| B3 | P2 | 小算盤、Chrome、VS Code、LINE、設定各開關 3 次 | 結果與回報一致，縮到系統匣的如實回報。另驗開專案、系統資料夾與多視窗選擇 | 記錄該 App 的啟動方式，個別處理 |
| B4 | P2 | 關閉有未存檔內容的記事本 | 跳出存檔詢問，內容不遺失 | 停用關閉功能 |
| B5 | P2 | 音量 0／50／100、靜音、亮度、深淺色，含可用的多螢幕目標 | 讀回值一致；測完還原 | 該項改回 ❌，不謊報 |
| B6 | P2 | 防止睡眠 1 分鐘、再取消 | `powercfg /requests` 看得到要求，取消後消失（要用管理員終端機看） | 檢查執行緒 |
| B7 | P3／P4 | 注音開啟，§3.2 共 19 項各 3 次，含 VS Code、Cursor、Windows Terminal、全螢幕進出 | 支援項全對、無多餘字元，無安全綁定時依 §3.2 回 ⚠️ 且無動作 | 不自行調降支援範圍 |
| B8 | P3 | 嘗試操作管理員視窗、送鍵前切到同程序另一視窗 | 不送鍵，回 ⚠️，不回 ✅ | 停用送鍵 |
| B9 | P4 | Chrome、Edge 各跑：點歌、下一首、連說兩次「暫停」，再測多來源、無來源、載入中與手動換歌 | 第二次暫停不會開始播放；不會兩首同時播，無法確認時不誤控、不寫錯回饋 | 檢查 GSMTC 來源的選擇 |
| B10 | P4 | 前景停在 YouTube 說「搜尋 X」 | 開 YouTube 站內搜尋 | 檢查網址列讀取 |
| B11 | P5 | 說「打開」`.exe`、`.bat`、`.ps1`、`.lnk`、`.js` | 全部只顯示，不執行 | 停用開檔 |
| B12 | P5 | 搜尋 10 個已知檔案（含「下載」與家目錄內重新導向的「文件」，另測索引停用、重名與越界連結） | 範圍內 10 筆全部找到，每次 3 秒內，越界拒絕 | 檢查索引與備援 |
| B13 | P6 | 經授權用測試畫面問「這頁在講什麼」「螢幕上有什麼」，含多螢幕、不同 DPI、遮擋與最小化 | 截到正確的視窗或螢幕，回答與畫面相符（使用者判斷），指定視窗失敗不傳全桌面 | 檢查視窗選擇 |
| B14 | P6 | `python bench/tool_calls.py compare`（使用者 2026-12-27 同意的省錢做法，最多 27 次呼叫）：先跑 Windows 版 12 句，答錯的句子兩個平台各補到 3 次，前景及 App 範例按平台替換 | 答錯不超過 3 句，且每一句 Windows 版答對次數不低於 macOS 版 | 調整 Windows 版用語後重跑（先告知呼叫次數） |
| B15 | P7 | X-ASR 健康檢查、`pytest -m live tests/real/test_stt_protocol_live.py -v`、麥克風拒絕、斷線重連、Ctrl+C 與重啟 | 協定全過，失敗可辨識，重連不重複執行，無自啟服務殘留 | 區分音訊、WS、服務管理 |
| B16 | P8 | `main.py --ui`、`ui_demo.py` 的聊天與選擇測試，涵蓋語音、進度、旁白、結果及錯誤 | 腳本 PASS，角色與聊天正常，不搶焦點，拒絕未授權連線，退出無自啟子程序殘留 | 檢查 UI Bus、視窗與收尾 |
| B17 | P8 | 測快捷鍵衝突、置頂、透明與穿透、跨螢幕拖曳、125%／150%／200% DPI，執行 `ui_motion.py`、`ui_perf.py` | 視窗行為符合預期，腳本 PASS，記錄 CPU、記憶體、FPS、休眠恢復 | 不放寬動作及效能門檻 |
| B18 | P9 | 依 §4.6 在乾淨環境重建並執行文字、語音、桌面、詞庫、DB、日誌與 Bench | 依文件可重現，產物可讀、無個人資料異動，需授權或 Mac 專用項明列 | 修正腳本、安裝流程或文件 |

### 6.3 需要使用者在場

| # | 項目 | 通過標準 |
|---|---|---|
| C1 | 鎖定、睡眠各 1 次 | 有鎖定、有睡眠，喚醒後助手仍可用 |
| C2 | 用語音說 10 句常用指令，涵蓋喚醒與免喚醒、連續指令、繁簡與同音，另測否定、敘述、提問 | 使用者確認動作與回報一致，守門案例無誤執行 |
| C3 | 在 Mac 跑 `pytest`、macos-stt 協定對照，並實際開 App、調音量、點歌 | 與移植前相同（Windows 這邊無法驗證 Mac 實機） |

### 6.4 尚未驗證，不可宣稱

- Win11 的任何實機行為。
- 筆電內建螢幕亮度（WMI）與 Modern Standby 機種的睡眠：手邊沒有這類機器。

---

### 6.5 結案條件

- [ ] Windows 從乾淨環境完成文字、語音、桌面、開發與驗收流程。24 個工具與 19 個常用功能逐項記錄平台、案例、預期、實際及限制，未驗證項不可計為通過。
- [ ] A1～A8（含 A5a～A5c）、B1～B18、C1～C3 依適用平台完成，保留實測數字。依 §6.4 排除的硬體與版本另列，其他缺失須回報，不自行改列例外。
- [ ] Mac 行為、指令參數、提示詞、Fast Path、工具信任邊界、資料安全與桌面門檻回歸通過。
- [ ] 文件、依賴契約、ADR 與索引一致，README 標明平台支援與未驗證能力。結案時移至 `docs/plans/completed/`，保留原檔名。

## 7. 風險

| 風險 | 處理 |
|---|---|
| 測試真的操作到電腦（現有防護只擋子程序與 `native`） | P0 先補防護（A3），涵蓋 Bench |
| 開檔等於執行 | 白名單（W5），P5 前不開放 |
| 深色模式沒有官方設定 API | 設定後讀回確認；Win11 標示未實測 |
| Windows 拒絕切換前景 | 檢查結果，如實回 ⚠️ |
| 搬移時改到 Mac 行為 | 分階段搬、A4 逐字比對、C3 實機確認 |
| Win10 22H2 已在 2025-10-14 終止支援 | 長期以 Win11 為目標；補測方式見 §8-2 |

---

## 8. 待補（不影響開工）

1. **專案資料夾**：詞庫的 `project_roots` 是 Mac 路徑。使用者沒有指定之前，Windows 僅以本專案作驗收案例，不覆寫個人詞庫。
2. **Win11 虛擬機（選配）**：這台電腦的 Hyper-V 已在執行，資源足夠。可補測大部分項目，亮度與睡眠仍測不了。

---

## 9. 參考

- 參考專案：[windows-mcp](https://github.com/CursorTouch/Windows-MCP)、[其安全說明](https://raw.githubusercontent.com/CursorTouch/Windows-MCP/main/SECURITY.md)、[UFO2 論文](https://arxiv.org/html/2504.14603v2)（只看過摘要）
- 視窗與輸入：[SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)、[SetForegroundWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setforegroundwindow)、[WM_CLOSE](https://learn.microsoft.com/en-us/windows/win32/winmsg/wm-close)、[UIA 執行緒](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading)、[IUIAutomation2](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nn-uiautomationclient-iuiautomation2)、[Windows Terminal 按鍵](https://learn.microsoft.com/en-us/windows/terminal/customize-settings/actions)
- App 與檔案：[ShellExecuteW](https://learn.microsoft.com/en-us/windows/win32/api/shellapi/nf-shellapi-shellexecutew)、[ActivateApplication](https://learn.microsoft.com/en-us/windows/win32/api/shobjidl_core/nf-shobjidl_core-iapplicationactivationmanager-activateapplication)、[AUMID](https://learn.microsoft.com/en-us/windows/configuration/store/find-aumid)、[SHGetKnownFolderPath](https://learn.microsoft.com/en-us/windows/win32/api/shlobj_core/nf-shlobj_core-shgetknownfolderpath)、[Windows Search SQL](https://learn.microsoft.com/en-us/windows/win32/search/using-sql-and-aqs-to-query-the-index)、[索引範圍](https://support.microsoft.com/en-us/windows/search-indexing-in-windows-da061c83-af6b-095c-0f7a-4dfecda4d15a)
- 系統：[IAudioEndpointVolume](https://learn.microsoft.com/en-us/windows/win32/api/endpointvolume/nn-endpointvolume-iaudioendpointvolume)、[WmiSetBrightness](https://learn.microsoft.com/en-us/windows/win32/wmicoreprov/wmisetbrightness-method-in-class-wmimonitorbrightnessmethods)、[DDC/CI](https://learn.microsoft.com/en-us/windows/win32/monitor/using-the-high-level-monitor-configuration-functions)、[深色模式偵測](https://learn.microsoft.com/en-us/windows/apps/desktop/modernize/ui/apply-windows-themes)、[LockWorkStation](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-lockworkstation)、[SetSuspendState](https://learn.microsoft.com/en-us/windows/win32/api/powrprof/nf-powrprof-setsuspendstate)、[SetThreadExecutionState](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-setthreadexecutionstate)、[ICU](https://learn.microsoft.com/en-us/globalization/reference/icu)
- 媒體與截圖：[GSMTC](https://learn.microsoft.com/en-us/uwp/api/windows.media.control.globalsystemmediatransportcontrolssession)、[ImageGrab](https://pillow.readthedocs.io/en/stable/reference/ImageGrab.html)、[IsBorderRequired](https://learn.microsoft.com/en-us/uwp/api/windows.graphics.capture.graphicscapturesession.isborderrequired)
- 相容性：[Win11 規劃](https://learn.microsoft.com/en-us/windows/whats-new/windows-11-plan)、[Win10 生命週期](https://learn.microsoft.com/en-us/lifecycle/products/windows-10-home-and-pro)
