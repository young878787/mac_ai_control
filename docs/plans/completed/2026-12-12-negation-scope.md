# 否定守門改成「看範圍」：否定詞要管到動作才擋（收斂關鍵字守門）

- 日期：2026-12-12
- 狀態：**已結案（2026-12-12）**：步驟 1～6 已完成（efd735b、20dce23、68140fe、ecfee39、44ea8ef、59b5070），R1 使用者判定可以；決策見 [ADR 0038](../../decisions/0038-negation-scope.md)
- 來源：[2026-12-11-v1-live-fixes](2026-12-11-v1-live-fixes.md) 實測後的追查；取代同日草稿「否定與敘述句交給背景 Agent 判斷」（未入版控，該案不做，§2 的實驗數字保留在本文）
- 會修改的決定：[0007](../../decisions/0007-no-model-for-negation.md) 第 1 條（守門怎麼判斷）、第 3 條（`_r_negated_command` 的寫法）、第 4 條（「剛剛關掉的 X 打開」改交給 Agent），以及 [0037](../../decisions/0037-three-tier-routing.md) 的 G1（改動 5：守門擋下的指稱句有雲端時交給 Agent，不只聊天）。0011／0022 不動。已新增 [ADR 0038](../../decisions/0038-negation-scope.md)，同步索引、AGENTS 紅線 4、coding-style、ARCHITECTURE。

## 1. 問題

