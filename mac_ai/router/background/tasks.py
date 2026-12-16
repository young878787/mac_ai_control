"""背景任務的狀態、事件與 Hook（計畫 docs/plans/active/v1_0_chat_agent.md §4.2）。
TaskManager.transition 是唯一能改任務狀態的地方：先更新看板，再交給 EventBus 依優先序同步執行 Hook。
這裡只有機制與不依賴編排層的 Hook（board、promises、memory）；safety（工具白名單、視窗漂移）與 narrate 由上層登記。
執行緒：AgentPool、旁白、前景都會碰同一個 TaskManager，狀態都在鎖內改；Hook 在鎖外執行（Hook 可以再呼叫 transition）。"""
import itertools
import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, FrozenSet, List, Literal, Optional, Tuple

from mac_ai import config
from mac_ai.router.chat import memory

State = Literal["created", "queued", "running", "slow", "awaiting", "succeeded", "failed", "cancelled"]
TERMINAL: FrozenSet[str] = frozenset({"succeeded", "failed", "cancelled"})  # EMPTY＝succeeded＋kind「empty」；提議作廢＝cancelled＋kind「declined」
_NEXT: Dict[str, FrozenSet[str]] = {
    "created": frozenset({"queued", "running", "slow", "awaiting"}) | TERMINAL,  # created→awaiting：origin=chat 第一關沒排出步驟、第二關排出提議
    "queued": frozenset({"running", "slow"}) | TERMINAL,
    "running": frozenset({"running", "slow", "awaiting"}) | TERMINAL,  # running→running：planned、step、step_failed、replanning…
    "slow": frozenset({"running"}) | TERMINAL,
    "awaiting": frozenset({"running", "queued", "cancelled"}),  # 提議等點頭：核准（approved，AgentPool 滿了先排隊）或作廢（declined，含逾時、關閉）
}
SALIENCE = {"created": 0.1, "planned": 0.2, "step": 0.2, "queued": 0.3, "slow": 0.6, "step_failed": 0.8, "preflight_rejected": 0.8,
            "replanning": 0.2, "awaiting": 0.2, "approved": 0.2}  # 沒列到的（終態）＝1.0（旁白門檻 0.5，§5）
_MEMORY_STATUS = {"succeeded": "ok", "failed": "failed", "cancelled": "cancelled", "empty": "empty"}


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).casefold()


class IllegalTransition(Exception):
    pass


@dataclass(frozen=True)
class TaskEvent:
    task_id: int
    intent: str                      # 原句
    state: State
    kind: str                        # created／queued／planned／step／step_failed／preflight_rejected／replanning／slow／awaiting／approved／succeeded／failed／cancelled／empty／declined
    step: Optional[Tuple[int, int]]  # (i, n)
    tool: Optional[str]
    fact: Optional[str]              # 只放真的發生的事（不放網址、路徑、原始結果）
    salience: float
    t: float                         # 注入的時鐘


@dataclass
class Task:
    id: int
    intent: str
    origin: Literal["agent", "chat"]  # chat：回話時投機啟動的；排出步驟（或提議等點頭）前不顯示、不算進任務控制、不發 slow
    created_t: float
    state: State = "created"
    kind: str = "created"
    step: Optional[Tuple[int, int]] = None
    fact: str = ""
    planned: bool = False  # 排出步驟或提議等點頭之後為 True（看得到）
    cancel_requested: bool = False
    calls: list = field(default_factory=list)  # 任務自己 ExecContext 的 calls（(name, args, ok)），終態交給 memory Hook
    last_narration: str = ""  # 旁白防重複用；不進任何記憶軌道
    extra: dict = field(default_factory=dict)  # 上層的附帶資料（blocked、啟動時的前景 App…）

    @property
    def done(self) -> bool:
        return self.state in TERMINAL

    @property
    def visible(self) -> bool:
        """origin=agent、排出步驟（或提議等點頭）之後、重啟的任務（retry_of）建立即可見"""
        return self.origin == "agent" or self.planned or self.extra.get("retry_of") is not None


