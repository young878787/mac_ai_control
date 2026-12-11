# AI VT 直播工具使用架構規格（v0.3）

> 目標：一個會說話的虛擬人，能在直播中一邊聊天、一邊使用工具（開網頁、爬網站、控制電腦、玩遊戲），兩者並行不互卡，表演連貫、活潑。
> 本文件範圍：**工具使用的觸發、快慢雙軌執行、輕量受控 Agent 狀態機（ThinAgentFSM）、狀態進度與旁白閉環，以及零 Token 測試驗證**。「要不要主動開口／插話」另見《AI VT 話輪決策規格（插話與沉默）》。
>
> **v0.3 主要變更（工程減重版）**：
> 1. **壓扁慢軌來回（1–2 次 LLM 呼叫）**：Reasoner 一次直接輸出「帶完整參數的可執行步驟陣列」，後續由純 Python 逐格執行，不重複問模型。
> 2. **提權改為「跑前一次審批（Pre-flight Confirm）」**：在執行第 1 步前由 Python 一次掃描整份計畫，若含高風險工具直接掛起請主播確認一次，**零額外 LLM 呼叫**，避免執行到一半弄亂畫面。
> 3. **移除初期 `load_domain` 負擔（YAGNI）**：路由器直接多選 `domains` 並由編排器預先注入粗粒度工具包（嚴格 ≤ 8 個）；`load_domain` 與 `Skills` 改列為 v0.4+ 選配擴充（工具總數超過 12–20 個或特定網站需要 SOP 時再開啟）。

---

## 0. 核心原則

1. **說話與做事分開**：採 Talker-Reasoner（快模型 + 慢模型）形式，不讓同一個模型在同一回合裡既產生台詞又產生工具參數。
2. **Talker 完全不認識工具**：意圖判斷全部交給語意路由器。新增工具只動路由器與統一工具登記表，Talker 的 prompt 不變。
3. **快慢雙軌、統一註冊**：以 `mac_ai_control` 快慢雙軌為主軸，所有工具共用單一宣告式登記表，依 `lane`（`fast` / `agent`）分流。
4. **把 AI 鎖在軌道內（Guided Agent Loop）**：不採用高自主發散型 Coding Harness，改採自寫薄層狀態機搭配三大硬護欄（一次輸出可執行計畫、分階段工具遮罩、硬預算斷路器）。
5. **Hook 是程式攔截點，不是觸發來源**：由改變狀態的程式觸發，不經 LLM；拆分為「高頻確定性（OBS 面板）」與「低頻語意（旁白導演）」雙通道。
6. **旁白不用罐頭台詞**：一律由旁白導演寫「隱藏導演提示」，觸發 Talker 現場生成。
7. **保證有的事件靠程式，有趣的觀察靠模型**；**模型提議，導播裁決**。

---

## 1. 架構總覽

```mermaid
flowchart TD
    IN[語音 · 聊天室留言] --> R[語意路由器（多選）<br/>chat · fast · agent 可同時成立]
    R -->|chat + situation| T[Talker<br/>注入情境 · 不懂工具]
    R -->|fast| F[Fast 執行器<br/>單一工具 · 2 秒內]
    R -->|agent + domains| O[任務編排器 + ThinAgentFSM<br/>預載工具 ≤8 · 跑前審批 · 三大護欄 · 資源鎖]
    F --> TM[TaskManager.transition]
    O --> TM
    TM --> BUS[EventBus.emit + hooks]
    BUS -->|所有進度 / 高頻| OBS[OBS 任務看板 & Trace]
    BUS -->|顯著事件 / 低頻| N[旁白導演<br/>節流 · 合併 · 寫隱藏導演提示]
    N -->|stage_direction| T
    T --> S[斷句器] --> TTS[TTS（台灣腔）] --> L2D[Live2D / 直播輸出]
```

| 元件 | 是否用 LLM | 職責 |
|---|---|---|
| 語意路由器 | 嵌入向量 + 小模型 | 每輪多選判斷 `chat` / `fast` / `agent`（附帶粗粒度 `domains` 多選標籤），抽參數，判斷任務參照與取消 |
| Talker | 快模型（Haiku / Flash 級） | 只負責說話；讀取 `situation` 與導演提示 |
| Fast 執行器 | 不用 | 直接執行單一低風險工具（複用 `mac_ai_control` 快軌能力） |
| 任務編排器 + ThinAgentFSM | 強模型（Reasoner，1–2 次） | 依 `domains` 預載工具（嚴格 ≤8 個）、管理資源鎖、跑前權限掃描、純 Python 逐格執行與三大護欄 |
| TaskManager / EventBus | 不用 | 唯一狀態入口、事件廣播、Hook 優先序排程與安全否決 |
| 旁白導演 | 不用（只組提示） | 決定講不講、何時講、合併多任務、寫隱藏導演提示 |

