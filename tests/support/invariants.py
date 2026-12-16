"""背景任務的全域不變式（計畫 docs/plans/active/2026-12-15-chat-agent-handoff.md §6.1）。
attach(runner, monkeypatch) 在 ManualRunner 上掛一條時間線（Timeline）：每一句（process_voice_command）、任務的每次轉換、
送出的旁白（拆到每個任務與它的 scene）、每次雲端請求，依發生順序記下。check(timeline) 先把還在跑的任務推進完、講一輪旁白，再逐條檢查。
tests/flow/conftest.py 在 tests/flow/agent、tests/flow/tasks 與 test_route_lanes.py 用到 runner 的測試 teardown 自動檢查；
標了 xfail 的測試不自動檢查（重現用的測試自己呼叫 check，違反才會變成 xfail）。

    timeline = runner.timeline
    check(timeline)                  # 違反時拋 AssertionError，訊息列出每一條
    check(timeline, drive=False)     # 不推進、不講旁白，只看現在的狀態
"""
import re
from dataclasses import dataclass, field
from xml.sax.saxutils import escape
from typing import Dict, List, Optional

from mac_ai import config
from mac_ai.router import pipeline
from mac_ai.router.background import agent, tasks
from mac_ai.router.exec.exec_context import ExecContext
from mac_ai.router.intent.query_intent import proposal_cue
from mac_ai.router.llm import cloud_client
from mac_ai.router.slow_path import _TARGET_ARGS, STATE_TOOLS, intent_guard, named_in

ENABLED = ("I1", "I2", "I3", "I4", "I5", "I6", "I7", "I8", "I9")  # P0 開 I1、I2、I4、I7，P5 開 I3、I8，P6 開 I5、I6，P7 改 I4（重啟判斷）、開 I9
TERMINAL_SCENES = frozenset({"result", "failure", "empty"})
TIMELINE_PRIORITY = 5  # 在 board（10）之前記下轉換


@dataclass
class Utterance:
    text: str
    cloud: bool                                    # 這一句開始時有沒有雲端
    ctx: Optional[ExecContext] = None              # 這一句的前景 ExecContext（calls＝前景執行過的工具）
    outcome: Optional[dict] = None
    created: List[int] = field(default_factory=list)  # 這一句期間建立的任務
    cloud_requests: int = 0

    @property
    def guards(self) -> List[Optional[str]]:
        return [s.get("guard") for s in (self.outcome or {}).get("steps", [])]

    @property
    def acted(self) -> List[str]:
        return [n for n, _, _ in (self.ctx.calls if self.ctx else []) if n != "chat_reply"]


class Timeline:
    def __init__(self, runner):
        self.runner = runner
        self.entries: List[tuple] = []          # ("utterance"|"transition"|"narration"|"cloud", ...)，依發生順序
        self.utterances: List[Utterance] = []
        self.tasks: Dict[int, tasks.Task] = {}  # 建立過的全部任務（forget_done 丟掉的也留著）
        self.awaited: Dict[int, tuple] = {}     # 進 awaiting 時：(已執行步數, 提議計畫的步數)
        self.approved: Dict[int, int] = {}      # 核准時已執行的步數
        self.agent_users: List[str] = []        # 每次 Agent 規劃請求的 user 訊息
        self._calls_seen: Dict[int, int] = {}
        self.busy_retries: List[int] = []       # 建立時還有別的任務沒結束的重啟任務
        self._current: Optional[Utterance] = None

    # ---- 記錄 ----
    def _on_event(self, event: tasks.TaskEvent, task: tasks.Task) -> None:
        if event.kind == "created":
            if task.extra.get("retry_of") is not None and any(not x.done for x in self.tasks.values()):
                self.busy_retries.append(task.id)
            self.tasks[task.id] = task
            if self._current is not None:
                self._current.created.append(task.id)
        if event.kind == "awaiting":
            self.awaited[task.id] = (len(task.calls), event.step[1] if event.step else 0)
        if event.kind == "approved":
            self.approved[task.id] = len(task.calls)
        if len(task.calls) > self._calls_seen.get(task.id, 0):  # 這次轉換前任務真的執行了一步（略過的步驟不進 calls）
            self._calls_seen[task.id] = len(task.calls)
            name, args, ok = task.calls[-1]
            if ok:
                self.entries.append(("act", task.id, name, args))
        self.entries.append(("transition", task.id, event.state, event.kind))

    def narrations(self, task_id: int) -> List[str]:
        """這個任務被講過的 scene（合併的旁白拆開，各自算自己的 scene）"""
        return [scene for kind, items, _ in (e for e in self.entries if e[0] == "narration") for tid, scene in items if tid == task_id]

    def cancel_steps(self, task_id: int) -> int:
        """前景「算了」取消這個任務的次數（cancelled 場景由前景講）"""
        return sum(1 for u in self.utterances for s in (u.outcome or {}).get("steps", [])
                   if s.get("task_control") == "cancel" and s.get("task_id") == task_id)


