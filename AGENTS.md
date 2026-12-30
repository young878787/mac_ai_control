# AGENTS.md

給在這個 repo 工作的 AI 程式助手：改程式前必讀的指示牌。人類使用者文件在 README.md。

## 專案與北極星

Apple Silicon Mac 與 Windows 10 上的語音助手：麥克風 → macos-stt（Windows 改用備用引擎 X-ASR）→ 路由 → 執行 macOS 動作。Fast Path 在本機，沒命中的句子交給雲端（前景 Chat 回話＋背景 Agent 動手），沒有本機 LLM（0042）；雲端是選用的，`.env` 沒有金鑰時只剩 Fast Path，其他句子回固定句，不送任何網路請求。
**兩個目標：快、準。** 任何改動都要先問：會不會讓常見指令變慢？會不會讓誤觸發變多？衝突時準確優先（誤開、誤關、誤執行的成本遠高於多等 1 秒），但不能讓 Fast Path 退化成要等雲端。

## 文件地圖

| 要找 | 看 |
|---|---|
| 模組職責、桌面分層、延遲目標 | `ARCHITECTURE.md` |
| 輸入→路由→執行的完整流程、Slow Path 與 `validate_calls` 順序；圖的寫法 | `docs/flows/main-flow.md`、`docs/flows/slow-path.md`；規範 `docs/flows/README.md`（0027） |
| 為什麼這樣做（實測依據、使用者決定）；ADR 只記理由 | 先看索引 `docs/decisions/README.md`（狀態、被誰修改、強制方式），再開 `docs/decisions/NNNN-*.md`（0031） |
| 「快」「準」守則全文（**現行規則以此為準**）、常見修改怎麼做、不要碰的東西 | `docs/guides/coding-style.md` |
| 測試指令、基線、分層與 fixture、L3 實測程序 | `docs/guides/testing.md` |
| 真實環境測試的黑箱隔離：守則、選哪種隔離、哪些入口不可代跑、回報寫法 | `docs/guides/blackbox-testing.md` |
| 寫提示詞：人性化（Chat 角色、旁白）；非人性化（工具調用、指令語法） | `docs/guides/chat-prompt.md`、`docs/guides/prompt-spec.md` |
| 設計角色動作：需求寫法、硬檢查與門檻、怎麼修（已定案、未實作） | `docs/guides/character-motion.md`（0051） |
| Lint 設定與 ESLint 自訂規則、CI | `ruff.toml`、`desktop/eslint.config.js`、`desktop/eslint-rules/`（測試 `desktop/test/lint/eslint-rules.test.js`）、`.github/workflows/lint.yml`；分工見 ADR 0025 |
| Python 專案規則（紅線的語法檢查） | `sgconfig.yml`、`rules/`（測試 `rule-tests/`） |
| Python 模組依賴（分層、例外、結構債） | `.importlinter`、`docs/flows/module-deps.md`（0026） |
| 計畫：進行中 `docs/plans/active/`，結案 `docs/plans/completed/`（不刪） | 新計畫用 `YYYY-MM-DD-slug.md`；結構規則見 ADR 0016 |

現行規則以 coding-style、testing.md 與 lint 為準；ADR 只記理由，要知道為什麼或要推翻時才讀。修改或推翻決定時先問使用者，再新增一份 ADR、在舊 ADR 的狀態行補註「被 NNNN 修改／取代」，同一個 commit 更新索引與 coding-style（0031）。

## 常用指令

```bash
source .venv/bin/activate         # Python 3.12
pytest <相關測試檔>                # L0：改什麼跑什麼，對照表見 testing.md「分層節奏」
pytest -m "unit or flow"          # L1：約 3 秒，一個功能改完跑
pytest                            # L2：離線全部約 15 秒，commit 前跑，必須 0 failed
cd desktop && node --test && npm run typecheck
uvx ruff@0.17.6 check . && (cd desktop && npm run lint)   # lint，CI（.github/workflows/lint.yml）也跑
uvx --from ast-grep-cli@0.51.2 ast-grep test && uvx --from ast-grep-cli@0.51.2 ast-grep scan   # 專案規則，在 repo 根目錄跑
uvx --from import-linter==2.16 --with grimp==3.19 lint-imports   # 依賴契約，在 repo 根目錄跑
python3 scripts/check_file_lines.py   # 程式檔行數上限 800、單一資料夾程式檔上限 9，在 repo 根目錄跑
python main.py --text 打開小算盤   # 不起服務直接跑一句（沒命中 Fast Path 會打真的雲端）
```