---

## 2. 語意路由器與統一工具登記表

### 2.1 路由器輸出格式（每輪一份）

```json
{
  "chat": true,
  "fast":  [{"tool": "weather", "args": {"city": "台北", "day": "明天"}, "conf": 0.93}],
  "agent": {
    "goal": "打開巴哈並整理今日熱門文章",
    "domains": ["browser"],
    "conf": 0.84
  },
  "task_ref": null,
  "cancel": null
}
```

- 三類可同時成立。例：「好冷喔，明天台北天氣怎樣？順便幫我開巴哈看熱門」→ `chat` ✔ `fast` ✔ `agent` ✔。
- `domains`：路由器**不需要**知道具體工具，只需從固定的 3–4 個大領域做單選或多選（如 `browser`、`mac_desktop`、`game`、`info`）。跨領域任務直接多選（例：`["browser", "mac_desktop"]`），由編排器在呼叫 Reasoner 前一次注入對應工具包。
- `task_ref` / `cancel`：路由器輸入需包含**任務看板摘要**，才判斷得出既有任務參照或取消（「那個查好了沒」「算了不用了」）。

### 2.2 兩段式實作與門檻

| 階段 | 方法 | 延遲 | 說明 |
|---|---|---|---|
| 1. 初篩 | 嵌入向量（本機 bge-m3 等）比對每個工具與領域 10–30 句範例 | ~20ms | 無候選 → 只有 `chat` 成立，跳過第 2 段 |
| 2. 判斷 | 小模型（Kev-4B / Qwen 3–4B / Haiku 級）只看 Top 3–5 候選 schema + 領域清單 | ~100–300ms | JSON schema / grammar 限制輸出，做多選 + 參數抽取 |

- **門檻（待調）**：`Fast ≥ 0.85` 直接執行；`Fast 0.6–0.85` 升級成 Agent；`< 0.6` 忽略。
- **與 Talker 協調**：Talker 與路由器同時啟動，**最多等路由器 150ms**。結果轉成 `<situation>` 注入 Talker 隱藏 context，讓第一句自然帶到（不另外呼叫 LLM、不用罐頭）。超時則照常聊天，開場由第一則旁白補上。

### 2.3 統一工具登記表、數量硬上限與粗粒度封裝

所有工具集中在同一份宣告檔，新增工具不需改動狀態機或 Talker prompt：

```yaml
- name: weather
  lane: fast
  domain: info
  readonly: true
  schema: {city: str, day: str}
  resources: []
  timeout_s: 2
  display: "查詢 {city} {day}天氣"
  salience: 0.2
  examples: ["明天台北天氣", "外面會下雨嗎", "要帶傘嗎"]

- name: browser_run_script
  lane: agent
  domain: browser
  readonly: false
  resources: [browser]
  needs_confirm: false
  display: "操作瀏覽器整理頁面"
  salience: 0.3
  examples: ["幫我開巴哈看熱門", "去看看這個網站在寫什麼"]

- name: mac_execute_macro
  lane: agent
  domain: mac_desktop
  readonly: false
  resources: [screen]
  needs_confirm: true
  display: "執行電腦畫面操作"
  salience: 0.2
```

#### 工具數量硬上限
- **Fast 軌（15–40 個）**：前端有兩段式路由器篩選，小模型實際只看 3–5 個候選，可切得細而準（查天氣、調音量、切場景、開指定 App、截圖）。
- **Agent 軌（單次 Reasoner 上下文內：嚴格壓在 5–8 個以內）**：
  - 程式層在組裝 Prompt 時強制檢查 `len(active_tools) <= 8`。
  - 每個領域控制在 **3–4 個粗粒度工具**，即使跨兩個領域同時載入，總數依然穩穩壓在 8 個以內，**0 次額外工具搜尋往返**。

