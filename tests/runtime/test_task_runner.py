"""TaskRunner 的執行緒與資源（計畫 docs/plans/active/v1_0_chat_agent.md §3.3、§10.2 C1～C6）：真的執行緒，假的規劃、假工具。
另外用 ManualRunner（不起執行緒）驗 Hook 接線：視窗漂移否決、排隊、旁白讓位。"""
import threading
import time

import pytest

import mac_ai.router as r
from mac_ai.router import task_runner
from mac_ai.router.background import agent
from mac_ai.router.chat import memory
from mac_ai.router.task_runner import TaskRunner
from support.tasks import ManualRunner


def wait_until(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.005)
    return False


def plan_of(*calls, gate=None):
    """第一次規劃回 calls（gate：先等這個 Event，模擬雲端回應慢）；重新規劃回空"""
    def plan(info, replan):
        if gate is not None:
            gate.wait(5)
        return agent.Plan(list(calls) if replan is None else [], "tool_calls", 10)
    return plan


def passthrough(info, calls):
    return agent.Preflight(list(calls), {})


class Tools:
    """假的 execute：記下 (任務原句, 工具, 開始時間, 結束時間)；hold：這個工具執行時先等 Event"""

    def __init__(self, hold=None, delay=0.0):
        self.hold, self.delay = hold or {}, delay
        self.log, self._lock = [], threading.Lock()

    def __call__(self, ctx, name, args):
        t0 = time.monotonic()
        if name in self.hold:
            self.hold[name].wait(5)
        time.sleep(self.delay)
        with self._lock:
            self.log.append((ctx.utterance, name, t0, time.monotonic()))
        return True, "✅"


def runner(tools, plan, events=None, **kw):
    return TaskRunner(emit=(events.append if events is not None else None), plan=plan, preflight=passthrough, execute=tools,
                      fallback=lambda info: [], speak=kw.pop("speak", lambda scene, ts, **k: f"{scene}:{ts[0].intent}"),
                      read_front_app=kw.pop("read_front_app", lambda: None), log=lambda s: None, **kw)


@pytest.fixture
def cleanup():
    made = []
    yield made.append
    for x in made:
        x.shutdown(timeout=1)


APP = ("control_mac_app", {"app_name": "Calculator", "action": "open"})
WEB = ("web_search_or_open_url", {"query": "天氣"})


# ---------- C1：任務在跑時，Fast Path 照常 ----------
def test_c1_fast_path_is_not_blocked_by_a_running_task(cleanup, sh):
    r.process_voice_command("打開小算盤")  # 先載入整條管線（冷啟動不算進延遲）
    sh.clear()
    slow = threading.Event()
    run = runner(Tools(), plan_of(APP, gate=slow))
    cleanup(run)
    task = run.launch("幫我整理一下")
    t0 = time.perf_counter()
    with run.foreground():
        out = r.process_voice_command("打開小算盤")
    ms = (time.perf_counter() - t0) * 1000
    assert ms < 100, f"Fast Path 花了 {ms:.0f} ms"
    assert out["steps"][0]["kind"] == "fast" and ["open", "-a", "Calculator"] in sh
    assert not task.done  # 任務還卡在規劃
    slow.set()
    assert wait_until(lambda: task.done) and task.kind == "succeeded"


# ---------- C2：第 3 個任務排隊 ----------
def test_c2_third_task_is_queued_until_one_finishes(cleanup):
    gates = [threading.Event(), threading.Event()]
    tools, events = Tools(), []
    plans = iter([plan_of(APP, gate=gates[0]), plan_of(APP, gate=gates[1]), plan_of(APP)])
    run = runner(tools, lambda info, rp: info["plan"](info, rp), events)
    cleanup(run)
    t1, t2, t3 = (run.launch(f"任務{i}", plan=next(plans)) for i in (1, 2, 3))
    assert t3.state == "queued" and [e["state"] for e in events if e.get("task_id") == t3.id] == ["created", "queued"]
    assert not wait_until(lambda: t3.done, timeout=0.2)  # 前兩個都還沒好：第 3 個不開始
    gates[0].set()
    assert wait_until(lambda: t1.done and t3.done)
    assert t3.kind == "succeeded" and not t2.done
    gates[1].set()
    assert wait_until(lambda: t2.done)
    (start3,) = [t0 for u, _, t0, _ in tools.log if u == "任務3"]
    (end1,) = [t1_ for u, _, _, t1_ in tools.log if u == "任務1"]
    assert start3 >= end1