Hook = Callable[[TaskEvent, Task], None]
Veto = Callable[[Task, str, dict], Optional[str]]


class EventBus:
    """Hook 依優先序（小的先）同步執行；一個 Hook 拋例外只記 log，其他照跑、任務不中斷。
    before_run 的否決 Hook 也依優先序：第一個回傳原因的就否決；否決 Hook 拋例外＝否決（寧可不做）"""

    def __init__(self, log: Callable[[str], None] = print):
        self._hooks: List[Tuple[int, str, Hook]] = []
        self._vetoes: List[Tuple[int, str, Veto]] = []
        self._log = log

    def register(self, name: str, priority: int, hook: Hook) -> None:
        self._hooks = sorted(self._hooks + [(priority, name, hook)], key=lambda h: h[0])

    def register_veto(self, name: str, priority: int, veto: Veto) -> None:
        self._vetoes = sorted(self._vetoes + [(priority, name, veto)], key=lambda h: h[0])

    def emit(self, event: TaskEvent, task: Task) -> None:
        for _, name, hook in self._hooks:
            try:
                hook(event, task)
            except Exception as e:
                self._log(f"⚠️ Hook {name} 失敗（{type(e).__name__}: {e}），其他 Hook 照跑")

    def before_run(self, task: Task, tool: str, args: dict) -> Optional[str]:
        for _, name, veto in self._vetoes:
            try:
                reason = veto(task, tool, args)
            except Exception as e:
                reason = f"{name} 檢查失敗（{type(e).__name__}）"
            if reason:
                return reason
        return None