#### 粗粒度封裝三大手法（把 30 個原子動作壓成 5–8 個工具）
1. **腳本／巨集封裝（Script / Macro）**：不暴露 `move_mouse`、`click`、`type_text`、`scroll` 等原子操作給 Reasoner，改封裝成 `browser_run_script`（一次跑整段 Playwright）或 `mac_execute_macro`（一次跑整串操作序列），砍掉 60%–70% 的往返回合與 Token。
2. **同類動作合併（Action-Union）**：把相關視窗或系統控制合併為單一工具，透過 `action` 列舉區分（例：`window_control(action="list|focus|open_app", target=...)`），每個工具參數不超過 4–5 個以防幻覺。
3. **高頻複合技能固化**：直播中常重複的多步流程，直接封裝成單一高階工具；跑久且流程完全固定後，直接**降級固化進 Fast 軌**，連 Reasoner 都不用叫。

---

## 3. 快慢雙軌執行與資源鎖

| 維度 | Fast 執行器 | 任務編排器（Agent / ThinAgentFSM） |
|---|---|---|
| 適合 | 單次呼叫、唯讀或低風險：天氣、時間、搜尋、截圖、音量 | 多步驟、操作畫面：開網頁→爬→摘要、控制電腦、玩遊戲 |
| LLM | 不用，路由器抽好參數直接跑 | Reasoner **1–2 次呼叫**（一次吐出可執行步驟，失敗或動態依賴才第 2 次） |
| 狀態 | `created → succeeded / failed` | 完整生命週期（含 `step` / `slow` / `need_confirm`） |
| 並行 | semaphore 限 4 | 同時 1–2 個 + **資源鎖** |
| 逾時 | 2 秒 → 升級 Agent 或回報失敗 | 單步逾時 + `slow` 偵測 + 硬預算斷路器 |

### 3.1 資源鎖
螢幕/滑鼠、瀏覽器分頁、遊戲輸入為單一實體資源。工具在登記表聲明 `resources`，編排器執行前取得鎖；拿不到就排隊，排隊也發事件供 OBS 與旁白使用。

```python
locks = {"screen": asyncio.Lock(), "browser": asyncio.Lock(), "game_input": asyncio.Lock()}
```

### 3.2 Worker 回傳格式
```json
{
  "ok": true,
  "facts": {"...": "給 Reasoner 判斷下一步（若有動態依賴）"},
  "spoken_hint": "明天台北 14–18 度，七成會下雨",
  "state_hash": "a1b2c3d4",
  "blocker": null,
  "artifacts": {"url": "...", "screenshot": "..."}
}
```
- Talker **永遠看不到**原始 HTML / JSON，只拿 `spoken_hint` 與 `fact`。
- `state_hash` 供斷路器偵測畫面/DOM 是否停滯。

---

## 4. Agent 執行層：輕量薄層狀態機（ThinAgentFSM）與三大護欄

不引入肥大外部 Agent 框架，自寫約 150–250 行純 Python 強型別狀態機（借鑑 PocketFlow 的 `prep → exec → post` 潔癖，但保留完整非同步中斷與強型別控制）。

### 4.1 三大核心護欄（不變量）

1. **Plan-then-Execute（一次輸出可執行步驟，純 Python 逐格跑）**
   - Reasoner 透過 Structured Output 一次吐出**帶完整參數的步驟陣列**（上限 4–6 步，每步含 `tool`、`args`、`expect`），天然得出總步數 `n` 餵給 `step=(i, n)` 進度條。
   - 後續由 Python 迴圈逐格派發，**不再呼叫 LLM**；只有單步失敗才允許有限次數 `replan`（預設 1 次）。
2. **Phase-Gated Tool Masking（依狀態遮罩工具 + 8 工具硬上限）**
   - 由純函式 `visible_tools(registry, ctx)` 過濾可用工具，強制檢查 `≤ 8`：
     - `PLANNING / REPLANNING`：開放路由器預載領域的工具 schema。
     - `EXECUTING`：只放行「已取得對應資源鎖」且屬於當前步驟的工具。
     - `WAITING_CONFIRM / 終態`：回傳空清單 `[]`，從介面層杜絕越權呼叫。
3. **硬預算與斷路器（Circuit Breaker）**
   - 程式層寫死 `max_steps`（預設 6）、`max_replans`（預設 1）、`max_tokens`（預設 8000）、單步逾時。
   - **重複呼叫偵測**：相同 `(tool, args)` 雜湊連續超過 2 次立即熔斷。
   - **停滯偵測**：工具回傳的 `state_hash` 連續 2 步無變化，判定卡死並提前跳 `failed` 交由旁白圓場。