# ---------- C3：兩個任務都要 browser → 不同時執行 ----------
def test_c3_same_resource_never_runs_at_the_same_time(cleanup):
    tools = Tools(delay=0.15)
    run = runner(tools, plan_of(WEB))
    cleanup(run)
    a, b = run.launch("查A"), run.launch("查B")
    assert wait_until(lambda: a.done and b.done)
    (_, _, s1, e1), (_, _, s2, e2) = sorted(tools.log, key=lambda x: x[2])
    assert s2 >= e1, "兩個 browser 步驟重疊了"


def test_c3_different_resources_can_overlap(cleanup):
    tools = Tools(delay=0.15)
    run = runner(tools, lambda info, rp: plan_of(info["call"])(info, rp))
    cleanup(run)
    a, b = run.launch("開A", call=APP), run.launch("查B", call=WEB)
    assert wait_until(lambda: a.done and b.done)
    (_, _, s1, e1), (_, _, s2, e2) = sorted(tools.log, key=lambda x: x[2])
    assert s2 < e1  # apps 與 browser 不互斥


# ---------- C4：前景正在執行工具時，任務的下一步等前景 ----------
def test_c4_task_step_waits_for_the_foreground(cleanup):
    tools = Tools()
    run = runner(tools, plan_of(APP))
    cleanup(run)
    with run.foreground():
        task = run.launch("幫我開小算盤")
        assert not wait_until(lambda: tools.log, timeout=0.2)  # 規劃好了，但前景還在忙：不執行
        fg_end = time.monotonic()
    assert wait_until(lambda: task.done) and tools.log[0][2] >= fg_end


# ---------- C5：前景 Chat 與旁白同時要講 → 前景先、旁白後，兩則都送 ----------
def test_c5_foreground_speaks_first_then_narration(cleanup):
    events = []
    run = runner(Tools(), plan_of(), events)  # 空計畫：不用執行步驟（執行步驟本來就會等前景）就結束成 EMPTY
    cleanup(run)
    with run.foreground():
        task = run.launch("幫我開小算盤")
        assert wait_until(lambda: task.done)
        time.sleep(3 * task_runner.NARRATE_POLL_S)  # 旁白執行緒跑過幾輪，前景還沒講完
        events.append({"type": "result", "text": "前景的回話"})
    assert wait_until(lambda: any(e["type"] == "narration" for e in events))
    said = [e for e in events if e["type"] in ("result", "narration")]
    assert [e["type"] for e in said] == ["result", "narration"] and said[1]["text"] == "empty:幫我開小算盤"


# ---------- C6：關閉 → 全部 CANCELLED、執行緒在逾時內結束 ----------
def test_c6_shutdown_cancels_everything_within_the_timeout():
    stuck, hold = threading.Event(), threading.Event()
    tools = Tools(hold={"web_search_or_open_url": hold})
    run = runner(tools, lambda info, rp: info["plan"](info, rp))
    a = run.launch("卡在雲端", plan=plan_of(APP, gate=stuck))
    b = run.launch("卡在工具", plan=plan_of(WEB, WEB))
    c = run.launch("排隊中", plan=plan_of(APP))
    assert c.state == "queued" and wait_until(lambda: b.planned)  # b 卡在第一步的工具裡
    t0 = time.monotonic()
    run.shutdown(timeout=0.5)
    elapsed = time.monotonic() - t0
    hold.set()
    stuck.set()
    assert elapsed < 1.0
    assert [t.state for t in (a, b, c)] == ["cancelled"] * 3
    assert wait_until(lambda: not any(th.is_alive() for th in run._threads.values()))
    assert not run._narrate_thread.is_alive()


# ---------- S4：背景執行緒例外 → FAILED＋failure 旁白（計畫 2026-12-15-chat-agent-handoff §6.2） ----------
def test_s4_thread_exception_fails_the_task_and_narrates(cleanup):
    events = []

    def broken(ctx, name, args):
        raise RuntimeError("實作錯誤")
    run = runner(broken, plan_of(APP), events)
    cleanup(run)
    task = run.launch("幫我開小算盤")
    assert wait_until(lambda: task.done) and task.state == "failed"
    assert wait_until(lambda: any(e["type"] == "narration" for e in events))
    assert [e["scene"] for e in events if e["type"] == "narration"] == ["failure"]


