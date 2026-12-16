"""背景任務的執行（計畫 docs/plans/active/v1_0_chat_agent.md §1、§3.3）：AgentPool（每個任務一條執行緒，最多 AGENT_MAX_CONCURRENT 個並行，
其餘排隊）、旁白執行緒（promises.poll＋narrator.tick）、資源鎖（只在任務之間互斥）、讓位前景（foreground_busy＋TalkerGate），
以及把 ThinAgentFSM 與 Hook 接到 slow_path 的實作（含 front_action 的前景視窗漂移檢查）。
提議（計畫 2026-12-15-chat-agent-handoff §3.4）：任務停在 AWAITING 時放掉 AgentPool 的位置、記成待確認的提議（同時最多一個，新的取代舊的）；
pipeline 每句開頭 take_proposal()，肯定就 approve()（重新排進 AgentPool，期限從核准起算），否則 decline()；逾時 PROPOSAL_TTL_S 由旁白執行緒作廢。
動作帳（計畫 2026-12-15-chat-agent-handoff §3.5 W-2、X-1）：前景每句做完的動作、任務每一步成功的動作都記下（下令順序、做完順序、誰做的）；
任務每一步執行前查帳：建立（或核准）後前景做過同一個動作 → 不重做；比它晚下的指令做了相反動作 → 不做，以後下的為準。
threaded=False（測試的 ManualRunner）不起執行緒：step() 讓每個進行中的任務推進一次、narrate() 講一輪旁白。"""
import contextlib
import itertools
import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, FrozenSet, Iterator, List, Optional, Tuple

from mac_ai import config
from mac_ai.router import slow_path
from mac_ai.router.background import agent, narrator, tasks
from mac_ai.router.macos import context
from mac_ai.router.exec.exec_context import EXTERNAL_TIMEOUT_S, ExecContext
from mac_ai.router.macos.proc import _run

RESOURCES = ("apps", "browser", "screen", "system")
SAFETY_PRIORITY, FRONT_PRIORITY, NARRATE_PRIORITY = 0, 1, 90
NARRATE_POLL_S = 0.2  # 旁白執行緒多久看一次（promises.poll＋narrator.tick）
ACT_LOG_SIZE = 64  # 動作帳只留最近的（任務期限 90 秒內的動作遠少於這個數）

Act = Tuple[int, int, Optional[int], str, dict]  # (下令順序, 做完順序, 任務 id（前景是 None）, 工具, 參數)

Emit = Callable[[dict], None]


def _read_front_app() -> Optional[str]:
    front = context.read_front(_run)
    return front.app if front else None


def front_veto(read_front_app: Callable[[], Optional[str]]) -> tasks.Veto:
    """safety Hook 的視窗漂移部分（§3.3）：front_action 執行前，前景 App 要和任務啟動時一樣；換了就否決這一步（不對錯的視窗動手）"""
    def veto(task: tasks.Task, tool: str, args: dict) -> Optional[str]:
        if tool != "front_action":
            return None
        want, now = task.extra.get("front_app"), read_front_app()
        if now != want:
            return f"前景換了（{want or '讀不到'} → {now or '讀不到'}），不對換過的視窗動手"
        return None
    return veto


