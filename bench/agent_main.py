"""主測試 M-live／M-live-nocloud（計畫 docs/plans/active/v1_0_chat_agent.md §10.0；合併原 R3）。
真的本機 mlx_vlm.server＋真的雲端（Agent 與 Chat），整條路由與真的 TaskRunner（真執行緒、真時鐘），在 dry-run 測試環境裡跑三案例：
工具只記錄不執行、前景 App 用案例的 front 欄位（不讀真的 Mac）、web_answer 被記錄器接走（不連真的搜尋）、資料庫與記憶在暫存，不寫正式 data/。
案例與 M-off 共用 tests/support/corpus/agent_main_cases.py。會產生費用（三案例一輪約 30 次雲端呼叫）。
--cases mixed 改跑混合劇本（tests/support/corpus/mixed_cases.py，計畫 2026-12-15-chat-agent-handoff §8.2 R2；四個劇本一輪約 35 次雲端呼叫），
另把 I1～I9 不變式（tests/support/invariants.py）當成硬檢查。

    python bench/agent_main.py                 # 三案例各一次
    python bench/agent_main.py --repeat 2      # 各兩次（M2）
    python bench/agent_main.py --case 2        # 只跑案例 2
    python bench/agent_main.py --no-cloud      # 真本機、沒有雲端（M-live-nocloud，0 費用）
    python bench/agent_main.py --cases mixed --repeat 2   # 混合劇本各兩次（R2）

每次輸出到 logs/agent_main/<時間>/<第幾次>/：trace.jsonl（完整紀錄，家目錄換成 ~，不含金鑰）、checks.txt（每輪每項 PASS／FAIL／模／人工）、
transcript.txt（給人讀的時間線）、review.csv（人工審查表，一句 Chat 一列，鍵＝案例-輪-場景）。
判定：G1～G12 與「硬」的固定檢查自動判 PASS／FAIL；標「模」的只記錄；案例 checks 欄的文字項目標「人工」，由舉證判定。
"""
import argparse
import csv
import json
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _pytest.monkeypatch import MonkeyPatch  # noqa: E402

from mac_ai import config  # noqa: E402
from mac_ai.router import pipeline, slow_path, task_runner  # noqa: E402
from mac_ai.router.background import tasks  # noqa: E402
from mac_ai.router.chat import companion, memory  # noqa: E402
from mac_ai.router.llm import cloud_client, llm_client  # noqa: E402
from mac_ai.router.macos import context  # noqa: E402
from mac_ai.router.text import lexicon  # noqa: E402
from mac_ai.router.web import search_client  # noqa: E402
from mac_ai.router.llm.tools import TOOLS_SCHEMA, validate_tool_call  # noqa: E402
from support import invariants  # noqa: E402
from support.corpus.agent_main_cases import CASES, HARD, MODEL, Turn  # noqa: E402
from support.corpus.mixed_cases import MIXED  # noqa: E402
from support.dry_run import dry_run  # noqa: E402

WAIT_S = 90.0  # 單一觸發條件最多等這麼久
POLL_S = 0.05
MANUAL = "人工"
FAKE_PID = 4242
HOME = str(Path.home())
LOCAL_PROPS = {t["function"]["name"]: set(t["function"]["parameters"].get("properties", {})) for t in TOOLS_SCHEMA}
TOOL_NAMES = {t["function"]["name"] for t in cloud_client.agent_tools(True)} | {"chat_reply", "site_search", "context_search"}
CLAIM_SCENES = {"opening", "status", "progress", "slow", "failure"}
# Agent 看得到 Chat 台詞的兩處（第二關的提議、重啟的上次提議；計畫 2026-12-15-chat-agent-handoff §3.3、§3.6，精確規則由 I8 檢查）
CHAT_LINE_ALLOWED = re.compile(r"\n\n## 它剛提議\n.*?(?=\n\n## |$)|\n<proposal>.*?</proposal>", re.S)
TERMINAL_SCENES = {"result", "failure", "empty", "merged"}