### 4.2 跑前一次審批（Pre-flight Confirm）與單步推進（`tick()`）

內部執行階段 `Phase`：`PLANNING` → `PREFLIGHT`（權限掃描）→ `WAITING_CONFIRM`（若需確認）→ `EXECUTING` ↔ `REPLANNING` → `SUCCEEDED | FAILED | CANCELLED`。

```python
class ThinAgentFSM:
    async def tick(self, ctx: AgentContext, cancel_event: asyncio.Event) -> Phase:
        """每次只推進一格，讓取消、跑前審批、測試斷言都能精準切入。"""
        if cancel_event.is_set():
            ctx.phase = Phase.CANCELLED
            await self.tm.transition(ctx, "cancelled", fact="使用者取消")
            return ctx.phase

        match ctx.phase:
            case Phase.PLANNING:
                schemas = visible_tools(self.registry, ctx)  # 嚴格 <= 8 個
                plan, usage = await self.llm.plan(ctx.goal, schemas, max_steps=ctx.breaker.max_steps)
                ctx.breaker.tokens_used += usage
                ctx.plan = plan[: ctx.breaker.max_steps]
                ctx.phase = Phase.PREFLIGHT
                await self.tm.transition(ctx, "running", step=(0, len(ctx.plan)),
                                         fact=f"已規劃 {len(ctx.plan)} 個步驟", salience=0.2)

            case Phase.PREFLIGHT:
                # 跑前一次掃描整份計畫：完全不經過 LLM
                risky = [s for s in ctx.plan if self.registry.needs_confirm(s.tool)]
                if risky and not ctx.approved:
                    ctx.phase = Phase.WAITING_CONFIRM
                    summary = "、".join(self.registry.display(s) for s in risky)
                    await self.tm.transition(ctx, "need_confirm", fact=f"即將執行：{summary}", salience=0.9)
                    return ctx.phase  # 掛起等主播按確認；按完後 ctx.approved=True 直接進 EXECUTING
                ctx.phase = Phase.EXECUTING

            case Phase.EXECUTING:
                if ctx.cursor >= len(ctx.plan):
                    ctx.phase = Phase.SUCCEEDED
                    await self.tm.transition(ctx, "succeeded", spoken_hint=ctx.observations[-1])
                    return ctx.phase

                step = ctx.plan[ctx.cursor]
                if reason := ctx.breaker.check_step(step):
                    return await self._fail(ctx, reason)

                await self.tm.transition(ctx, "running", tool=step.tool,
                                         step=(ctx.cursor + 1, len(ctx.plan)),
                                         fact=self.registry.display(step), salience=0.2)

                res = await self.tools.execute(step.tool, step.args)
                ctx.breaker.steps_used += 1
                ctx.observations.append(res.spoken_hint or res.summary)

                if res.blocker:
                    await self.tm.transition(ctx, "running", tool=step.tool,
                                             step=(ctx.cursor + 1, len(ctx.plan)),
                                             fact=res.blocker, salience=0.8)

                if reason := ctx.breaker.check_progress(res.state_hash):
                    return await self._fail(ctx, reason)

                if res.ok:
                    ctx.cursor += 1
                else:
                    ctx.phase = Phase.REPLANNING if ctx.breaker.replans_used < ctx.breaker.max_replans else Phase.FAILED
                    if ctx.phase == Phase.FAILED:
                        return await self._fail(ctx, res.error)

            case Phase.REPLANNING:
                ctx.breaker.replans_used += 1
                schemas = visible_tools(self.registry, ctx)
                new_plan, usage = await self.llm.replan(ctx.goal, ctx.observations, schemas)
                ctx.breaker.tokens_used += usage
                ctx.plan, ctx.cursor, ctx.approved = new_plan, 0, False
                ctx.phase = Phase.PREFLIGHT  # 重規劃後同樣走跑前審批

        return ctx.phase
```

- **架構邊界**：`fsm.py` 只依賴 `Protocol`（`LLMClient`、`ToolExecutor`、`TaskManager`），嚴禁 import 具體的 Playwright、OBS 或 macOS API。行為差異靠注入 `DomainPolicy`。

---

## 5. 任務生命週期、EventBus 與雙通道 Hook