class TaskManager:
    def __init__(self, bus: EventBus, clock: Callable[[], float] = time.monotonic):
        self.bus, self.clock = bus, clock
        self._lock = threading.RLock()
        self._tasks: Dict[int, Task] = {}
        self._ids = itertools.count(1)
        self._ended = itertools.count(1)  # 結束順序（可重啟的紀錄看最新結束的一件；時鐘可能相同）

    def create(self, intent: str, origin: Literal["agent", "chat"] = "agent", **extra) -> Task:
        with self._lock:
            task = Task(id=next(self._ids), intent=intent, origin=origin, created_t=self.clock(), extra=extra)
            self._tasks[task.id] = task
        self.bus.emit(self._event(task, "created", None, None), task)
        return task

    def transition(self, task: Task, state: State, kind: Optional[str] = None, step: Optional[Tuple[int, int]] = None,
                   tool: Optional[str] = None, fact: Optional[str] = None, salience: Optional[float] = None) -> TaskEvent:
        """唯一能改任務狀態的入口：合法才改，先更新看板（任務本身），再 emit 一次。非法轉換拋 IllegalTransition"""
        kind = kind or state
        with self._lock:
            if state not in _NEXT.get(task.state, frozenset()):
                raise IllegalTransition(f"任務 {task.id}：{task.state} → {state}（{kind}）")
            task.state, task.kind = state, kind
            if step is not None:
                task.step = step
            if fact:
                task.fact = fact
            if kind == "planned" or state == "awaiting":
                task.planned = True
            if state in TERMINAL:
                task.extra["ended"], task.extra["ended_t"] = next(self._ended), self.clock()
            event = self._event(task, kind, tool, fact, salience)
        self.bus.emit(event, task)
        return event

    def cancel(self, task_id: int) -> bool:
        """請求取消：下一次 tick() 前生效（已經做完的步驟不復原）。任務已結束或不存在回 False"""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.done:
                return False
            task.cancel_requested = True
            return True

    def attach_chat_line(self, task_id: int, text: str) -> str:
        """前景 Chat 的台詞裡有提議（slow_path 用 proposal_cue 篩過；計畫 2026-12-15-chat-agent-handoff §3.3）。回傳：
        kept＝第一關還在跑：記下，第一關 EMPTY 時 FSM 直接進第二關；late＝第一關已經沒排出步驟（close_line 過）：呼叫端另建提議任務；
        ignored＝已經排出步驟、已經結束（失敗）或找不到"""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.planned:
                return "ignored"
            if task.extra.get("line_closed"):
                return "late"
            if task.done:
                return "ignored"
            task.extra["chat_line"] = text
            return "kept"

    def close_line(self, task: Task) -> Optional[str]:
        """第一關沒排出步驟時由 FSM 呼叫：取走已經到的台詞，之後到的台詞改走 late（與 attach_chat_line 在同一把鎖裡，不會漏接）"""
        with self._lock:
            task.extra["line_closed"] = True
            return task.extra.pop("chat_line", None)

    def get(self, task_id: int) -> Optional[Task]:
        with self._lock:
            return self._tasks.get(task_id)

    def active(self, quiet: bool = False) -> List[Task]:
        """還沒結束、而且看得到的任務（origin=chat 要排出步驟後才算），舊→新；任務控制（好了沒、算了）只看這些。
        quiet：連還沒排出步驟的 origin=chat 任務（規劃中的靜默任務）也算（「好了沒」，計畫 2026-12-15-chat-agent-handoff W-3）"""
        with self._lock:
            return [t for t in self._tasks.values() if not t.done and (t.visible or quiet)]

    def board(self, quiet: bool = False) -> List[dict]:
        """即時看板快照（給 Chat 的 user 訊息與 UI）：{task_id, intent, state, step（shown_step）, elapsed_s}；
        quiet：連規劃中的靜默任務也列（多一個 quiet＝True，看板句是「還在看要不要動手」）"""
        now = self.clock()
        with self._lock:
            return [{"task_id": t.id, "intent": t.intent, "state": t.state, "step": shown_step(t.step, t.state), "elapsed_s": now - t.created_t,
                     **({} if t.visible else {"quiet": True})}
                    for t in self._tasks.values() if not t.done and (t.visible or quiet)]

    def same_request(self, intent: str) -> Optional[Task]:
        """還沒結束、原句（去掉標點與空白、不分大小寫）相同的任務（去重，W-1）；含規劃中的靜默任務"""
        want = _plain(intent)
        with self._lock:
            return next((t for t in self._tasks.values() if not t.done and _plain(t.intent) == want), None)

    def forget_done(self) -> None:
        """丟掉已結束的任務（記憶與 log 已經由 Hook 寫好），只留最新結束的一件（可重啟的紀錄，計畫 2026-12-15-chat-agent-handoff §3.6）"""
        with self._lock:
            last = self._last_done()
            self._tasks = {k: t for k, t in self._tasks.items() if not t.done or t is last}

    def _last_done(self) -> Optional[Task]:
        done = [t for t in self._tasks.values() if t.done]
        return max(done, key=lambda t: t.extra.get("ended", 0)) if done else None

    def restartable(self) -> Optional[Task]:
        """可重啟的紀錄（§3.6）：沒有進行中的任務（含 awaiting 與規劃中的靜默任務）、最新結束的那件在 RETRY_WINDOW_S 內、
        它是有提議的 EMPTY 或 failed、這條鏈還沒重啟過（它本身不是重啟的任務）。作廢的重啟判斷不算重啟：看它重啟的那一件"""
        with self._lock:
            if any(not t.done for t in self._tasks.values()):
                return None
            last = self._last_done()
        if last is not None and last.kind == "declined" and last.extra.get("retry_of") is not None:
            last = last.extra["retry_of"]
        if last is None or last.extra.get("retry_of") is not None:
            return None
        if self.clock() - last.extra.get("ended_t", 0.0) > config.RETRY_WINDOW_S:
            return None
        return last if (last.kind == "empty" and last.extra.get("proposal")) or last.state == "failed" else None

    def _event(self, task: Task, kind: str, tool: Optional[str], fact: Optional[str], salience: Optional[float] = None) -> TaskEvent:
        return TaskEvent(task.id, task.intent, task.state, kind, task.step, tool, fact,
                         SALIENCE.get(kind, 1.0) if salience is None else salience, self.clock())


