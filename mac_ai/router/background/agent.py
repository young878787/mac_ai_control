"""背景 Agent（計畫 docs/plans/active/v1_0_chat_agent.md §3）：工具登記表、依階段遮罩工具、斷路器、ThinAgentFSM。
FSM 只依賴注入的 plan（呼叫雲端）、preflight（validate_calls＋提問守門＋查與開）、execute（run_tool，回傳成敗與結果）與 TaskManager；
狀態一律經 tm.transition 改，執行前問 bus.before_run（safety 否決）。不 import 編排層（C3），也不碰執行緒：tick() 由 AgentPool 呼叫。"""
import contextlib
import json
from dataclasses import dataclass, field
from typing import Callable, ContextManager, Dict, FrozenSet, List, Optional, Tuple

from mac_ai import config
from mac_ai.router.llm import cloud_client
from mac_ai.router.macos import context
from mac_ai.router.background.tasks import Task, TaskManager

Call = Tuple[str, dict]


@dataclass(frozen=True)
class ToolSpec:
    readonly: bool
    resources: FrozenSet[str]
    display_ok: Callable[[dict], str]    # 成功的事實句（不放網址、路徑、原始結果）
    display_fail: Callable[[dict], str]  # 失敗的事實句（不帶原因：讓 Chat 自然地說不行）
    salience: float = 0.2
    yield_to_replan: bool = False        # 結果本身就是回覆；計畫停在這一步時，帶著結果重新規劃一次（資訊採集斷點）


def _app(a):
    return a.get("app_name") or "那個 App"


def _volume(a, ok):
    if a.get("mute") is True:
        return "把聲音關掉了" if ok else "沒能把聲音關掉"
    if a.get("mute") is False and a.get("level") is None:
        return "把靜音解除了" if ok else "沒能解除靜音"
    return f"把音量調到 {a.get('level')}" if ok else "沒能調整音量"


_POWER = {"lock_screen": ("鎖定了螢幕", "沒能鎖定螢幕"), "sleep": ("讓電腦睡著了", "沒能讓電腦睡眠")}
_DARK = {"dark_mode_on": ("切成深色模式了", "沒能切成深色模式"), "dark_mode_off": ("切回淺色模式了", "沒能切回淺色模式"),
         "toggle_dark_mode": ("切換了深淺色模式", "沒能切換深淺色模式")}


def _front_label(a):
    return context.SHORTCUTS.get(a.get("id"), {}).get("label") or "那個操作"


_SYSTEM = frozenset({"system"})
AGENT_TOOL_SPECS: Dict[str, ToolSpec] = {
    "control_mac_app": ToolSpec(False, frozenset({"apps"}),
                                lambda a: f"{'關掉' if a.get('action') == 'quit' else '打開'}了 {_app(a)}",
                                lambda a: f"沒能{'關掉' if a.get('action') == 'quit' else '打開'} {_app(a)}"),
    "set_system_volume": ToolSpec(False, _SYSTEM, lambda a: _volume(a, True), lambda a: _volume(a, False)),
    "adjust_screen_brightness": ToolSpec(False, _SYSTEM,
                                         lambda a: f"把螢幕調{'亮' if a.get('direction') == 'up' else '暗'}了",
                                         lambda a: f"沒能把螢幕調{'亮' if a.get('direction') == 'up' else '暗'}"),
    "system_power_action": ToolSpec(False, _SYSTEM, lambda a: _POWER.get(a.get("action"), ("動了電源", ""))[0],
                                    lambda a: _POWER.get(a.get("action"), ("", "沒能動電源"))[1]),
    "dark_mode": ToolSpec(False, _SYSTEM, lambda a: _DARK.get(a.get("action"), ("切換了外觀", ""))[0],
                          lambda a: _DARK.get(a.get("action"), ("", "沒能切換外觀"))[1]),
    "web_search_or_open_url": ToolSpec(False, frozenset({"browser"}), lambda a: "打開了網頁搜尋", lambda a: "沒能打開網頁"),
    "site_search": ToolSpec(False, frozenset({"browser"}), lambda a: "打開了網頁搜尋", lambda a: "沒能打開網頁"),
    "front_action": ToolSpec(False, frozenset({"screen"}), lambda a: f"對目前的視窗做了「{_front_label(a)}」",
                             lambda a: f"沒能對目前的視窗做「{_front_label(a)}」"),
    "open_project": ToolSpec(False, frozenset({"apps"}), lambda a: f"打開了專案 {a.get('project_name') or ''}".rstrip(),
                             lambda a: f"沒能打開專案 {a.get('project_name') or ''}".rstrip()),
    "read_screen": ToolSpec(True, frozenset({"screen"}), lambda a: "看過畫面了", lambda a: "沒能看清楚畫面", yield_to_replan=True),
    "web_answer": ToolSpec(True, frozenset(), lambda a: "查到資料了", lambda a: "沒能查到資料", yield_to_replan=True),
}