### 5.1 TaskEvent
```python
@dataclass
class TaskEvent:
    task_id: str
    intent: str                          # "查明天台北天氣"
    lane: Literal["fast", "agent"]
    state: Literal["created","running","slow","need_confirm",
                   "succeeded","failed","cancelled"]
    tool: str | None = None
    step: tuple[int, int] | None = None  # (2, 3)
    fact: str | None = None              # 只放真正發生的事（由工具 display 模板或 blocker 產生）
    salience: float = 0.0                # 0~1，區分 OBS 與旁白通道
    spoken_hint: str | None = None       # ≤40 字
```

### 5.2 Hook 登記表與雙通道分流
`TaskManager.transition()` 是唯一狀態入口，一改狀態就 `bus.emit()`：

| Hook | 事件 | 優先 | 通道 | 職責 |
|---|---|---|---|---|
| `safety` | `task.before_run` | 0 | 守門 | 最後一道白名單防線（與 `PREFLIGHT` 互補） |
| `board` | `task.*` | 10 | **高頻確定性** | 吃所有事件，即時更新 OBS 進度條、任務看板與 JSONL Trace（不花 Token） |
| `promises` | `task.*` | 20 | 狀態追蹤 | `created` 記帳；終態結清；逾時觸發 `slow` 圓場 |
| `narrate` | `task.*` | 90 | **低頻語意** | 只收 `salience ≥ 0.5`、`slow`、`need_confirm`、結果與失敗，避免主播變成日誌播報員 |

---

## 6. 執行狀態可見性與旁白導演

### 6.1 同一份任務看板，三種讀者

| 讀者 | 形式 | 範例 |
|---|---|---|
| Talker | 每次呼叫時在 prompt 前插一行狀態 | `[#3 查天氣｜執行中 2/3｜中央氣象署｜4.2s]` |
| 觀眾 | OBS 瀏覽器來源小面板：任務名、進度條、目前步驟 | — |
| 開發者 | 每個 `TaskEvent` 寫入 trace（JSONL / Langfuse），可重播 | — |

### 6.2 旁白導演規則
- **節流**：同任務旁白間隔 ≥ 5–8 秒，期間多步合併。
- **全域合併窗口**：1.5 秒內多任務事件合成一則。
- **TTL**：進度事件在麥克風忙超過 3 秒後丟棄；結果、失敗不過期。
- **顯著度門檻**：`salience ≥ 0.5` 才講進度。
- **給觀察，不給指令**：交 `fact` + 角色設定，嚴禁捏造。
- **讓位**：Talker 正在回留言時，進度旁白排隊；結果與失敗搶下一個空檔。

### 6.3 隱藏導演提示模板

**進度**
```
<stage_direction hidden="true">
類型：進度｜任務：開巴哈整理熱門(#5)｜已經過：6.5s
事實：cookie 同意視窗擋住整個畫面，正在關閉
目的：用 1–2 句自然反應這件事，可以吐槽；不要宣布結果
禁止：「任務」「工具」「執行」「API」這類詞，也不要念網址
避免重複：上一則旁白是「這網站載入好慢喔」
長度：25 字以內｜情緒：{kev4b_mood}
</stage_direction>
```

**結果（合併多任務）**
```
<stage_direction hidden="true">
類型：結果｜兌現承諾 #3
事實：明天台北 14–18 度，降雨機率 70%
另外：#5 還在進行，第 2/3 步
目的：先講天氣重點並給一句貼心提醒，最後順口提巴哈快好了
長度：40 字以內
</stage_direction>
```

---

## 7. Talker 輸出控制、斷句與打斷

- **max_tokens 分工**：Talker `100–200`（1–3 句，長內容改用**接續發話**）；Reasoner `4k–16k+`；摘要器 `~500`。
- **中文串流斷句**：主要切點 `。！？…～`、換行；第一段 ≥ 6–8 字遇逗號即送（壓低開口延遲），之後 ≥ 18–25 字才在逗號切；硬上限 ~40 字；不切數字、英文單字、網址、標籤中間；表情/動作標籤先抽出送 Live2D。
- **打斷（barge-in）**：停 TTS、清空音訊緩衝；歷史中的 assistant 訊息依 TTS 時間戳截成實際播出部分；高風險工具依登記表設定是否可被打斷。

---

## 8. 工具穩定性與安全