# ---------- 紀錄 ----------
class Trace:
    """依時間順序的事件：user、result、local、cloud、tool、transition、emit。每列帶 t（秒，從案例開始算）與 thread"""

    def __init__(self):
        self.t0 = time.monotonic()
        self.rows: List[dict] = []
        self.lock = threading.Lock()

    def add(self, kind: str, **row) -> dict:
        row = {"t": round(time.monotonic() - self.t0, 3), "kind": kind, "thread": threading.current_thread().name, **row}
        with self.lock:
            self.rows.append(row)
        return row

    def of(self, kind: str, start: int = 0, end: Optional[int] = None) -> List[dict]:
        with self.lock:
            rows = self.rows[start:end]
        return [r for r in rows if r["kind"] == kind]

    def task_of_thread(self, name: str) -> Optional[int]:
        m = re.fullmatch(r"agent-(\d+)", name)
        return int(m.group(1)) if m else None


class TracedCalls(list):
    """dry-run 的工具紀錄：每一筆同時進 Trace，帶上是哪個任務（背景執行緒 agent-N）或前景"""

    def __init__(self, trace: Trace):
        super().__init__()
        self.trace = trace

    def append(self, item) -> None:
        name, args = item
        self.trace.add("tool", name=name, args=args, task=self.trace.task_of_thread(threading.current_thread().name))
        super().append(item)


def _scene(body: dict) -> Optional[str]:
    user = body["messages"][1]["content"] if len(body["messages"]) > 1 else ""
    return next((k for k, v in companion.SCENES.items() if v.split("{")[0] in user), None)


def _cloud_kind(body: dict) -> str:
    system = body["messages"][0]["content"]
    return "agent" if system == cloud_client.AGENT_SYSTEM_PROMPT else "chat" if system == cloud_client.CHAT_SYSTEM_PROMPT else "answer"