# ---------- S-4：期限（真執行緒；計畫 2026-12-15-chat-agent-handoff） ----------
def test_deadline_fails_a_stuck_task_frees_its_slot_and_the_thread_ends_quietly(cleanup, monkeypatch):
    monkeypatch.setattr(task_runner.config, "AGENT_TASK_DEADLINE_S", 0.3)
    stuck, events, logs = threading.Event(), [], []
    tools = Tools()
    run = TaskRunner(emit=events.append, plan=lambda info, rp: info["plan"](info, rp), preflight=passthrough, execute=tools,
                     fallback=lambda info: [], speak=lambda scene, ts, **k: f"{scene}:{ts[0].intent}", read_front_app=lambda: None,
                     log=logs.append, max_concurrent=1)
    cleanup(run)
    a = run.launch("卡在雲端", plan=plan_of(APP, gate=stuck))
    b = run.launch("排隊中", plan=plan_of(WEB))
    assert b.state == "queued"
    assert wait_until(lambda: a.done) and a.state == "failed" and a.extra["fail_reason"] == "deadline"
    assert wait_until(lambda: b.done) and b.kind == "succeeded"  # 位置放掉了：排隊的接著做，不用等卡住的雲端回來
    assert wait_until(lambda: any(a.id in e["task_ids"] for e in events if e["type"] == "narration"))  # 失敗旁白（可能和 b 的結果合併）
    assert [e["scene"] for e in events if e["type"] == "narration" and a.id in e["task_ids"]] in (["failure"], ["merged"])
    stuck.set()  # 雲端終於回來：FSM 看到任務已結束就收工
    assert wait_until(lambda: not run._threads[a.id].is_alive())
    assert [u for u, *_ in tools.log] == ["排隊中"] and logs == []


def test_launch_after_shutdown_creates_nothing():
    # 2026-12-16 S-3：以前會排進佇列、永遠不會開始（前景卻說已經接下）
    events = []
    run = runner(Tools(), plan_of(APP), events)
    run.shutdown(timeout=0.1)
    assert run.launch("太晚了") is None and not run._threads and run.tm.board() == [] and events == []


# ---------- Hook 接線（ManualRunner） ----------
def manual(execute=None, **kw):
    return ManualRunner(plan=kw.pop("plan", plan_of(("front_action", {"action": "close_tab"}))), preflight=passthrough,
                        execute=execute or (lambda ctx, n, a: (True, "✅")), fallback=lambda info: [], speak=lambda *a, **k: None,
                        log=lambda s: None, **kw)


def test_front_drift_vetoes_front_action():
    front = {"app": "Google Chrome"}
    ran = []
    run = manual(execute=lambda ctx, n, a: ran.append(n) or (True, "✅"), read_front_app=lambda: front["app"])
    task = run.launch("關掉這個分頁", front_app="Google Chrome")
    front["app"] = "Safari"  # 使用者切走了
    run.run()
    assert ran == [] and task.state == "failed" and task.extra["fail_reason"] == "vetoed"
    assert "Safari" in task.extra["fail_detail"] and task.calls == []


def test_same_front_app_lets_front_action_run():
    ran = []
    run = manual(execute=lambda ctx, n, a: ran.append(n) or (True, "✅"), read_front_app=lambda: "Google Chrome")
    task = run.launch("關掉這個分頁", front_app="Google Chrome")
    run.run()
    assert ran == ["front_action"] and task.kind == "succeeded"


def test_manual_step_waits_for_the_foreground_and_hooks_run_in_order():
    run = manual(plan=plan_of(APP))
    task = run.launch("幫我開小算盤")
    with run.foreground():
        run.step()  # 規劃（不用等前景）
        assert run.step() == 0 and task.calls == []  # 要執行了：前景忙，不推進
    run.run()
    assert task.kind == "succeeded" and [e["state"] for e in run.of("task")][-1] == "succeeded"
    (row,) = memory.STORE.action_history()
    assert row["origin"] == "task" and row["intent"] == "幫我開小算盤"


def test_manual_queue_drains_in_order():
    run = manual(plan=plan_of(APP), max_concurrent=1)
    a, b = run.launch("一"), run.launch("二")
    assert b.state == "queued"
    run.run()
    assert a.kind == b.kind == "succeeded"
    assert [e["task_id"] for e in run.of("task") if e["state"] == "succeeded"] == [a.id, b.id]


def test_global_runner_start_and_stop(monkeypatch, tmp_path):
    monkeypatch.setattr(task_runner.config, "TASK_LOG", tmp_path / "tasks.jsonl")
    first = task_runner.start()
    try:
        assert task_runner.start() is first and task_runner.RUNNER is first
    finally:
        task_runner.stop()
    assert task_runner.RUNNER is None and not first._narrate_thread.is_alive()