- **去重**：以「意圖 key + 時間窗」合併聊天室重複洗版請求。
- **狀態用文字描述**：瀏覽器優先給萃取後的 DOM / 無障礙樹，截圖留給純視覺場景。
- **推測式預取（選配）**：路由器判斷高機率要查時，僅對唯讀工具先跑。
- **安全隔離**：聊天室留言只能當 Talker 話題，不可直接進 Worker 指令（防 Prompt Injection）；瀏覽器用獨立 profile + 網域白名單；檔案、帳號、付款類一律 `needs_confirm: true`。

---

## 9. 四層零 Token 測試與驗證金字塔

直播系統 90% 的 Bug 來自控制流與併發（資源鎖、冷卻、TTL、打斷、審批續跑），不應靠狂打真實 LLM 除錯。

| 層級 | Token 成本 | 驗證目標 | 實作手法 |
|---|---|---|---|
| **L1 核心單元測試** | **0** | `CircuitBreaker`、`visible_tools` 遮罩、`PREFLIGHT` 掃描、資源鎖、旁白節流/TTL、中文斷句 | 純 `pytest` + 假時鐘（推進 1.5s 合併窗、4s `slow`、8s 冷卻） |
| **L2 劇本式乾跑整合** | **0** | 完整跑通 `路由 → ThinAgentFSM → Hooks → OBS → 旁白 → Talker` | `ScriptedLLM` + `FakeTools` + 全域鎖 `ALLOW_REAL_LLM=False`，驗證 `tick()` 暫停與續跑 |
| **L3 錄放回測（VCR）** | **首錄 1 次，後續 0** | 真實模型 JSON 格式、改 Prompt 防迴歸 | 基於 JSONL Trace 在 LLM Client 層做請求雜湊快取，輸入沒變直接重播 |
| **L4 黃金語料評測** | **極低（本機優先）** | 路由器多選準確率、信心門檻（0.6 / 0.85）調校 | 30–50 條真實直播測資，路由器先用本機小模型批次跑，大改 Prompt 才跑一次雲端 Reasoner |

- **Dry-Run Simulator（無金鑰乾跑模式）**：用假模型與假工具（可刻意延遲 5 秒模擬卡頓）接上真實 OBS 面板與終端輸出，零成本調校直播體感與旁白節奏。

---

## 10. 精簡版（FAST-only MVP）與實作順序

1. `TaskEvent` + `EventBus` + `TaskManager`（含 `board` 與 `narrate` Hook）
2. 旁白導演 + 導演提示模板 + L1/L2 零 Token 測試骨架
3. 語意路由器（Fast 軌）+ 統一工具登記表（跑通 FAST-only MVP）
4. `ThinAgentFSM` + 三大護欄 + `PREFLIGHT` 跑前審批與續跑
5. 資源鎖 + 承諾帳本 + 整合 `mac_ai_control` 執行端
6. 推測式預取與遊戲軌擴充

---

## 11. 未來選配擴充（v0.4+，初期不實作）

- **動態工具搜尋（`load_domain` / `search_tools`）**：當系統工具總數超過 12–20 個、路由器無法單靠 `domains` 覆蓋時再開啟，讓 Reasoner 於規劃期動態掛載領域包。
- **Skills（漸進式 SOP 載入）**：針對特定網站（如巴哈防置頂、特定論壇規則）或特定遊戲操作眉角，以「一行目錄 + 觸發展開完整 SOP」方式掛在對應領域底下，減少模型試錯；高頻 Skill 穩定後直接固化成 Fast 軌工具。

---

## 12. 參考文獻與借鑑專案

- **架構論文**：Talker-Reasoner (DeepMind, 2024)、DuplexOmni (2026)、STITCH (ICLR 2026)、AsyncLM、AsyncVoice Agent、Dispider、MMDuet2
- **Agent Harness 與測試借鑑**：PocketFlow（`prep/exec/post` 節點紀律）、PydanticAI（`agent.iter()`、`UsageLimits`、`ALLOW_MODEL_REQUESTS=False`）、Pi Coding Agent（極簡分層 Harness）、OpenAI Agents SDK（`RunHooks` 切點）、LangGraph（Checkpoint/Interrupt 斷點思路）、Claude Code Hooks、Anthropic Tool Search
- **VTuber / 電腦控制專案**：`mac_ai_control`（快慢雙軌骨幹）、Project AIRI、Open-LLM-VTuber、Neuro Game SDK、Lumine 2