def describe(name: str, args: dict, ok: bool) -> str:
    """一步的事實句（§3.1 的模板）"""
    spec = AGENT_TOOL_SPECS.get(name)
    if spec is None:
        return f"{'做了' if ok else '沒能做'}一件事"
    return (spec.display_ok if ok else spec.display_fail)(args)


_PLAN_WORDS = {"read_screen": "看畫面", "web_answer": "查資料"}


def plan_fact(calls: List[Call]) -> str:
    """還沒執行的計畫給人看的寫法（提議等點頭時的看板與 UI，例：「打開 Notes、看畫面」）"""
    return "、".join(_PLAN_WORDS.get(n) or describe(n, a, True).replace("了", "", 1).strip() for n, a in calls)


def _same_key(name: str, args: dict) -> tuple:
    """同一個動作的比對鍵：深色模式不論是 Agent 的 dark_mode 還是前景的 system_power_action 都算同一個；App 名稱不分大小寫"""
    if name in ("dark_mode", "system_power_action") and str((args or {}).get("action", "")).startswith("dark_mode"):
        name = "dark_mode"
    return (name, tuple(sorted((k, str(v).casefold()) for k, v in (args or {}).items())))


def _polarity(name: str, args: dict) -> Optional[Tuple[tuple, bool]]:
    """有相反動作的工具：(對象, 方向)。開／關 App、深／淺色、靜音／解除、亮度上／下（計畫 2026-12-15-chat-agent-handoff §3.5 X-1）"""
    a = args or {}
    if name == "control_mac_app" and a.get("action") in ("open", "quit"):
        return ("app", str(a.get("app_name", "")).casefold()), a["action"] == "open"
    if name in ("dark_mode", "system_power_action") and a.get("action") in ("dark_mode_on", "dark_mode_off"):
        return ("dark",), a["action"] == "dark_mode_on"
    if name == "set_system_volume" and isinstance(a.get("mute"), bool):
        return ("mute",), a["mute"]
    if name == "adjust_screen_brightness" and a.get("direction") in ("up", "down"):
        return ("brightness",), a["direction"] == "up"
    return None


def same_action(a: Call, b: Call) -> bool:
    return _same_key(*a) == _same_key(*b)


def opposite_action(a: Call, b: Call) -> bool:
    pa, pb = _polarity(*a), _polarity(*b)
    return pa is not None and pb is not None and pa[0] == pb[0] and pa[1] != pb[1]


def done_fact(name: str, args: dict) -> str:
    """前景或別的任務剛做過同一個動作（W-2）：這一步不重做"""
    return f"{describe(name, args, True)}（剛剛已經做過，沒有重做）"


def changed_fact(name: str, args: dict) -> str:
    """後下的指令做了相反動作（X-1）：這一步不做，以後下的為準"""
    return f"沒有{plan_fact([(name, args)])}（使用者後來改了主意）"


def visible_tools(phase: str, origin: str = "agent", step_tool: Optional[str] = None, web: bool = True) -> FrozenSet[str]:
    """依階段遮罩工具（護欄 2）：規劃時＝登記表（origin=chat 不含電源工具；沒有搜尋金鑰不含 web_answer）；
    執行時＝只有目前這一步的工具；終態＝空"""
    planning = frozenset(t["function"]["name"] for t in cloud_client.agent_tools(web, origin))
    if phase == "planning":
        return planning
    if phase == "executing" and step_tool in planning:
        return frozenset({step_tool})
    return frozenset()