def attach(runner, monkeypatch) -> Timeline:
    timeline = Timeline(runner)
    runner.timeline = timeline
    runner.bus.register("timeline", TIMELINE_PRIORITY, timeline._on_event)

    send = runner.narrator._send

    def record_send(batch, scene, text, now):
        sent = send(batch, scene, text, now)
        if sent:
            timeline.entries.append(("narration", [(i.task.id, i.scene) for i in batch], text))
        return sent
    runner.narrator._send = record_send

    chat = cloud_client.chat

    def record_chat(messages, *a, **kw):
        timeline.entries.append(("cloud", messages[0]["content"][:20] if messages else ""))
        if messages and messages[0]["content"] == cloud_client.AGENT_SYSTEM_PROMPT:
            timeline.agent_users.append(messages[1]["content"])
        if timeline._current is not None:
            timeline._current.cloud_requests += 1
        return chat(messages, *a, **kw)
    monkeypatch.setattr(cloud_client, "chat", record_chat)

    def make_ctx(*a, **kw):
        ctx = ExecContext(*a, **kw)
        if timeline._current is not None and timeline._current.ctx is None:
            timeline._current.ctx = ctx
        return ctx
    monkeypatch.setattr(pipeline, "ExecContext", make_ctx)

    process = pipeline._process

    def record_process(text, run):
        outer = timeline._current
        u = Utterance(text, cloud_client.available())
        timeline._current = u
        timeline.utterances.append(u)
        timeline.entries.append(("utterance", text))
        try:
            u.outcome = process(text, run)
            return u.outcome
        finally:
            timeline._current = outer  # 劇本在工具裡再說一句（取消落在步驟執行中）時，回到外層那句
    monkeypatch.setattr(pipeline, "_process", record_process)
    return timeline


# ---------- 不變式 ----------
def _i1(t: Timeline) -> List[str]:
    """每個建立的任務最後都在終態"""
    return [f"I1：任務 #{task.id}「{task.intent}」停在 {task.state}" for task in t.tasks.values() if not task.done]


def _i2(t: Timeline) -> List[str]:
    """每個執行過 ≥ 1 步的任務恰好一則終態旁白；cancelled 的由前景「算了」講（旁白 0 則、前景 1 次）"""
    out = []
    for task in t.tasks.values():
        if not task.calls or not task.done:
            continue
        said = [s for s in t.narrations(task.id) if s in TERMINAL_SCENES]
        if task.state == "cancelled":
            if said or t.cancel_steps(task.id) != 1:
                out.append(f"I2：任務 #{task.id} cancelled，終態旁白 {said}、前景取消 {t.cancel_steps(task.id)} 次")
        elif len(said) != 1:
            out.append(f"I2：任務 #{task.id}（{task.kind}）做過 {len(task.calls)} 步，終態旁白 {said}")
    return out


def _i3(t: Timeline) -> List[str]:
    """awaiting 的任務：點頭之前 run_tool 0 次；作廢後永遠 0 次；核准後最多照提議的計畫執行一次"""
    out = []
    for tid, (before, planned) in t.awaited.items():
        task, done = t.tasks[tid], len(t.tasks[tid].calls)
        if before or t.approved.get(tid, 0):
            out.append(f"I3：任務 #{tid} 點頭前執行了 {max(before, t.approved.get(tid, 0))} 步")
        elif tid not in t.approved and done:
            out.append(f"I3：任務 #{tid}（{task.kind}）沒有核准卻執行了 {done} 步")
        elif done > planned:
            out.append(f"I3：任務 #{tid} 提議 {planned} 步，核准後執行了 {done} 步")
    return out