live／cloud／app 實測與驗收腳本只在對照表寫到時才跑，見 `docs/guides/testing.md`；跑之前先看紅線 20。視覺驗收以腳本的 PASS／FAIL 為準，人眼最準但不是通過條件（0018）。

## 紅線（細節見 coding-style.md，理由見 ADR；〔擋：…〕是違反時會擋下的檢查）

1. 常見指令先加 Fast Path 規則（`fast_path.py` 的 `_r_*`），不加 LLM 工具。Fast Path、`match()`、`classify_query`、`completeness` 不碰網路、LLM、子程序，也不讀前景。（0001、0003）〔擋：`rule:hot-path-no-io`、`contract:C4`〕
2. `CHAT_SYSTEM_PROMPT`、`AGENT_SYSTEM_PROMPT` 與 `TOOLS_SCHEMA` 逐字穩定、不增大；每個平台一份（Windows 版在 `llm/windows_prompts.py`，只差 prompt-spec §1.1 的平台用語，兩份一起改）；動態資訊只放 user 訊息；模型呼叫只走 `cloud_client.chat`。（0002、0042、0047）〔擋：`rule:prompt-prefix-immutable`、`rule:urlopen-only-in-clients`、`test:tests/unit/llm/test_tools.py`、`test:tests/unit/llm/test_windows_prompts.py`〕
3. 改 Fast Path 規則會連動端點偵測：要跑 `test_completeness.py`、`test_endpoint.py`。（0003）
4. 否定、敘述、提問不走 Fast Path：由規則看範圍判斷（`negation_blocked`：假觸發詞、「了＋請求詞」結束範圍），不交給模型；放寬守門前先列誤觸發案例。守門只限制 Fast Path：沒命中的句子有雲端時由前景 Chat 回話（不帶工具，`claims_done` 擋完成宣稱），要不要動手由背景 Agent 判斷（提示詞規則 8）；沒有雲端時不執行，回固定句。（0007、0038、0042；天氣、會變的事實、查／找＋問句只豁免提問這一關，見 0021、0023；「可以／能不能／可不可以／能＋幫我／把…＋嗎」去掉頭尾後整句命中其他規則才算，見 0036）〔擋：`test:tests/flow/fast/test_route_guard.py`、`test:tests/flow/fast/test_route_fast_coverage.py`、`test:tests/flow/fast/test_route_negation.py`〕
5. `validate_tool_call` 是唯一的信任邊界；LLM 編出來的名稱不能直接 `open -a`。本機工具對 LLM 保持看不到（雲端只有 `front_action`、`site_search` 兩個例外，有 `BRAVE_API_KEY` 時多 `web_answer`）。（0011、0022）〔擋：`test:tests/unit/llm/test_tools.py`〕
6. 找檔案預設只在 Finder／檔案總管顯示，危險檔一律只顯示（Windows 只開詞庫 `file_kinds` 的類型），範圍限家目錄。（0005、0046）〔擋：`test:tests/unit/exec/test_find.py`、`test:tests/unit/windows/test_windows_find.py`〕
7. 對象順序固定：明說 → 同句剛開 → 前景 → 預設；讀不到就退回預設，不猜。（0006）〔擋：`test:tests/flow/front/test_route_context.py`〕
8. 常用功能走 `front_action`→`osapi.uia`（macOS 是 `native.py`）；送按鍵 macOS 只允許 ⌘ 組合鍵與翻頁鍵，Windows 只允許 `windows/uia.py` 的白名單，送之前確認前景視窗、權限與輸入法；媒體鍵只允許 play／next／previous；不任意打字、不放結束程式或刪除類。（0008、0019、0044）〔擋：`test:tests/unit/exec/test_native.py`、`test:tests/unit/exec/test_context.py`、`test:tests/unit/windows/test_windows_uia.py`〕
9. 雲端只用在 Slow Path：Fast Path 沒命中的句子有雲端時，前景 Chat 不帶工具回話一次，再把原句與回話交給背景 Agent（只有 Fast Path 與 Agent 能動工具）；同一句 Fast Path 用過的工具 Agent 不能再用；沒有雲端時有 Fast 候選才執行，其餘回錯誤；不能繞過任何守門，不能謊稱已執行（完成與否只由 Hook 依工具結果決定）。（0009、0022、0039、0042）〔擋：`test:tests/flow/slow/test_route_cloud.py`、`test:tests/flow/slow/test_route_slow.py`〕
10. 金鑰只在 `cloud_client`（`AI_API_KEY`）、`search_client`（`BRAVE_API_KEY`）、`get_weather`（`CWA_API_KEY`）讀，不進 `os.environ`、log 或錯誤訊息；搜尋摘錄與結果的標題、網址不寫 log、資料庫與對話記憶。（0010、0021、0022）〔擋：`rule:secret-read-scope`、`rule:no-environ-write`〕
11. 結果字串前綴 ✅／❌／⚠️／⏭️ 決定 status，不要把失敗寫成 ✅。送 LLM 的永遠是原句。
12. 外部指令一律設逾時；`command_worker` 是單執行緒，不加長時間阻塞；背景任務在 `task_runner` 的 `agent-N` 執行緒，資源鎖只在任務之間互斥，前景句子優先（`foreground()` 讓位）。（0039）效能主張要附實測數字。〔擋：`rule:subprocess-needs-timeout`、`rule:no-sleep-in-router`〕
13. 桌面：依賴只能往下（`layers.test.js`）；匯流排只綁 127.0.0.1＋token＋不收 Origin；聊天室主動展開只用 `showInactive()`。ESLint 自訂規則擋 `.show()`、非 127.0.0.1 網址、`webPreferences` 缺安全設定、非常值的 IPC 頻道。（0012、0014）〔擋：`test:desktop/test/lint/layers.test.js`、`eslint:no-window-show`、`eslint:bus-loopback-only`、`eslint:secure-web-preferences`、`eslint:ipc-channel-literal`〕
14. 擬人化的指標門檻在 `desktop/dev/motion-metrics.js`，不得為了過關放寬。（0015）〔擋：`test:desktop/test/motion/motion-metrics.test.js`〕
15. 辨識引擎的切換點是 WS 協定：`xasr_server` 與 macos-stt 行為要一致，`SttClient`、端點偵測、`EP_*` 不為單一引擎改；CPU 門檻用整機百分比；Windows 只用假麥克風與合成語音跑過，不可說成真人語音驗證。（0020）〔擋：`test:tests/runtime/stt/test_xasr_server.py`〕
16. 後端依賴只能往下：`.importlinter` 的 C1～C5（分層、router 套件分層與 `local_tools`／`exec` 內部順序、熱路徑不碰 IO 與平台層、網路 client 不碰資料庫、平台層與子程序，函式內 import 也算）。作業系統操作的入口是 `router/osapi/`，實作放 `macos/`、`windows/`，兩者互不依賴。新模組先決定放哪個子套件（層），router 新的根目錄模組或子套件加進 C2；新增 `ignore_imports` 或放寬契約先問使用者，依賴消失就刪例外並同步 `module-deps.md`。（0026、0043）〔擋：`contract:C1`～`contract:C5`（C3 分成 C3a、C3b）〕
17. 程式檔（含測試）不超過 800 行（`scripts/check_file_lines.py`）。超過時依職責拆到既有模組；需要新模組先向使用者提計畫，確認後再拆；不得調高上限或加排除。（0028）〔擋：`script:scripts/check_file_lines.py`〕
18. 桌面角色的前端（`renderer/`、`domain/`、`dev/`）不寫死模型：模型裡的名稱只從解析後的 rig 拿，模型差異寫在 `desktop/rig/`（契約或 profile），不出現特定模型的名字。（0033、0034）〔擋：`eslint:model-agnostic`、`test:desktop/test/lint/model-agnostic.test.js`〕
19. 單一資料夾直接底下的程式檔（含測試）不超過 9 個（`scripts/check_file_lines.py`；子資料夾、`__init__.py`、`conftest.py`、`mac_ai/db/migrations/versions/` 不算）。超過時依用途分到子資料夾；新增 `mac_ai/` 子套件先向使用者提計畫（屬於哪一層、名稱、`.importlinter` 位置），確認後再拆；不得調高上限或加排除。（0041）〔擋：`script:scripts/check_file_lines.py`、`test:tests/unit/repo/test_check_file_lines.py`〕
20. 真實環境測試一律在黑箱隔離環境跑：不在使用者的電腦上真的開關 App、送鍵、改設定、播放音樂、開麥克風或開視窗，不寫正式 `data/`；另開的子程序要自己裝防護。`main.py` 與 `pytest -m app` 沒有隔離，不可代跑；黑箱測不到的列為「尚未驗證」，不可說成實機通過。守則與入口對照表見 `docs/guides/blackbox-testing.md`。〔擋：`test:tests/unit/exec/test_dry_run.py`、`test:tests/runtime/test_cloud_guard.py`（只擋離線測試、雲端實測與 dry-run，入口能不能跑靠文字）〕