def shown_step(step: Optional[Tuple[int, int]], state: str) -> Optional[Tuple[int, int]]:
    """給人看的步數 (正在做第幾步, 共幾步)。任務內部的 step 是 (做完幾步, 共幾步)：進行中顯示下一步，終態顯示最後做的那一步"""
    if not step or not step[1] or state in TERMINAL:
        return step
    return min(step[0] + 1, step[1]), step[1]


# ---------- 不依賴編排層的 Hook ----------
BOARD_PRIORITY, PROMISES_PRIORITY, MEMORY_PRIORITY = 10, 20, 30  # safety 0、narrate 90 由上層登記


def board_hook(emit: Callable[[dict], None], log_path: Optional[Path] = None) -> Hook:
    """送 UI 的 task 事件，並寫 logs/runtime/tasks.jsonl（家目錄換成 ~）。origin=chat 排出步驟前不送 UI（不顯示）"""
    home = str(Path.home())

    def hook(event: TaskEvent, task: Task) -> None:
        if log_path is not None:
            record = {"t": round(event.t, 3), "origin": task.origin, **{k: v for k, v in event.__dict__.items() if k != "t"}}
            line = json.dumps(record, ensure_ascii=False).replace(home, "~")
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        if task.visible:
            emit({"type": "task", "task_id": event.task_id, "intent": event.intent, "state": event.state,
                  "step": list(shown_step(event.step, event.state) or []) or None, "fact": event.fact,
                  "elapsed_s": round(event.t - task.created_t, 1)})
    return hook


class Promises:
    """promises Hook：origin=agent 自 created、origin=chat 自 planned 記帳，提議自核准（approved）起算；等點頭（awaiting）期間不計時；終態結清；
    poll() 由旁白執行緒定期呼叫，過了 AGENT_SLOW_S 還沒結清 → transition(slow)，每個任務最多一次"""

    def __init__(self, tm: TaskManager, slow_s: Optional[float] = None):
        self.tm, self.slow_s = tm, config.AGENT_SLOW_S if slow_s is None else slow_s
        self._lock = threading.Lock()
        self._open: Dict[int, float] = {}
        self._slowed: set = set()

    def __call__(self, event: TaskEvent, task: Task) -> None:
        with self._lock:
            if event.state in TERMINAL or event.state == "awaiting":
                self._open.pop(task.id, None)
            elif event.kind == "approved":
                self._open[task.id] = event.t
            elif (event.kind == "created" and task.origin == "agent") or (event.kind == "planned" and task.origin == "chat"):
                self._open.setdefault(task.id, event.t)

    def poll(self) -> None:
        now = self.tm.clock()
        with self._lock:
            due = [tid for tid, t0 in self._open.items() if now - t0 >= self.slow_s and tid not in self._slowed]
            self._slowed.update(due)
        for tid in due:
            task = self.tm.get(tid)
            if task is None or task.done:
                continue
            try:
                self.tm.transition(task, "slow", fact=None)
            except IllegalTransition:  # 剛好同時結束
                pass


def memory_hook(store: Optional[memory.MemoryStore] = None) -> Hook:
    """終態寫進工具／任務歷程軌道（origin=task），不寫 Chat 對話軌道；EMPTY 寫成 status=empty。
    一直看不到的任務（origin=chat 沒排出步驟就結束：EMPTY、靜默取消）不寫，但 Chat 提議過的 EMPTY 要寫（Chat 才知道說了要做卻沒動，§3.6）；
    作廢的提議（declined）不寫"""
    def hook(event: TaskEvent, task: Task) -> None:
        if event.state not in TERMINAL or event.kind == "declined" or not (task.visible or task.extra.get("proposal")):
            return
        (store or memory.STORE).add_action(task.intent, task.calls, fact_summary=task.fact,
                                           status=_MEMORY_STATUS["empty" if event.kind == "empty" else event.state], origin="task")
    return hook