def _judge_ok(t: Timeline, created: List[int]) -> bool:
    """有可重啟的紀錄時，G1／提問句最多一個重啟判斷任務，而且只停在 awaiting 或 EMPTY（之後可被作廢）；核准之後的執行由 I3 檢查"""
    tasks_ = [t.tasks[i] for i in created]
    return len(tasks_) <= 1 and all(x.extra.get("judge") and x.extra.get("retry_of") is not None and (x.id in t.approved or (
        not x.calls and (x.state == "awaiting" or x.kind in ("empty", "declined")))) for x in tasks_)


def _i4(t: Timeline) -> List[str]:
    """G1（每一步都是 no_action）：這一句前景不執行任何工具；任務只能是重啟判斷（沒有可重啟的紀錄就 0 個）。
    提問句（每一步都是 info_question）：前景不執行會改變狀態的工具；帶「上次沒做成」的只能是重啟判斷"""
    out = []
    for u in t.utterances:
        guards = u.guards
        if guards and all(g == "no_action" for g in guards) and (u.acted or not _judge_ok(t, u.created)):
            out.append(f"I4：G1「{u.text}」執行了 {u.acted}、建了任務 {u.created}")
        if guards and all(g == "info_question" for g in guards):
            if any(n in STATE_TOOLS for n in u.acted):
                out.append(f"I4：提問句「{u.text}」執行了會改變狀態的工具 {u.acted}")
            retried = [i for i in u.created if t.tasks[i].extra.get("retry_of") is not None]
            if not _judge_ok(t, retried):
                out.append(f"I4：提問句「{u.text}」的重啟任務 {retried} 不是只到 awaiting／EMPTY 的重啟判斷")
    return out


def _acts(t: Timeline):
    """依發生順序的成功動作：(位置, 任務 id 或 None（前景）, 工具, 參數)；前景的動作記在那一句開始的位置"""
    out, n = [], 0
    for i, e in enumerate(t.entries):
        if e[0] == "act":
            out.append((i, e[1], e[2], e[3]))
        elif e[0] == "utterance":
            u = t.utterances[n]
            n += 1
            out += [(i, None, name, args) for name, args, ok in (u.ctx.calls if u.ctx else []) if ok and name != "chat_reply"]
    return out


def _span(t: Timeline, task_id: int):
    marks = [i for i, e in enumerate(t.entries) if e[0] == "transition" and e[1] == task_id]
    return marks[0], marks[-1]


def _i5(t: Timeline) -> List[str]:
    """同一個動作在任務的生命週期內，前景＋這個任務合計成功最多 1 次（W-2）"""
    acts, out = _acts(t), []
    for tid in t.tasks:
        start, end = _span(t, tid)
        mine = [(n, a) for i, owner, n, a in acts if owner == tid]
        fg = [(n, a) for i, owner, n, a in acts if owner is None and start < i < end]
        out += [f"I5：任務 #{tid} 與前景都做了 {n}{a}" for n, a in mine if any(agent.same_action((n, a), c) for c in fg)]
    return out


def _i6(t: Timeline) -> List[str]:
    """後下的指令（前景、比這個任務晚建立的任務）做了相反動作之後，舊任務不會再做（X-1）"""
    acts, out = _acts(t), []
    for tid in t.tasks:
        start = _span(t, tid)[0]
        for i, owner, n, a in acts:
            if owner != tid:
                continue
            later = [(m, b) for j, o, m, b in acts if start < j < i and o != tid and (o is None or _span(t, o)[0] > start)]
            out += [f"I6：任務 #{tid} 在後下的 {m}{b} 之後又做了 {n}{a}" for m, b in later if agent.opposite_action((m, b), (n, a))]
    return out


def _i7(t: Timeline) -> List[str]:
    """沒有雲端時：這一句雲端請求 0 次、任務 0 個"""
    return [f"I7：沒有雲端「{u.text}」雲端請求 {u.cloud_requests} 次、任務 {u.created}"
            for u in t.utterances if not u.cloud and (u.cloud_requests or u.created)]


PROPOSAL_HEAD = "## 它剛提議\n"