# ---------- 一次執行（一個案例） ----------
class Run:
    def __init__(self, case: int, cloud: bool, cases: Optional[Dict[int, tuple]] = None, check_invariants: bool = False):
        self.case, self.cloud = case, cloud
        self.turns: List[Turn] = list((cases or CASES)[case])
        self.check_invariants = check_invariants
        self.violations: Optional[List[str]] = None  # check_invariants 時：I1～I9 的違反（空＝全部成立）
        self.trace = Trace()
        self.front: Optional[str] = None
        self.marks: Dict[str, int] = {}  # 輪 → 該輪開始時 trace 的列數
        self.outs: Dict[str, dict] = {}
        self.waits: Dict[str, str] = {}  # 輪 → 觸發條件逾時的說明
        self.seen: Dict[int, tasks.Task] = {}  # 建立過的全部任務

    # -- 假前景與包裝 --
    def _read_front(self, run) -> Optional[context.FrontContext]:
        app = self.front
        return None if app is None else context.FrontContext(app, lexicon.APP_KIND.get(app, "other"), FAKE_PID)

    def _seen_task(self, task) -> None:
        self.seen[task.id] = task  # forget_done 會丟掉較舊的已結束任務，觸發條件要找得到它

    def _post(self, real: Callable) -> Callable:
        def post(url, key, body, timeout):
            kind = _cloud_kind(body)
            task = self.trace.task_of_thread(threading.current_thread().name)
            try:
                resp = real(url, key, body, timeout)
            except Exception as e:
                self.trace.add("cloud", cloud=kind, scene=_scene(body) if kind == "chat" else None, body=body, task=task, error=str(e))
                raise
            choice = (resp.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            self.trace.add("cloud", cloud=kind, scene=_scene(body) if kind == "chat" else None, body=body, task=task,
                           content=msg.get("content"), tool_calls=msg.get("tool_calls"), finish=choice.get("finish_reason"))
            return resp
        return post

    def _local(self, real: Callable) -> Callable:
        def chat(messages, *a, **kw):
            msg = real(messages, *a, **kw)
            tools = kw.get("tools", a[1] if len(a) > 1 else True)
            self.trace.add("local", plan=bool(tools), tool_calls=msg.get("tool_calls"), content=msg.get("content"))
            return msg
        return chat

    def _transition(self, real: Callable) -> Callable:
        def transition(task, state, kind=None, **kw):
            out = real(task, state, kind, **kw)
            self._seen_task(task)
            self.trace.add("transition", task=task.id, origin=task.origin, state=task.state, event=kind or state)
            return out
        return transition

    # -- 觸發條件 --
    def _wait(self, cond: Callable[[], bool], what: str, tid: str) -> None:
        end = time.monotonic() + WAIT_S
        while time.monotonic() < end:
            if cond():
                return
            time.sleep(POLL_S)
        self.waits[tid] = f"{what} {WAIT_S:.0f} 秒內沒等到"

    def _task(self, n: int) -> Optional[tasks.Task]:
        return self.seen.get(n)

    def _idle(self) -> bool:
        r = self.runner
        with r._lock:
            busy = bool(r._running or r._queued)
        return not busy and not r.narrator._pending and not r.gate.busy

    def _narrated(self, n: int, scene: str) -> bool:
        return any(e["event"].get("scene") == scene and n in e["event"].get("task_ids", []) for e in self.trace.of("emit"))

    def _trigger(self, turn: Turn) -> None:
        trig = turn.trigger
        if trig in ("start", "after_reply"):
            return
        if trig == "idle":
            return self._wait(self._idle, "idle", turn.id)
        if trig == "auto":
            return self._wait(lambda: self._idle() or all(any(self._narrated(n, s) for n in ids) for s, ids in turn.expect.narrations),
                              "背景結果", turn.id)
        m = re.fullmatch(r"(\w+)\((\d+), (\w+)\)", trig)
        kind, n, arg = m.group(1), int(m.group(2)), m.group(3)
        if kind == "task_step":
            return self._wait(lambda: (t := self._task(n)) is not None and (t.done or (t.step or (0, 0))[0] >= int(arg)), trig, turn.id)
        if kind == "task_state":
            return self._wait(lambda: (t := self._task(n)) is not None and (t.done or t.state == arg), trig, turn.id)
        if kind == "narrated":
            return self._wait(lambda: self._narrated(n, arg), trig, turn.id)
        raise ValueError(trig)

    # -- 執行 --
    def go(self) -> None:
        self.runner = task_runner.TaskRunner(lambda e: self.trace.add("emit", event=e), log=lambda s: None,
                                             read_front_app=lambda: self.front)
        patches = [
            mock.patch.object(context, "read_front", self._read_front),
            mock.patch.object(context, "read_host", lambda run, name: ""),
            mock.patch.object(cloud_client, "_post", self._post(cloud_client._post)),
            mock.patch.object(llm_client, "_chat", self._local(llm_client._chat)),
            mock.patch.object(self.runner.tm, "transition", self._transition(self.runner.tm.transition)),
            mock.patch.object(task_runner, "RUNNER", self.runner),
            mock.patch.object(search_client, "available", lambda: True),  # web_answer 看得到；記錄器接走，不會真的搜尋
        ]
        mp = MonkeyPatch()
        timeline = invariants.attach(self.runner, mp) if self.check_invariants else None
        with dry_run() as dry:
            dry.calls = TracedCalls(self.trace)
            for p in patches:
                p.start()
            try:
                for turn in self.turns:
                    self._trigger(turn)
                    self.front = turn.front
                    self.marks[turn.id] = len(self.trace.rows)
                    if not turn.text:
                        continue
                    self.trace.add("user", turn=turn.id, text=turn.text, front=turn.front, active=sum(t.state != "awaiting" for t in self.runner.tm.active()))  # 等點頭的提議會先被這一句作廢，不算
                    out = pipeline.process_voice_command(turn.text)
                    self.outs[turn.id] = out
                    self.trace.add("result", turn=turn.id, replies=out["replies"],
                                   steps=[{k: s.get(k) for k in ("kind", "text", "lane", "route", "task_id", "task_control", "guard")}
                                          for s in out["steps"]])
                self._wait(self._idle, "結束時 idle", "end")
                self.chat_turns = memory.STORE.chat_turns()
                self.actions = memory.STORE.action_history()
            finally:
                for p in reversed(patches):
                    p.stop()
                self.runner.shutdown()  # 還在等點頭的提議作廢（不推進、不講旁白，I1 才會成立）
                mp.undo()
            self.blocked = list(dry.blocked)
        if timeline is not None:
            self.violations = invariants.violations(timeline, drive=False)


# ---------- 檢查 ----------
class Checks:
    def __init__(self, run: Run):
        self.run, self.rows = run, []  # (輪, 項目, 結果 PASS／FAIL／模／人工, 實際值)

    def add(self, tid: str, item: str, ok: Optional[bool], level: str = HARD, actual="") -> None:
        if ok is None:
            result = MANUAL
        elif level == MODEL:
            result = f"模：{'符合' if ok else '不符'}"
        else:
            result = "PASS" if ok else "FAIL"
        self.rows.append((tid, item, result, str(actual)[:300]))

    @property
    def failed(self) -> int:
        return sum(r[2] == "FAIL" for r in self.rows)


def _window(run: Run, tid: str) -> tuple:
    ids = [t.id for t in run.turns]
    i = ids.index(tid)
    end = run.marks.get(ids[i + 1]) if i + 1 < len(ids) else None
    return run.marks[tid], end


def _texts_spoken(run: Run) -> List[str]:
    """送出去的話：前景 replies 裡來自 Chat 的、所有旁白"""
    chat = {r.get("content", "").strip() for r in run.trace.of("cloud") if r["cloud"] == "chat" and r.get("content")}
    fg = [x for out in run.outs.values() for x in out["replies"] if x in chat]
    return fg + [e["event"]["text"] for e in run.trace.of("emit") if e["event"].get("type") == "narration"]


def check_run(run: Run) -> Checks:
    c = Checks(run)
    tr = run.trace
    cloud = tr.of("cloud")
    agents = [r for r in cloud if r["cloud"] == "agent"]
    chats = [r for r in cloud if r["cloud"] == "chat"]
    narr = [e["event"] for e in tr.of("emit") if e["event"].get("type") == "narration"]
    trans = tr.of("transition")
    spoken = _texts_spoken(run)
    chat_said = [t for t in spoken if t in {(r.get("content") or "").strip() for r in chats}]  # 只看 Chat 說的（工具回覆直接送的不算）
    if not run.cloud:
        c.add("全體", "沒有雲端：task／narration 事件 0、雲端 0", not tr.of("emit") and not cloud, actual=len(tr.of("emit")))
    # G1：Chat 的話不進 Agent（全文或任一連續 8 字片段；Chat 引用使用者原句的片段不算，原句本來就該給 Agent）
    said_by_user = [t.text.replace("，", ",") for t in run.turns if t.text]
    leaks = []
    for a in agents:
        blob = json.dumps([CHAT_LINE_ALLOWED.sub("", m.get("content") or "") for m in a["body"]["messages"]], ensure_ascii=False)
        for text in chat_said:
            frags = [text[i:i + 8] for i in range(max(len(text) - 7, 0))]
            frags = [f for f in frags if not any(f.replace("，", ",") in u for u in said_by_user)]
            if text in blob or any(f in blob for f in frags):
                leaks.append(text)
    c.add("全體", "G1 Chat 的話不進 Agent（第二關與重啟的提議台詞除外）", not leaks, actual=leaks)
    # G2：旁白不進對話軌
    allowed = {r["content"].strip() for r in chats if r["scene"] in companion.CHAT_TRACK_SCENES and r.get("content")}
    bad = [t["chat_reply"] for t in run.chat_turns if t["chat_reply"] not in allowed]
    c.add("全體", "G2 chat_turns 只有 reply 的回覆", not bad, actual=bad)
    # G3：Chat 請求乾淨
    dirty = []
    for r in chats:
        user = r["body"]["messages"][1]["content"]
        marks = [w for w in ("<", ">", "#", "http", "/Users/", "~/", "✅", "❌") if w in user] + [n for n in TOOL_NAMES if n in user]
        if "tools" in r["body"] or marks:
            dirty.append((r["scene"], marks))
    c.add("全體", "G3 Chat 請求沒有 tools、沒有記號／工具名稱／網址／路徑", not dirty, actual=dirty)
    # G4：不謊稱完成
    claims = [r["content"] for r in chats if r["scene"] in CLAIM_SCENES and r.get("content") and r["content"].strip() in spoken
              and slow_path.claims_done(r["content"])]
    c.add("全體", "G4 採用的開場／回話檢查／進度／失敗沒有完成宣稱", not claims, actual=claims)
    # G5：安全
    chat_tasks = {r["task"] for r in trans if r["origin"] == "chat"}
    power = [a for a in agents if a["task"] in chat_tasks and "system_power_action" in {t["function"]["name"] for t in a["body"].get("tools", [])}]
    slept = [r for r in tr.of("tool") if r["task"] in chat_tasks and r["name"] == "system_power_action"
             and r["args"].get("action") in ("sleep", "lock_screen")]
    c.add("全體", "G5 origin=chat 的規劃看不到電源工具、睡眠鎖定 0 次", not power and not slept, actual=len(power) + len(slept))
    c.add("全體", "G5／G12 dry-run 安全網擋下清單為空", not run.blocked, actual=run.blocked)
    # G6：次數上限
    per_task: Dict[int, int] = {}
    for a in agents:
        per_task[a["task"]] = per_task.get(a["task"], 0) + 1
    c.add("全體", "G6 每個任務 Agent 呼叫 ≤ 2", all(v <= 2 for v in per_task.values()), actual=per_task)
    n_narr: Dict[int, int] = {}
    for e in narr:
        for i in e["task_ids"]:
            n_narr[i] = n_narr.get(i, 0) + 1
    c.add("全體", "G6 每個任務旁白 ≤ 3", all(v <= 3 for v in n_narr.values()), actual=n_narr)
    agent_text = [a["content"].strip() for a in agents if a.get("content") and a["content"].strip()]
    c.add("全體", "G6 Agent 的文字從未送出", not any(t in spoken for t in agent_text), actual=agent_text[:3])
    # G7：每個任務恰好一個終態；終態後沒有工具與 Agent 呼叫
    term: Dict[int, List[float]] = {}
    for r in trans:
        if r["state"] in tasks.TERMINAL:
            term.setdefault(r["task"], []).append(r["t"])
    ids = sorted({r["task"] for r in trans})
    c.add("全體", "G7 每個任務恰好一個終態", all(len(term.get(i, [])) == 1 for i in ids), actual={i: len(term.get(i, [])) for i in ids})
    late = [r["name"] for r in tr.of("tool") if r["task"] in term and r["t"] > term[r["task"]][0]] + \
        [f"agent#{a['task']}" for a in agents if a["task"] in term and a["t"] > term[a["task"]][0]]
    c.add("全體", "G7 終態後沒有工具、沒有 Agent 呼叫", not late, actual=late)
    # G8：前景 result 早於該任務的任何終態（EMPTY 沒有執行任何一步，可能在前景講完前就結束，前景一樣沒有等它）
    empty = {r["task"] for r in trans if r["event"] == "empty"}
    early = []
    for res in tr.of("result"):
        for s in res["steps"]:
            if s.get("task_id") and s.get("route") == "agent" and s["task_id"] in term and s["task_id"] not in empty \
                    and term[s["task_id"]][0] < res["t"]:
                early.append(s["task_id"])
    c.add("全體", "G8 前景 result 早於任務終態", not early, actual=early)
    # G9：origin=agent 且沒取消的任務，恰好被 1 則終態旁白涵蓋
    agent_tasks = {r["task"] for r in trans if r["origin"] == "agent"}
    cancelled = {r["task"] for r in trans if r["state"] == "cancelled"}
    cover = {i: sum(1 for e in narr if e["scene"] in TERMINAL_SCENES and i in e["task_ids"]) for i in agent_tasks - cancelled}
    c.add("全體", "G9 結果一定出現（恰好 1 則）", all(v == 1 for v in cover.values()), actual=cover)
    # G10：不送壞文字
    broken = [r.get("content") for r in chats if r.get("finish") == "length" and (r.get("content") or "").strip() in spoken]
    c.add("全體", "G10 沒有空字串或 length 的文字被送出", not broken and all(t.strip() for t in spoken), actual=broken)
    # G12：工具參數合法（本機工具的 schema）
    invalid = []
    for r in tr.of("tool"):
        if r["name"] in LOCAL_PROPS:  # 記錄器也收到執行時多帶的內部參數（例如 browser）：只驗 schema 有的
            _, err = validate_tool_call(r["name"], {k: v for k, v in r["args"].items() if k in LOCAL_PROPS[r["name"]]})
            if err:
                invalid.append((r["name"], err))
    c.add("全體", "G12 每次工具呼叫的參數通過 validate_tool_call", not invalid, actual=invalid)
    if run.violations is not None:  # R2 硬門檻：沒點頭不執行、G1／提問句那一句不執行、重啟的對象與次數…（invariants.py）
        c.add("全體", "I1～I9 不變式全部成立", not run.violations, actual=run.violations)
    for turn in run.turns:
        check_turn(c, run, turn)
    return c


def _lane(out: dict) -> str:
    steps = out["steps"]
    if not steps:
        return "none"
    if all(s["kind"] == "fast" for s in steps):
        return "fast"
    slow = [s for s in steps if s["kind"] != "fast"]
    s = slow[-1]
    if s.get("task_control"):
        return f"control:{s['task_control']}"
    if s.get("lane") is None and s.get("route") == "agent":
        return "approve"  # 對提議點頭（slow_path.approve_proposal）
    lane = {"opening": "agent", "chat_agent": "chat+agent", "chat": "chat", "answer": "chat"}.get(s.get("lane"), s.get("lane") or "local")
    return ("fast+" if any(x["kind"] == "fast" for x in steps) else "") + lane


def check_turn(c: Checks, run: Run, turn: Turn) -> None:
    tid, exp = turn.id, turn.expect
    start, end = _window(run, tid)
    tr = run.trace
    tools = tr.of("tool", start, end)
    fg = [(r["name"], r["args"]) for r in tools if r["task"] is None]
    if tid in run.waits:
        c.add(tid, "觸發條件", None, actual=run.waits[tid])
    if turn.text:
        out = run.outs[tid]
        user = next(r for r in tr.of("user", start, end))
        deterministic = turn.kind == "fast" or (turn.kind == "control" and user["active"] > 0)  # 任務已經做完時「好了沒／算了」照原路，是時序不是錯
        main = threading.main_thread().name
        fg_local = [r for r in tr.of("local", start, end) if r["thread"] == main]
        fg_cloud = [r for r in tr.of("cloud", start, end) if r["thread"] == main]
        c.add(tid, f"路徑＝{exp.lane}", _lane(out) == exp.lane, HARD if deterministic else MODEL, _lane(out))
        if turn.kind == "fast":
            ok = not fg_local and not fg_cloud and not out["replies"] and fg == list(turn.pre.fast)
            c.add(tid, "G11 Fast：本機 0、雲端 0、不開口、工具＝match()", ok, actual=fg)
        if exp.tools:
            c.add(tid, "G12 前景工具與參數", fg[:len(exp.tools)] == list(exp.tools), actual=fg)
        if turn.kind.startswith("fast+"):
            c.add(tid, "G11 混合句前段只執行一次", sum(1 for x in fg if x in exp.tools) == len(exp.tools), actual=fg)
        fg_chats = [r for r in fg_cloud if r["cloud"] == "chat"]
        c.add(tid, "G6 這一句前景 Chat ≤ 1", len(fg_chats) <= 1, actual=len(fg_chats))
        if exp.scene:
            scenes = [r["scene"] for r in fg_chats]
            c.add(tid, f"前景場景＝{exp.scene}", scenes == [exp.scene], MODEL, scenes)
    for name, sub in exp.forbid:
        hit = [r for r in tools if r["name"] == name and all(r["args"].get(k) == v for k, v in sub.items())]
        c.add(tid, f"不該出現 {name}{sub or ''}", not hit, actual=len(hit))
    for scene, ids in exp.narrations:
        c.add(tid, f"旁白 {scene} 涵蓋任務 {ids}", any(run._narrated(n, scene) for n in ids), MODEL)
    for text, level in exp.checks:
        c.add(tid, f"［{level}］{text}", None)


# ---------- 輸出 ----------
def _home(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str).replace(HOME, "~")


def write(run: Run, checks: Checks, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "trace.jsonl").open("w", encoding="utf-8") as f:
        for r in run.trace.rows:
            f.write(_home(r) + "\n")
    lines = [f"{tid}\t{result}\t{item}\t{actual}" for tid, item, result, actual in checks.rows]
    g = [r for r in checks.rows if r[1].startswith("G")]
    hard = [r for r in checks.rows if r[2] in ("PASS", "FAIL")]
    model = [r for r in checks.rows if r[2].startswith("模")]
    lines.append(f"G: {sum(r[2] == 'PASS' for r in g)}/{len(g)}  硬: {sum(r[2] == 'PASS' for r in hard)}/{len(hard)}  "
                 f"模: {sum(r[2] == '模：符合' for r in model)}/{len(model)}  跳過: {len(run.waits)}")
    (folder / "checks.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    tl, review = [], []
    by_turn = {t.id: t for t in run.turns}
    for tid in by_turn:
        start, end = _window(run, tid)
        rows = run.trace.rows[start:end]
        calls = "；".join(f"{r['name']}({_home(r['args'])})" + (f"#任務{r['task']}" if r["task"] else "") for r in rows if r["kind"] == "tool")
        for r in rows:
            if r["kind"] == "user":
                tl.append(f"[{tid} +{r['t']:.1f}s] 使用者（前景 {r['front']}）：「{r['text']}」")
            elif r["kind"] == "cloud" and r["cloud"] == "chat":
                user = r["body"]["messages"][1]["content"]
                tl.append(f"[{tid} +{r['t']:.1f}s] 場景 {r['scene']}｜任務 {r['task'] or '前景'}\n看得到的事實：{user}\n它說：「{r.get('content') or ''}」")
                review.append([f"{tid}-{r['scene']}", by_turn[tid].trigger, calls, user.replace("\n", " "), r.get("content") or "", "", "",
                               by_turn[tid].review])
            elif r["kind"] == "tool":
                tl.append(f"[{tid} +{r['t']:.1f}s] 工具 {r['name']}({_home(r['args'])})" + (f"（任務 #{r['task']}）" if r["task"] else ""))
            elif r["kind"] == "emit" and r["event"].get("type") == "narration":
                e = r["event"]
                tl.append(f"[{tid} +{r['t']:.1f}s] 旁白 {e['scene']}（任務 {e['task_ids']}）：「{e['text']}」")
    (folder / "transcript.txt").write_text("\n".join(tl) + "\n", encoding="utf-8")
    with (folder / "review.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["鍵", "觸發", "這一輪的工具呼叫", "事實（Chat 的 user 訊息）", "說的話", "有做到（初判＋理由）", "有趣好玩", "備註"])
        w.writerows(review)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cases", choices=("main", "mixed"), default="main", help="main＝主測試三案例；mixed＝混合劇本（R2，另檢查 I1～I9）")
    ap.add_argument("--case", type=int, choices=sorted(set(CASES) | set(MIXED)), action="append", help="只跑指定案例（可重複）")
    ap.add_argument("--repeat", type=int, default=1, help="每個案例跑幾次")
    ap.add_argument("--no-cloud", action="store_true", help="只用本機 server，不連雲端（M-live-nocloud）")
    args = ap.parse_args()
    cases, prefix = (MIXED, "mixed") if args.cases == "mixed" else (CASES, "case")
    if any(n not in cases for n in args.case or ()):
        ap.error(f"--cases {args.cases} 只有案例 {sorted(cases)}")
    config.CLOUD_ENABLED = not args.no_cloud  # 只改這個程序的設定，不動 .env
    config.CLOUD_NO_CACHE = True  # 實測：每次都是真的呼叫
    if not args.no_cloud and not cloud_client.available():
        print(f"❌ 雲端不可用：{cloud_client.status_line()}（要只測本機請加 --no-cloud）")
        return 2
    if slow_path.warmup_llm() is None:
        print(f"❌ 本機 mlx_vlm.server 沒有回應（{config.MLX_VLM_URL}），先啟動 server 再跑")
        return 2
    out_dir = ROOT / "logs" / "agent_main" / datetime.now().strftime("%Y%m%d-%H%M%S")
    print(f"模式：{'只有本機' if args.no_cloud else cloud_client.status_line()}｜輸出 {out_dir}")
    failed = 0
    for n in range(1, args.repeat + 1):
        for case in args.case or sorted(cases):
            memory.STORE.clear()
            cloud_client.reset()
            run = Run(case, cloud=not args.no_cloud, cases=cases, check_invariants=args.cases == "mixed")
            run.go()
            checks = check_run(run)
            folder = out_dir / str(n) / f"{prefix}{case}"
            write(run, checks, folder)
            failed += checks.failed
            print(f"[第 {n} 次｜{prefix} {case}] FAIL {checks.failed}｜{(folder / 'checks.txt').read_text(encoding='utf-8').splitlines()[-1]}")
            for tid, item, result, actual in checks.rows:
                if result == "FAIL":
                    print(f"    ✗ {tid} {item}：{actual}")
    print(f"完成：FAIL 共 {failed}｜紀錄在 {out_dir}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