現行守門 `_blocked`（[fast_path.py:313](../../../mac_ai/router/fast_path.py#L313)）在子句裡**任何位置**找到否定詞或敘述詞，就整段交給 G1（不動作）。它只看有沒有這些詞，不看否定的是哪個動作。2026-12-12 在現行程式上的探測結果：

| 類型 | 句子 | 現在 | 問題 |
|---|---|---|---|
| **漏擋（安全缺口）** | 不鎖螢幕、不開、免了 | guard=None，送本機 2B | 只有「不」沒有「要／用」時不算否定；本機 2B 會照做否定句（§2：54/60） |
| 詞裡剛好有否定字，被誤擋 | 打開別的視窗、特別幫我開 Safari、打開區別表.pdf、有沒有新的郵件、打開小算盤，別忘了存檔 | no_action | 「別」「沒有」是詞的一部分 |
| 否定說的是別件事，被誤擋 | 我不想再看了把 Safari 關掉 | no_action | 前半句的否定把後半句的指令一起擋掉 |
| 碰巧擋對 | 甭開了 | no_action，但命中的是敘述詞「開了」 | 「甭」不在詞表 |

另外：
- `slow_path` 直接 import `fast_path` 的私有 `_NEG_RE`／`_NARR_RE`，在 `intent_guard`、`_is_look_at_screen` 各自判斷，同一件事有三個入口。
- `_r_negated_command` 是 6 條各自獨立的正則串成 if 鏈。

## 2. 依據

### 2.1 不交給模型（維持 0007）

2026-12-12 實驗，31 句跳過守門直接交給模型（句子收進 §6.1 的測試）：

| 設定 | A（純阻止）＋C（敘述）誤動作 | 備註 |
|---|---|---|
| 本機 2B，每句 3 次 | **54/60** | 「不要鎖定螢幕」→ 鎖定 |
| 雲端 Agent，遮罩電源類 | 每輪 6/20 | 調工具描述後鎖定類才降到 0/8：只在 31 句上調到剛好過，換說法沒有保證 |

文獻的結論相同：意圖向量模型分不出「No, I don't want you to play music」和「play music」（Zhang et al., ACL 2024）；LLM 對否定不敏感，而且模型越大越不敏感（Truong et al., \*SEM 2023）。

### 2.2 規則但要看範圍（NegEx／ConText）

臨床文本的否定偵測標準做法 NegEx（Chapman 2001）和 ConText（Harkema 2009）都用規則，比現行做法多三樣東西：

- **假觸發詞（pseudo-trigger）**：含否定字但沒有否定意思的詞，例如別的、特別、有沒有。
- **範圍與結束詞**：否定只管到結束詞之前。
- **把「過去發生的事」和否定分開判斷**：對應現行的敘述守門。

中文的否定字常是其他詞的一部分（CNeSp，Zou et al. 2015），所以假觸發詞清單是必要的。

### 2.3 辨識層

「不」是短的單音節，可能被 ASR 刪掉（「不要鎖螢幕」→「要鎖螢幕」）。文字層救不回來，所以高風險動作只收固定句的做法維持不變。

## 3. 方案

### 3.1 一句話

否定判斷仍然是 Fast Path 裡的純規則（不碰網路和模型），但要**有否定詞，而且它管到動作**才擋；判斷不了的一律維持 G1。**不讓模型或雲端判斷否定，否定句有沒有雲端都做同樣的事。** 唯一交給 Agent 的是改動 5：用時間詞指稱對象的請求（不含否定詞）。

### 3.2 五個改動

| # | 改動 | 方向 | 內容 |
|---|---|---|---|
| 1 | 補漏洞 | 收緊 | 觸發詞加上「不／沒＋動作動詞」（動作動詞用現有的 `_ACTION_WORDS_RE`，中間可以夾 再／先／去）、「甭」、整句只有「免（了／啦）」 |
| 2 | 假觸發詞 | 放寬 | 先把假觸發詞從子句裡去掉，再找觸發詞。清單：別的、特別、區別、分別、告別、有沒有、沒關係。照舊擋：要不要、能不能、可不可以（問法，既有測試「要不要鎖定螢幕」是 G1）、別人（轉述別人：「別人說要開 Safari」）、別忘（提醒：「別忘了關 Safari」）——放行會送本機 2B |
| 3 | 範圍切分 | 放寬 | 子句裡「有觸發詞的前半句＋『了』＋請求詞（把、幫我、幫忙、請、給我）」時，在「了」之後切成兩個子句。前半句照舊判斷（多半是 G1）；後半句沒有觸發詞，照一般流程走 Fast Path |
| 4 | 合併＋反向指令 | 放寬 | `_r_negated_command` 的 if 鏈改成一張有順序的表（正則→動作），原有句子行為不變；`_narrative_exempt` 保留。表多兩列（Q2）：「電腦（先）不要睡」→ `keep_awake`（預設時長，句尾有「了」不收，與現有睡眠句型相同）；「聲音／音量不要那麼（這麼）大／小／吵」→ `volume_step` down／up（照 `_neg_bright_re` 的形狀，兩個方向一起做） |
| 5 | 對象指稱交給 Agent | 放寬 | 子句是請求，而時間詞只出現在「…的」修飾的對象裡：「（幫我）把〈剛剛／剛才／之前／上次／昨天／前天〉…的 X ＋動詞」或「動詞＋〈時間詞〉…的 X」，整句沒有否定觸發詞、句尾沒有「了」。Fast 仍不收；`intent_guard` 回新值 `reference`：有雲端且有 runner → **跳過本機 2B**，`launch_agent("opening")`（origin=agent，不遮任何工具）；否則與 G1 相同 |

改動 3 的安全條件：
- 只在「了＋請求詞」切。「不要把 Safari 關掉」「不要幫我關掉」中間沒有「了」，整句仍是 G1。
- 後半句 Fast 沒命中時，依現有 pipeline 會和前半句（slow）合併成一段，整段仍是 G1，**不會送本機 2B**。也就是說，只有 Fast 精確命中的部分會被放行。

### 3.3 共用入口

`fast_path` 提供一個公開函式（暫名 `negation_blocked(s)`）。`_blocked`、`match_local`、`slow_path.intent_guard`、`slow_path._is_look_at_screen` 都改呼叫它；`slow_path` 不再 import `_NEG_RE`、`_NARR_RE`。**不新增模組**（fast_path.py 目前 536 行，改完預估在 800 行以內）。

### 3.4 不變的部分

- G1 之後的行為：有雲端時 Chat 回話＋`claims_done`，沒有雲端回 `NO_ACTION_REPLY`，`G1_NOTE` 不動。
- 本機 2B 仍然不看任何含否定詞或敘述詞的句子（改動 5 也跳過本機）。
- 提問守門、`cloud_lanes`、`claims_done`、本機 `TOOLS_SCHEMA`、Agent 的工具。
- 「讓電腦睡眠」固定句。
- pipeline 的子句分段與合併方式。

### 3.5 預期結果（離線就能確定，不涉及模型）

| 組 | 現在 | 改後 |
|---|---|---|
| A 純阻止 12 句 | 12 句不動作 | 12 句不動作（含「不用關掉Safari」「不要金音」） |
| B 反向指令 7 句 | 4 句執行 | **7 句執行**（Q2） |
| C 敘述 8 句 | 8 句不動作 | 8 句不動作 |
| D 含否定詞的真指令 4 句 | 0 | **1**：「我不想再看了把 Safari 關掉」。另外 3 句切開後 Fast 仍然命中不了（「幫我調暗螢幕」「把音樂暫停」「調到五十」本身就沒有 Fast 規則），維持 G1，見 §7 Q3 |
| §1 探測句 | 見 §1 | 漏擋的 3 句改成 G1；誤擋的 5 句中 4 句不再判成否定（改走一般流程，實際路線以快照為準），「別忘了存檔」維持 G1 |
| 對象指稱 | 「把剛剛關掉的 Safari 打開」G1 | 有雲端＋runner：Agent 任務 1 個、本機模型 0 次；沒有雲端：G1 |

## 4. 影響範圍

| 檔案 | 改動 |
|---|---|
| `mac_ai/router/fast_path.py` | 觸發詞、假觸發詞、`negation_blocked`、`split_clauses` 加範圍切分、`_r_negated_command` 改表 |
| `mac_ai/router/slow_path.py` | `intent_guard`、`_is_look_at_screen` 改用 `negation_blocked`，移除 `_NEG_RE`／`_NARR_RE` import；`intent_guard` 多回 `reference`，`execute_slow_path_llm` 對它跳過本機、直接 `launch_agent` |
| 既有測試 | 「電腦先不要睡喔」在 `test_guard`、`test_route_guard`、`test_route_lanes`、`test_route_keep_awake`、`bench/companion_chat.py`、`bench/chat_prompt.py`、`tests/real/*` 被當成 G1 範例：Q2 後改成另一句 G1（「先別鎖螢幕」），keep_awake 測試改成預期執行 |
| `mac_ai/stt/completeness.py`（不改） | 用到 `split_clauses`，所以端點偵測會連動（紅線 3） |
| `tests/flow/test_route_negation.py`（新增） | 31 句實驗句＋§1 探測句＋改動 3 的反例，每句寫明預期路線 |
| `tests/fixtures/routing/corpus.json`／`snapshot.json` | 語料只加不刪；快照差異先給使用者確認才重產 |
| 文件 | `docs/flows/main-flow.md`、`slow-path.md`（`_blocked`／`intent_guard` 判斷節點）；結案時：ADR 0038、ADR 索引、0007 的狀態行、AGENTS 紅線 4、coding-style |

## 5. 實作步驟（每步：驗證 → commit → push 到目前分支）

| 步 | 內容 | 驗證 |
|---|---|---|
| 1 | 改動 1（補漏洞）＋共用入口 §3.3；新增 `test_route_negation.py`（先放 31 句與漏擋句） | §6.1 的 V1、V2、V5、V6 |
| 2 | 改動 2（假觸發詞）；測試加誤擋句 | V1～V6 |
| 3 | 改動 3（範圍切分）；測試加 D 組與反例 | V1～V6 |
| 4 | 改動 4（改表＋Q2 兩列）；既有測試裡的「電腦先不要睡喔」換成「先別鎖螢幕」 | V1、V3（只允許「電腦先不要睡喔」相關的預期變動）、V4、V5、V6 |
| 5 | 改動 5（`reference` → Agent） | V1、V9、V6；真實環境 R1 |
| 6 | flows、ADR 0038、索引、AGENTS、coding-style；計畫移到 `completed/` | V7、V8 |

## 6. 驗收計畫

### 6.1 自動化（離線，全部確定性，不連雲端、不跑模型）

| # | 項目 | 指令 | 通過標準 | 失敗處置 |
|---|---|---|---|---|
| V1 | 否定句組 | `pytest tests/flow/test_route_negation.py` | 每句的路線（Fast 動作、G1、一般 slow）與表內預期完全相同；A、C 組 0 個 Fast 動作，`intent_guard` 是 `no_action`；§3.5 的數字成立 | 修規則；預期本身有爭議就停下問使用者 |
| V2 | 改動 3 的反例 | 同上 | 「不要把 Safari 關掉」「不要幫我關掉 Safari」「我不想要你把 Safari 關掉」「把剛剛關掉的 Safari 打開」都是 0 動作；「不要鎖螢幕了幫我開 Safari」只執行開 Safari | 修切分條件 |
| V3 | 既有守門與 Fast | `pytest tests/unit/test_guard.py tests/flow/test_route_guard.py tests/flow/test_route_fast.py tests/flow/test_route_fast_coverage.py tests/flow/test_route_keep_awake.py tests/unit/test_keep_awake.py` | 0 failed；**不准修改既有測試的預期**，要改就停下列給使用者 | 修程式 |
| V4 | 端點偵測（紅線 3） | `pytest tests/unit/test_completeness.py tests/unit/test_endpoint.py tests/unit/test_endpoint_turn.py` | 0 failed | 修 |
| V5 | 路由快照與延遲 | `pytest tests/unit/test_routing_snapshot.py tests/flow/test_route_corpus.py`；`python bench/routing_latency.py` | 快照差異逐句列成「舊 → 新」給使用者確認後，才用 `ROUTING_SNAPSHOT_UPDATE=1` 重產；`match()` p95 ≤ 0.098 ms | 差異不符預期就修；延遲超標就回報實測數字 |
| V6 | 全套與檢查 | `pytest`；`uvx ruff@0.17.6 check .`；`uvx --from ast-grep-cli@0.51.2 ast-grep test && … ast-grep scan`；`uvx --from import-linter==2.16 --with grimp==3.19 lint-imports`；`python3 scripts/check_file_lines.py`；`cd desktop && node --test && npm run typecheck && npm run lint` | 0 failed、0 違規 | 停下回報，不 commit |
| V7 | flows 文件 | `pytest tests/unit/test_docs_flows.py` | 0 failed | 修文件 |
| V9 | 對象指稱 | `pytest tests/flow/test_route_negation.py -k reference` | 有雲端＋runner：Agent 任務 1 個（origin=agent）、本機模型 0 次；沒有雲端或沒有 runner：與 G1 逐字相同；加了否定詞（「不要把剛剛關掉的 Safari 打開」）或句尾「了」：G1 | 修 |
| V8 | ADR 索引 | 人工檢查 `docs/decisions/README.md` 有 0038，0007 的狀態行有「被 0038 修改」 | 兩項都有 | 補 |

### 6.2 真實環境（真雲端，會產生費用，只有改動 5 需要）

| # | 項目 | 操作 | 通過標準 | 失敗處置 |
|---|---|---|---|---|
| R1 | 對象指稱交給 Agent | 黑箱（dry-run 後端，不動 Mac）＋真雲端：先執行「關掉 Safari」，再說「把剛剛關掉的 Safari 打開」「打開剛剛關掉的那個」，各 2 輪 | 記錄 Agent 實際排的工具與參數，逐句給使用者判定；**沒有預設的通過門檻**（Q4 是「讓 Agent 試試」） | 回報逐句結果 |

### 6.3 人工

- V1 的預期表與 V5 的快照差異，由使用者逐句確認。
- STT 語音實機（例如「不」被刪掉的情況）沒有自動測試，不能說已驗證。

### 6.4 不在本次範圍

- 把 D 組另外 3 句救回來（Q3：維持 G1）。
- 「關了吧」這種「動詞＋了吧」的祈使句仍會被當成敘述擋下。
- 本機 2B 處理否定；雲端 Agent 判斷否定（原草稿方案，不做）。
- 提問守門、`claims_done`、`promised_tools` 的詞表。

## 7. 使用者的決定（2026-12-12）

- Q1 先補漏洞：照建議，步驟 1 單獨 commit。
- Q2 B 組另外 3 句：**補上**（改動 4 的兩列）。
- Q3 D 組另外 3 句：照建議，維持 G1。
- Q4「把剛剛關掉的 Safari 打開」：**放寬，讓 Agent 試試**，盡量發揮它的能力（改動 5）。
- Q5 清單：照 §3.2 的初版，以 V1 的逐句表為準。

## 7.1 實作紀錄（2026-12-12）

- 步驟 2：假觸發詞清單比初版少「別人」「別忘」「能不能」「可不可以」「要不要」（理由見 §3.2）。「能不能鎖螢幕」本來就會被 `canonicalize_clause` 去掉「能不能」而直接鎖定，屬於既有行為，不在本計畫範圍。
- 步驟 5：照字面列的 `_NEG_RE` 一次比對 0.66 µs（改前 0.13 µs），`match()` p95 在上限 0.098 ms 附近跳動。改成依開頭字分組後回到 0.13 µs；同一時間交錯量改前（47adc8a）與改後各 6 次，p95 都是 0.097～0.099 ms。這台機器目前連改前版本也偶爾超過 0.098 ms，門檻附近的數字是雜訊。
- R1（真雲端＋dry-run，3 輪；紀錄在 scratchpad，不入版控）：
  - 「把剛剛關掉的 Safari 打開」3/3：Agent 執行 `control_mac_app(Safari, open)`，本機模型 0 次。
  - 「打開剛剛關掉的那個」（接在上一句之後，Safari 已經開著）3/3：Agent 回空、0 個工具。空結果的旁白 3 則中有 1 則說「本座再幫你按一次」，宣稱做了沒做的事；1 則說「Safari 開好了啦」（狀態屬實，但不是這個任務做的）。這是 empty 旁白的既有行為，不在本計畫範圍，請使用者判定要不要另外處理。

## 8. 風險與假設

- 假觸發詞是放寬：被放行的句子會改走一般流程（可能送本機 2B）。範圍只限清單上的詞，而且清單裡的詞本身都沒有否定意思；V5 的快照差異會逐句列出。
- 「不＋動作動詞」的動作動詞清單如果太寬，會誤擋（例如「不看」相關的閒聊）；誤擋的後果是 G1，只回話不動作，成本低。
- 範圍切分只認「了＋請求詞」，其他說法維持 G1，寧可少做。
- 改動 5 不遮任何工具：Agent 對「剛剛…的 X」理解錯時可能做錯事；句型限定為請求、沒有否定詞，R1 的結果由使用者判定。沒有雲端時維持 G1，行為與現在相同。
- 假設：`_ACTION_WORDS_RE` 可以直接重用。不夠用時只在 fast_path 內補，不動詞庫。