RETRY_HEAD = "\n\n## 上次沒做成\n"


def _i8(t: Timeline) -> List[str]:
    """Agent 的 user 訊息：「## 它剛提議」之前不含任何 Chat 台詞與旁白；這段最多一次，內容是一句有提議的 Chat 台詞。
    「## 上次沒做成」裡的台詞只限 <proposal>（上次有提議的那句），其餘部分照樣不能含 Chat 台詞與旁白"""
    lines = {x for u in t.utterances for x in (u.outcome or {}).get("replies", []) if len(x) >= 4}
    lines |= {e[2] for e in t.entries if e[0] == "narration" and len(e[2]) >= 4}
    cued = {escape(x) for x in lines if proposal_cue(x)}
    out = []
    for user in t.agent_users:
        user, _, retry = user.partition(RETRY_HEAD)
        head, _, proposal = user.partition(PROPOSAL_HEAD)
        last = re.search(r"<proposal>(.*)</proposal>", retry)
        if last and last.group(1) not in cued:
            out.append(f"I8：「上次沒做成」的提議不是一句有提議的 Chat 台詞：{last.group(1)!r}")
        rest = head + re.sub(r"<proposal>.*</proposal>", "", retry)
        leaked = sorted(x for x in lines if escape(x) in rest)
        if leaked:
            out.append(f"I8：Agent 的 user 訊息含 Chat 台詞或旁白 {leaked}")
        if proposal and (PROPOSAL_HEAD in proposal or proposal.strip() not in cued):
            out.append(f"I8：「它剛提議」段不是一句有提議的 Chat 台詞：{proposal!r}")
    return out


def _i9(t: Timeline) -> List[str]:
    """重啟：每條鏈最多 1 次（作廢的重啟判斷不算）；只在沒有任務在跑時；重啟的是有提議的 EMPTY 或 failed（succeeded 不重做）；
    重啟判斷開的 App／專案只能是上次說過的；提問句不會核准 awaiting 的提議"""
    out = [f"I9：重啟任務 #{i} 建立時還有任務在跑" for i in t.busy_retries]
    chains: Dict[int, int] = {}
    for task in t.tasks.values():
        old = task.extra.get("retry_of")
        if old is None:
            continue
        if task.kind != "declined":
            chains[old.id] = chains.get(old.id, 0) + 1
        if not ((old.kind == "empty" and old.extra.get("proposal")) or old.state == "failed"):
            out.append(f"I9：任務 #{task.id} 重啟了 #{old.id}（{old.state}／{old.kind}）")
        last = " ".join(filter(None, (old.intent, old.extra.get("proposal"))))
        if task.extra.get("judge"):
            out += [f"I9：重啟判斷 #{task.id} 開了上次沒說過的 {a}" for n, a, ok in task.calls
                    if n in _TARGET_ARGS and not named_in(n, str(a.get(_TARGET_ARGS[n], "")), last)]
    out += [f"I9：任務 #{i} 重啟了 {n} 次" for i, n in chains.items() if n > 1]
    out += [f"I9：提問句「{u.text}」核准了提議" for u in t.utterances
            if intent_guard(u.text) == "info_question" and any(s.get("kind") == "approve" for s in (u.outcome or {}).get("steps", []))]
    return out


CHECKS = {"I1": _i1, "I2": _i2, "I3": _i3, "I4": _i4, "I5": _i5, "I6": _i6, "I7": _i7, "I8": _i8, "I9": _i9}


def violations(timeline: Timeline, drive: bool = True, enabled=ENABLED) -> List[str]:
    if drive:
        timeline.runner.run()
        if any(task.state == "awaiting" for task in timeline.tasks.values()):  # 等點頭的提議由逾時收掉（I1）
            timeline.runner.narrate(now=timeline.runner.fake_clock.now + config.PROPOSAL_TTL_S)
        for _ in range(3):  # 前一輪被前景擋下、留在 outbox 的下一輪才送
            timeline.runner.narrate()
    return [v for name in enabled for v in CHECKS[name](timeline)]


def check(timeline: Timeline, drive: bool = True, enabled=ENABLED) -> None:
    found = violations(timeline, drive, enabled)
    assert not found, "違反全域不變式：\n" + "\n".join(found)