## 不要碰

- `archive/`：唯讀參考，不改、不 import。`macos-stt/`：獨立 repo，不在本 repo 提交範圍。
- 不入版控：`AI_models/`、`Rushia_hd/`、`Hiyori/`、`desktop/vendor/`、`desktop/node_modules/`、`logs/`、`data/`、`bench/synth/`、`*.wav`、`.env*`。
- 不修改 `.env`、production 設定或外部服務。`vocab/lexicon.json` 的 `project_roots`、`projects.path` 是個人設定。
- `mac_ai/router/__init__.py` 不在頂層 import 子模組（熱路徑會跟著載入整個執行器）；新的對外名稱加進 `_EXPORTS`。（0029）

## 工作流程

- 繁體中文（臺灣用語），先給結論。簡單任務直接做；多檔案、架構、資料流、行為變更、效能、安全性的任務先提計畫，等確認再做。不主動新增 .md 文件（報告、筆記、計畫書），使用者要求才建。
- 只改需求必要的部分，不順手重構，不新增 dependency；產品行為與驗收標準由使用者決定，偏離時立即停下提出。
- 新增行為要新增測試；修 bug 先寫能重現的測試；已知問題用 `xfail(strict=True)` 並寫日期。
- commit 前 `ruff check`、`ast-grep scan`、`lint-imports`、`check_file_lines.py`、`npm run lint` 必須 0 違規。不得為了過關放寬 `ruff.toml`／`eslint.config.js`／`rules/`／`.importlinter`（含新增 `ignore_imports`）或自訂規則；確定是誤報或確有必要的例外才加 `noqa`／`eslint-disable`／`ast-grep-ignore`，並寫原因（ast-grep 的壓制要在上一行，原因寫在相鄰的註解）。CI 跑 lint、typecheck、`node --test` 與 Windows、macOS 的離線 pytest（沒有模型檔，不含 live／cloud／app），綠燈不代表實機可用。（0049）
- 不 commit、push、開 PR，除非使用者要求；commit 用 `feat:`／`fix:`／`docs:` 一行摘要，不加任何 AI 署名。
- 回報分開寫「已實際執行確認」與「尚未驗證」。STT 語音實機沒有自動測試，不要聲稱已驗證。
- 改到流程（函式、順序、退回鏈、守門）的 commit 要同時更新 `docs/flows/`，照 `docs/flows/README.md` 的規範；`tests/unit/repo/test_docs_flows.py` 檢查圖的寫法、文件裡的 `模組.名稱`、例外表與 `.importlinter` 一致。（0027）
- 計畫結案時移到 `docs/plans/completed/`，把其中仍然有效的決策寫成 ADR，並同步 `ARCHITECTURE.md` 與 flows。