@dataclass
class Plan:
    """plan() 的結果：tool_calls 的順序就是步驟；content 丟棄"""
    calls: List[Call]
    finish_reason: Optional[str] = None
    completion_tokens: int = 0


@dataclass
class Replan:
    """重新規劃的輸入：原計畫（含被封鎖略過的步驟）與每一步一則觀察（事實句、被拒原因、沒有執行，或 yield 工具的結果）"""
    calls: List[Call]
    observations: List[str]


@dataclass
class Preflight:
    """preflight() 的結果：calls＝改寫後、略過被封鎖的步驟後要執行的；rejected＝{原計畫的索引: 原因}，有任何一筆整份不執行"""
    calls: List[Call]
    rejected: Dict[int, str] = field(default_factory=dict)


def _key(name: str, args) -> str:
    return json.dumps([name, args], ensure_ascii=False, sort_keys=True)


class Breaker:
    """斷路器（護欄 3）：length → 這份計畫不執行；completion_tokens 合計超過預算 → 不再重新規劃；同一組 (tool, args) 連續第 N 次 → 執行前熔斷"""

    def __init__(self, budget: int = config.AGENT_TOKEN_BUDGET, repeat_limit: int = config.AGENT_REPEAT_LIMIT):
        self.budget, self.repeat_limit = budget, repeat_limit
        self.tokens = 0
        self._last: Optional[str] = None
        self._streak = 0

    def spend(self, plan: Plan) -> None:
        self.tokens += plan.completion_tokens or 0

    @property
    def over_budget(self) -> bool:
        return self.tokens > self.budget

    def allow(self, name: str, args: dict) -> bool:
        """要執行這一步前呼叫：允許就記下（連續相同的次數＋1）"""
        key = _key(name, args)
        streak = self._streak + 1 if key == self._last else 1
        if streak >= self.repeat_limit:
            return False
        self._last, self._streak = key, streak
        return True


def safety_veto(task: Task, tool: str, args: dict) -> Optional[str]:
    """safety Hook 的 Agent 部分（優先序 0）：工具必須是目前這一步、在這個階段看得到、不在啟動那一句用過的工具裡。
    前景視窗漂移的檢查由 task_runner 另外登記"""
    fsm = task.extra.get("fsm")
    current = fsm.current if fsm is not None else None
    if current is None or current[0] != tool:
        return f"{tool} 不是目前這一步"
    if tool not in visible_tools("executing", task.origin, current[0], web=fsm.web):
        return f"這個任務不能用 {tool}"
    blocked = task.extra.get("blocked") or frozenset()
    if tool in blocked or cloud_client.CLOUD_TOOL_TARGETS.get(tool) in blocked:
        return f"{tool} 這一句已經用過"
    return None


PlanFn = Callable[[Task, Optional[Replan]], Plan]
PreflightFn = Callable[[Task, List[Call]], Preflight]
ExecuteFn = Callable[[Task, str, dict], Tuple[bool, str]]
FallbackFn = Callable[[Task], List[Call]]


def _no_lock(resources: FrozenSet[str]) -> ContextManager:
    return contextlib.nullcontext()