class TaskRunner:
    """plan／preflight／execute／fallback／speak 預設接 slow_path（測試注入假的）；簽名都以 task.extra（info）為準"""

    def __init__(self, emit: Optional[Emit] = None, clock: Callable[[], float] = time.monotonic, threaded: bool = True,
                 max_concurrent: int = config.AGENT_MAX_CONCURRENT, log_path=None, read_front_app=_read_front_app,
                 plan=slow_path.agent_plan, preflight=slow_path.agent_preflight, execute=slow_path.agent_execute,
                 fallback=slow_path.agent_fallback, speak=None, log: Callable[[str], None] = print):
        self.emit = emit or (lambda event: None)
        self.clock, self.threaded, self.max_concurrent = clock, threaded, max_concurrent
        self._plan, self._preflight, self._execute, self._fallback = plan, preflight, execute, fallback
        self._log = log
        self.bus = tasks.EventBus(log)
        self.tm = tasks.TaskManager(self.bus, clock)
        self.gate = narrator.TalkerGate()
        self.promises = tasks.Promises(self.tm)
        self.narrator = narrator.Narrator(speak or self._speak, lambda e: self.emit(e), clock, self.gate, log=log)
        self.bus.register_veto("safety", SAFETY_PRIORITY, agent.safety_veto)
        self.bus.register_veto("front", FRONT_PRIORITY, front_veto(read_front_app))
        self.bus.register("board", tasks.BOARD_PRIORITY, tasks.board_hook(lambda e: self.emit(e), log_path))
        self.bus.register("promises", tasks.PROMISES_PRIORITY, self.promises)
        self.bus.register("memory", tasks.MEMORY_PRIORITY, tasks.memory_hook())
        self.bus.register("narrate", NARRATE_PRIORITY, self.narrator)
        self._locks: Dict[str, threading.Lock] = {name: threading.Lock() for name in RESOURCES}
        self._lock = threading.Lock()
        self._running: List[tasks.Task] = []
        self._queued: List[tasks.Task] = []
        self._threads: Dict[int, threading.Thread] = {}
        self._fg = 0
        self._fg_cond = threading.Condition()
        self._stopping = threading.Event()
        self._proposal: Optional[tasks.Task] = None  # 等點頭的提議（AWAITING）
        self._seq = itertools.count(1)
        self._acts: Deque[Act] = deque(maxlen=ACT_LOG_SIZE)
        self._narrate_thread: Optional[threading.Thread] = None
        if threaded:
            self._narrate_thread = threading.Thread(target=self._narrate_loop, name="narrator", daemon=True)
            self._narrate_thread.start()

    # ---- 前景 ----
    @contextlib.contextmanager
    def foreground(self) -> Iterator[None]:
        """前景這一句（路由、本機工具、前景 Chat）：任務的下一步等它結束才執行；旁白等它講完（TalkerGate）。前景不拿資源鎖、不等任務"""
        with self._fg_cond:
            self._fg += 1
        try:
            with self.gate:
                yield
        finally:
            with self._fg_cond:
                self._fg -= 1
                self._fg_cond.notify_all()

    def note_foreground(self, calls) -> None:
        """前景這一句做完：成功的動作記進動作帳（下令與做完都算這一刻）"""
        with self._lock:
            for name, args, ok in calls:
                if ok and name != "chat_reply":
                    n = next(self._seq)
                    self._acts.append((n, n, None, name, dict(args)))

    def _check_act(self, task: tasks.Task, name: str, args: dict) -> Optional[str]:
        """任務這一步執行前查帳（新的先看）：比它晚下的指令（前景或別的任務）做了相反動作 → changed_fact；
        它建立（或核准）後前景做過同一個動作 → done_fact（別的任務做同一件事不算：那是各自的請求）"""
        mine = task.extra.get("issued", 0)
        with self._lock:
            acts = list(self._acts)
        for issued, done, owner, n, a in reversed(acts):
            if owner == task.id:
                continue
            if issued > mine and agent.opposite_action((n, a), (name, args)):
                return agent.changed_fact(name, args)
            if owner is None and done > mine and agent.same_action((n, a), (name, args)):
                return agent.done_fact(name, args)
        return None

    @property
    def foreground_busy(self) -> bool:
        return self._fg > 0

    def _wait_foreground(self) -> None:
        with self._fg_cond:
            self._fg_cond.wait_for(lambda: self._fg == 0 or self._stopping.is_set())

    @contextlib.contextmanager
    def locks(self, resources: FrozenSet[str]) -> Iterator[None]:
        """資源鎖：依固定順序拿（不會互相卡死）；同一個資源的步驟在任務之間排隊"""
        with contextlib.ExitStack() as stack:
            for name in sorted(resources):
                if name in self._locks:
                    stack.enter_context(self._locks[name])
            yield

    # ---- 啟動 ----
    def launch(self, intent: str, origin: str = "agent", front_app: Optional[str] = None, **info) -> Optional[tasks.Task]:
        """建立任務並交給 AgentPool（立刻回來）。info：slow_path 的 agent_* 要的欄位（local_miss、front、done、blocked、targets、web、guard）；
        front_app：啟動時的前景 App（front_action 的視窗漂移檢查）。滿了就排隊（queued 事件）。
        關閉中（shutdown 之後）不建任務、回 None：排進去也永遠不會開始，前景不能說已經接下（計畫 2026-12-15-chat-agent-handoff S-3）"""
        if self._stopping.is_set():
            return None
        self.tm.forget_done()  # 前面幾句的 attach_chat_line 都已經做完（command_worker 單執行緒）
        info.setdefault("web", True)
        task = self.tm.create(intent, origin, utterance=intent, front_app=front_app, **info)
        task.extra["origin"] = origin  # slow_path 的 agent_* 只看 info
        task.extra["launch"] = dict(info, front_app=front_app)  # 第一關之後才到的提議另建任務時沿用
        task.extra["ctx"] = ExecContext(utterance=intent)
        task.extra["issued"] = next(self._seq)  # 下令順序（動作帳比先後）
        agent.ThinAgentFSM(task, self.tm, plan=lambda t, r: self._plan(t.extra, r), preflight=lambda t, c: self._preflight(t.extra, c),
                           execute=self._run_step, fallback=lambda t: self._fallback(t.extra), locks=self.locks, skip=self._check_act,
                           web=info["web"])
        self._enqueue(task)
        return task

    def launch_proposal(self, task: tasks.Task, line: str) -> Optional[tasks.Task]:
        """第一關已經沒排出步驟之後才到的提議台詞：另建一個 origin=chat 的任務，直接跑第二關（沿用原任務的啟動資料）"""
        info = {k: v for k, v in task.extra.get("launch", {}).items() if k not in ("proposal", "retry", "retry_of", "judge")}
        return self.launch(task.intent, "chat", proposal=line, **info)

    def _enqueue(self, task: tasks.Task) -> None:
        with self._lock:
            start = not self._stopping.is_set() and len(self._running) < self.max_concurrent
            (self._running if start else self._queued).append(task)
        if start:
            self._start(task)
        else:
            self.tm.transition(task, "queued")

    # ---- 提議 ----
    def _hold(self, task: tasks.Task) -> None:
        """任務停在 AWAITING：記成待確認的提議；已經有一個就作廢舊的（同時最多一個）"""
        task.extra["awaiting_t"] = self.clock()
        with self._lock:
            old, self._proposal = self._proposal, task
        if old is not None and old is not task:
            self.decline(old)

    def take_proposal(self) -> Optional[tasks.Task]:
        """每句開頭取走待確認的提議（只有緊接著的這一句能回答）；已經逾時的作廢、回 None"""
        with self._lock:
            task, self._proposal = self._proposal, None
        if task is None or task.done:
            return None
        if self.clock() - task.extra.get("awaiting_t", self.clock()) >= config.PROPOSAL_TTL_S:
            self.decline(task)
            return None
        return task

    def approve(self, task: tasks.Task) -> bool:
        """核准：照已經驗過的計畫執行，重新排進 AgentPool（期限、slow 從核准起算）"""
        fsm: agent.ThinAgentFSM = task.extra["fsm"]
        if self._stopping.is_set() or fsm.phase != "awaiting" or task.done:
            return False
        with self._lock:
            start = len(self._running) < self.max_concurrent
            (self._running if start else self._queued).append(task)
        task.extra["issued"] = next(self._seq)  # 核准才算下令
        fsm.approve(queued=not start)
        if start:
            self._start(task)
        return True

    def decline(self, task: tasks.Task) -> None:
        """作廢：CANCELLED（kind=declined），不出聲、不寫記憶"""
        task.extra["fsm"].decline()

    def _expire_proposal(self) -> None:
        with self._lock:
            task = self._proposal
            due = task is not None and self.clock() - task.extra.get("awaiting_t", self.clock()) >= config.PROPOSAL_TTL_S
            if due:
                self._proposal = None
        if due:
            self.decline(task)

    def _run_step(self, task: tasks.Task, name: str, args: dict):
        """任務自己的 ExecContext：每一步重設「這一步」的狀態（前景每步重讀，視窗漂移才看得到）"""
        ctx: ExecContext = task.extra["ctx"]
        ctx.step, ctx.results, ctx.status, ctx.escalate, ctx.front_loaded = {"route": "cloud"}, [], None, None, False  # 雲端規劃的步驟（看畫面走雲端視覺）
        ok, result = self._execute(ctx, name, args)
        if ok:
            with self._lock:
                self._acts.append((task.extra.get("issued", 0), next(self._seq), task.id, name, dict(args)))
        return ok, result

    def _start(self, task: tasks.Task) -> None:
        task.extra["started_t"] = self.clock()  # 期限從開始執行起算（排隊的時間不算）
        if not self.threaded:
            return
        thread = threading.Thread(target=self._run_task, args=(task,), name=f"agent-{task.id}", daemon=True)
        self._threads[task.id] = thread
        thread.start()

    def _run_task(self, task: tasks.Task) -> None:
        fsm: agent.ThinAgentFSM = task.extra["fsm"]
        try:
            while not fsm.done and fsm.phase != "awaiting":
                if fsm.phase == "executing":  # 每一步執行前先讓前景（含視窗漂移檢查，前景剛切 App 時要等它切完）
                    self._wait_foreground()
                fsm.tick()
            if fsm.phase == "awaiting":  # 等點頭：執行緒收工、放掉位置（finally），核准後重新排進來
                self._hold(task)
        except Exception as e:  # 實作錯誤：任務算失敗，執行緒不能悄悄死掉
            self._log(f"⚠️ 背景任務 {task.id} 出錯（{type(e).__name__}: {e}）")
            self._force(task, "failed")
        finally:
            self._finished(task)

    def _finished(self, task: tasks.Task) -> None:
        with self._lock:
            if task not in self._running:  # 期限到了已經先放掉位置，執行緒收尾時不再放一次
                return
            self._running.remove(task)
            nxt = self._queued.pop(0) if self._queued and not self._stopping.is_set() else None
            if nxt is not None:
                self._running.append(nxt)
        if nxt is not None:
            self._start(nxt)

    def _force(self, task: tasks.Task, state: str) -> None:
        if task.done:
            return
        try:
            self.tm.transition(task, state, fact=task.fact or None)
        except tasks.IllegalTransition:  # 剛好同時結束
            pass

    # ---- 旁白 ----
    def _speak(self, scene: str, ts, **kw) -> Optional[str]:
        return slow_path.narration_text(scene, ts, board=self.tm.board(), **kw)

    def narrate(self) -> int:
        """旁白一輪：期限到了的任務判 FAILED、提議逾時作廢、promises 逾時發 slow、導演講能講的；回傳送出的則數"""
        self._enforce_deadline()
        self._expire_proposal()
        self.promises.poll()
        return self.narrator.tick()

    def _enforce_deadline(self) -> None:
        """開始執行超過 AGENT_TASK_DEADLINE_S 還沒結束：取消、fail_reason=deadline、強制 FAILED（終態旁白照常講失敗），並放掉 AgentPool 的位置。
        卡在雲端或工具裡的執行緒回來時 FSM 看到任務已結束就收工（ThinAgentFSM._preempted）"""
        now = self.clock()
        with self._lock:
            due = [t for t in self._running if not t.done and now - t.extra.get("started_t", now) >= config.AGENT_TASK_DEADLINE_S]
        for task in due:
            self.tm.cancel(task.id)
            task.extra["fail_reason"] = "deadline"
            self._force(task, "failed")
            self._finished(task)

    def _narrate_loop(self) -> None:
        while not self._stopping.wait(NARRATE_POLL_S):
            try:
                self.narrate()
            except Exception as e:
                self._log(f"⚠️ 旁白執行緒出錯（{type(e).__name__}: {e}）")

    # ---- 不起執行緒（ManualRunner） ----
    def step(self) -> int:
        """每個進行中的任務推進一次（前景正在忙就不推進執行中的步驟）；回傳推進的任務數"""
        with self._lock:
            running = list(self._running)
        moved = 0
        for task in running:
            fsm: agent.ThinAgentFSM = task.extra["fsm"]
            if not fsm.done and not (fsm.phase == "executing" and self.foreground_busy):
                fsm.tick()
                moved += 1
            if fsm.done or fsm.phase == "awaiting":
                self._finished(task)
            if fsm.phase == "awaiting":
                self._hold(task)
        return moved

    def drain(self, timeout: float) -> bool:
        """等進行中與排隊的任務全部結束（--text 一次性模式），再講一輪旁白；逾時回 False（不取消，交給 shutdown）"""
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                running = list(self._running)
            if not running:
                break
            left = deadline - time.monotonic()
            thread = self._threads.get(running[0].id)
            if left <= 0 or thread is None:
                return False
            thread.join(left)
        self.narrate()
        return True

    # ---- 關閉 ----
    def shutdown(self, timeout: float = EXTERNAL_TIMEOUT_S) -> None:
        """取消全部任務；排隊中的直接 CANCELLED；執行緒最多等 timeout 秒（不等雲端回應），還沒結束的強制 CANCELLED"""
        self._stopping.set()
        with self._fg_cond:
            self._fg_cond.notify_all()
        with self._lock:
            queued, self._queued = self._queued, []
            running = list(self._running)
            proposal, self._proposal = self._proposal, None
        if proposal is not None:
            self.decline(proposal)
        for task in running:
            self.tm.cancel(task.id)
        for task in queued:
            self._force(task, "cancelled")
        deadline = time.monotonic() + timeout
        threads = list(self._threads.values()) + ([self._narrate_thread] if self._narrate_thread else [])
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        for task in running:
            self._force(task, "cancelled")


RUNNER: Optional[TaskRunner] = None


def start(emit: Optional[Emit] = None) -> TaskRunner:
    """assistant 啟動時呼叫：起全域的 TaskRunner（emit＝送 UI 的函式；router 不 import ui_bus）"""
    global RUNNER
    if RUNNER is None:
        RUNNER = TaskRunner(emit, log_path=config.TASK_LOG)
    return RUNNER


def stop() -> None:
    global RUNNER
    runner, RUNNER = RUNNER, None
    if runner is not None:
        runner.shutdown()