class ThinAgentFSM:
    """PLANNING → PREFLIGHT → EXECUTING ⇄ REPLANNING → 終態（SUCCEEDED／FAILED／CANCELLED／EMPTY）。
    tick() 每次推進一個單位：規劃（含 preflight）、執行一步、或重新規劃；終態後 tick() 不做事。
    fallback：第一份計畫是空的時候補的步驟（U12 補 web_answer、要看畫面補 read_screen；由上層依原句判斷），沒有就 EMPTY。
    提議（計畫 2026-12-15-chat-agent-handoff §3.3、§3.4）：origin=chat 的第一關沒排出步驟、Chat 的台詞有提議（tm.close_line 取到）→ 同一個任務改跑第二關
    （task.extra["proposal"]＝台詞）；task.extra 一開始就有 proposal 的任務直接跑第二關。第二關通過 PREFLIGHT 後停在 AWAITING（不執行），
    approve() 之後照這份計畫執行；第二關沒排出步驟、被拒、規劃失敗都安靜結束成 EMPTY（還沒做任何事，不講失敗）。
    skip：每一步通過否決後、執行前問一次（task_runner 的動作帳，W-2、X-1）；回傳事實句＝這一步不執行、不算失敗、不進 calls，接著做下一步。
    task.extra：fail_reason（length／budget／repeat／plan_error／rejected／step）、truncated、collapsed（連續重複丟掉的步數）、reply（yield 工具的結果）、
    plan（第一份排出的計畫，重啟時給 Agent 看）；judge（重啟判斷：同提議，只到 AWAITING 或 EMPTY）"""

    def __init__(self, task: Task, tm: TaskManager, plan: PlanFn, preflight: PreflightFn, execute: ExecuteFn,
                 fallback: Optional[FallbackFn] = None, locks: Callable[[FrozenSet[str]], ContextManager] = _no_lock,
                 skip: Optional[Callable[[Task, str, dict], Optional[str]]] = None, web: bool = True, max_steps: int = config.AGENT_MAX_STEPS, max_replans: int = config.AGENT_MAX_REPLANS):
        self.task, self.tm = task, tm
        self._plan, self._preflight, self._execute = plan, preflight, execute
        self._fallback, self._locks, self._skip = fallback, locks, skip
        self.web, self.max_steps, self.max_replans = web, max_steps, max_replans
        self.breaker = Breaker()
        self.phase = "planning"
        self.replans = 0
        self.plans = 0
        self._original: List[Call] = []  # 這份計畫（給重新規劃看）
        self._queue: List[Call] = []     # 這份計畫裡還沒執行的
        self._observations: List[str] = []
        self._facts: List[str] = []      # 每一步的事實句（終態的 fact）
        self._executed = 0               # 處理過的步驟數（含失敗、被否決）
        self._ok = 0                     # 成功的步驟數
        self._failed: Optional[str] = None  # 最近一次沒補救回來的失敗原因
        self._failed_detail = ""
        self._replan_input: Optional[Replan] = None
        # 第二關（提議）與 G1／提問句的重啟判斷（judge，§3.6）：通過 PREFLIGHT 後等使用者點頭
        self.proposal = bool(task.extra.get("proposal") or task.extra.get("judge"))
        self.approved = False
        task.extra["fsm"] = self

    @property
    def current(self) -> Optional[Call]:
        return self._queue[0] if self.phase == "executing" and self._queue else None

    @property
    def done(self) -> bool:
        return self.phase == "done"

    def tick(self) -> None:
        if self.done or self.phase == "awaiting" or self._preempted():
            return
        if self.task.cancel_requested:
            return self._finish("cancelled", "cancelled", self._fact())
        if self.phase in ("planning", "replanning"):
            return self._plan_tick()
        if self.phase == "executing":
            return self._step_tick()

    # ---- 規劃 ----
    def _plan_tick(self) -> None:
        first = self.phase == "planning"
        try:
            plan = self._plan(self.task, self._replan_input)
        except Exception as e:
            if self._preempted():
                return
            return self._give_up("plan_error", f"規劃失敗（{type(e).__name__}）")
        if self._preempted():  # 規劃期間期限到了：任務已經被判 FAILED，這份計畫不用了
            return
        self.plans += 1
        self.breaker.spend(plan)
        if plan.finish_reason == "length":
            return self._give_up("length")
        calls = list(plan.calls)
        if not calls and first and not self.proposal and self._fallback is not None:
            calls = list(self._fallback(self.task))
        if not calls and first and not self.proposal and self.task.origin == "chat":
            line = self.tm.close_line(self.task)
            if line:  # 第一關沒排出步驟、Chat 的台詞有提議：下一次 tick 跑第二關
                self.task.extra["proposal"], self.proposal = line, True
                return
        if not calls:
            return self._conclude()
        calls = self._collapse(calls)
        if len(calls) > self.max_steps:
            self.task.extra["truncated"] = self.task.extra.get("truncated", 0) + len(calls) - self.max_steps
            calls = calls[:self.max_steps]
        self._original = calls
        self.task.extra.setdefault("plan", list(calls))  # 原本的計畫（重啟時的 last_plan）
        if self.proposal and not self.approved:
            return self._propose(calls)
        self.tm.transition(self.task, "running", "planned", step=(self._executed, self._executed + len(calls)))
        check = self._preflight(self.task, calls)
        if check.rejected:
            obs = [f"被拒絕：{check.rejected[i]}" if i in check.rejected else "沒有執行" for i in range(len(calls))]
            reasons = "；".join(check.rejected[i] for i in sorted(check.rejected))
            self.tm.transition(self.task, "running", "preflight_rejected", fact=None)
            return self._replan_or_fail("rejected", reasons, obs)
        if not check.calls:  # 全部被封鎖略過：這一句已經做過
            return self._conclude()
        self._queue, self._observations = list(check.calls), []
        self.phase = "executing"

    def _propose(self, calls: List[Call]) -> None:
        """第二關：PREFLIGHT 通過 → AWAITING（不執行、不轉 planned）；被拒或全部被封鎖 → 安靜結束（EMPTY）"""
        check = self._preflight(self.task, calls)
        if check.rejected or not check.calls:
            if check.rejected:
                self.task.extra["fail_reason"] = "rejected"
            return self._finish("succeeded", "empty", None)
        self._queue, self._observations = list(check.calls), []
        self.phase = "awaiting"
        self.task.extra["plan_fact"] = plan_fact(self._queue)
        self.tm.transition(self.task, "awaiting", "awaiting", step=(0, len(self._queue)), fact=self.task.extra["plan_fact"])

    def approve(self, queued: bool = False) -> bool:
        """使用者點頭：照已經驗過的計畫執行（不重新規劃）；queued＝AgentPool 滿了、先排隊。不在 AWAITING 回 False"""
        if self.phase != "awaiting" or self.task.done:
            return False
        self.approved, self.phase = True, "executing"
        self.tm.transition(self.task, "queued" if queued else "running", "approved", step=(0, len(self._queue)))
        return True

    def decline(self) -> bool:
        """提議作廢（下一句不是肯定、逾時、新提議取代、關閉）：CANCELLED（kind=declined），一步都沒做。不在 AWAITING 回 False"""
        if self.phase != "awaiting" or self.task.done:
            return False
        self._finish("cancelled", "declined", None)
        return True

    def _collapse(self, calls: List[Call]) -> List[Call]:
        """同一份計畫裡連續相同的 (tool, args) 最多留 repeat_limit－1 個，多的丟掉（記在 extra["collapsed"]）：
        模型用重複呼叫加量（「調亮 3 格」排三次）不是迴圈，不該讓斷路器把整個任務判失敗；寧可少做。跨計畫的重複照舊由斷路器熔斷"""
        keep = max(1, self.breaker.repeat_limit - 1)
        out: List[Call] = []
        run = 0
        for call in calls:
            run = run + 1 if out and _key(*out[-1]) == _key(*call) else 1
            if run <= keep:
                out.append(call)
        if len(out) < len(calls):
            self.task.extra["collapsed"] = self.task.extra.get("collapsed", 0) + len(calls) - len(out)
        return out

    # ---- 執行一步 ----
    def _step_tick(self) -> None:
        name, args = self._queue[0]
        if not self.breaker.allow(name, args):
            return self._fail("repeat", f"同一個動作連續第 {self.breaker.repeat_limit} 次")
        veto = self.tm.bus.before_run(self.task, name, args)
        spec = AGENT_TOOL_SPECS.get(name)
        skipped = self._skip(self.task, name, args) if veto is None and self._skip is not None else None
        if skipped:
            return self._skip_step(name, skipped)
        if veto is not None:
            ok, result, why = False, "", veto
        else:
            with self._locks(spec.resources if spec else frozenset()):
                ok, result = self._execute(self.task, name, args)
            why = None
            if self._preempted():  # 這一步執行期間期限到了：動作已經發生，只記進 calls，不再轉換狀態
                self.task.calls.append((name, args, ok))
                return
        self._queue.pop(0)
        if why is None:  # 被否決的沒有執行，不算進任務的 calls
            self.task.calls.append((name, args, ok))
        self._executed += 1
        fact = describe(name, args, ok)
        self._facts.append(fact)
        step = (self._executed, self._executed + len(self._queue))
        if not ok:
            self._failed, self._failed_detail = ("vetoed" if why else "step"), why or ""
            self._observations.append(f"{fact}（{why}）" if why else fact)
            self.tm.transition(self.task, "running", "step_failed", step=step, tool=name, fact=fact)
            return self._replan_or_fail(self._failed, why or "", self._observations + ["沒有執行"] * len(self._queue))
        self._ok += 1
        if spec is not None and spec.yield_to_replan:
            self.task.extra["reply"] = result
        else:  # 工具回覆只在它是最後一步時直接送；後面還做了別的動作 → 結果走 Chat（說的要包含後面做的事）
            self.task.extra.pop("reply", None)
        self._observations.append(result if spec is not None and spec.yield_to_replan else fact)
        self.tm.transition(self.task, "running", "step", step=step, tool=name, fact=fact)
        if self._queue:
            return
        if spec is not None and spec.yield_to_replan and self._can_replan():  # 計畫停在資訊採集：帶著結果規劃下一步
            return self._enter_replan(self._observations)
        self._failed = None
        self._finish("succeeded", "succeeded", self._fact())

    def _skip_step(self, name: str, fact: str) -> None:
        """這一步不執行（已經做過、使用者後來改了主意）：不算失敗、不進 calls；最後一步就照做完收"""
        self._queue.pop(0)
        self._executed += 1
        self._facts.append(fact)
        self._observations.append(fact)
        self.task.extra.pop("reply", None)
        self.tm.transition(self.task, "running", "step", step=(self._executed, self._executed + len(self._queue)), tool=name, fact=fact)
        if not self._queue:
            self._failed = None
            self._finish("succeeded", "succeeded", self._fact())

    def _preempted(self) -> bool:
        """任務在 FSM 之外被結束（task_runner 的期限到了強制 FAILED）：FSM 收工，不再轉換狀態"""
        if self.task.done:
            self.phase, self._queue = "done", []
            return True
        return False

    # ---- 重新規劃與終態 ----
    def _can_replan(self) -> bool:
        """提議只照使用者點頭的那份計畫執行：重新規劃排出的步驟沒經過同意，不做（計畫 2026-12-15-chat-agent-handoff §3.4）"""
        return not self.proposal and self.replans < self.max_replans and not self.breaker.over_budget

    def _replan_or_fail(self, reason: str, detail: str, observations: List[str]) -> None:
        if self._can_replan():
            return self._enter_replan(observations)
        self._fail("budget" if self.replans < self.max_replans else reason, detail)

    def _enter_replan(self, observations: List[str]) -> None:
        self.replans += 1
        self._replan_input = Replan(list(self._original), list(observations))
        self._queue = []
        self.phase = "replanning"
        self.tm.transition(self.task, "running", "replanning")

    def _conclude(self) -> None:
        """沒有步驟可以做了：之前的失敗沒補救 → FAILED；做成過任何一步 → SUCCEEDED；什麼都沒做 → EMPTY"""
        if self._failed is not None:
            return self._fail(self._failed, self._failed_detail)
        if self._ok:
            return self._finish("succeeded", "succeeded", self._fact())
        self._finish("succeeded", "empty", None)

    def _give_up(self, reason: str, detail: str = "") -> None:
        """規劃本身失敗（length、規劃錯誤）：提議還沒核准時安靜結束成 EMPTY（什麼都還沒做），其他照常 FAILED"""
        if self.proposal and not self.approved:
            self.task.extra["fail_reason"] = reason
            return self._finish("succeeded", "empty", None)
        self._fail(reason, detail)

    def _fail(self, reason: str, detail: str = "") -> None:
        self.task.extra["fail_reason"] = reason
        if detail:
            self.task.extra.setdefault("fail_detail", detail)
        self._finish("failed", "failed", self._fact())

    def _fact(self) -> Optional[str]:
        return "；".join(self._facts) or None

    def _finish(self, state: str, kind: str, fact: Optional[str]) -> None:
        self.phase, self._queue = "done", []
        self.tm.transition(self.task, state, kind, fact=fact)
