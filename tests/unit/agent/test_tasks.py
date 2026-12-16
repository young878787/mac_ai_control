"""TaskManager、EventBus 與 Hook（計畫 docs/plans/active/v1_0_chat_agent.md §4.2；T1～T6）。假時鐘、不起執行緒（T5 的並行寫入除外）"""
import json
import threading
from pathlib import Path

import pytest

from mac_ai import config
from mac_ai.router.chat import memory
from mac_ai.router.background.tasks import (BOARD_PRIORITY, MEMORY_PRIORITY, PROMISES_PRIORITY, EventBus, IllegalTransition, Promises,
                                 TaskManager, board_hook, memory_hook, shown_step)
from support.clock import Clock

pytestmark = pytest.mark.unit
SAFARI = ("control_mac_app", {"app_name": "Safari", "action": "open"}, True)


@pytest.fixture
def clock():
    return Clock(100.0)


@pytest.fixture
def rig(clock):
    """bus＋tm＋記錄所有事件的 Hook"""
    bus = EventBus(log=lambda m: None)
    tm = TaskManager(bus, clock=clock)
    seen = []
    bus.register("record", 50, lambda e, t: seen.append(e))
    return bus, tm, seen


def _kinds(seen):
    return [e.kind for e in seen]


# ---------- T1：transition 是唯一入口 ----------
def test_each_transition_updates_the_board_once_then_emits_once(rig, clock):
    bus, tm, seen = rig
    boards = []
    bus.register("board-check", 5, lambda e, t: boards.append(tm.board()))
    task = tm.create("幫我整理巴哈熱門")
    clock.now += 2
    tm.transition(task, "running", "planned", step=(0, 3))
    tm.transition(task, "running", "step", step=(1, 3), tool="site_search", fact="打開了網頁搜尋")
    assert _kinds(seen) == ["created", "planned", "step"] and len(boards) == 3
    assert boards[-1] == [{"task_id": 1, "intent": "幫我整理巴哈熱門", "state": "running", "step": (2, 3), "elapsed_s": 2.0}]  # 給人看的是正在做的那一步
    assert seen[-1].fact == "打開了網頁搜尋" and seen[-1].tool == "site_search" and seen[-1].t == 102.0
    assert seen[-1].salience == 0.2


@pytest.mark.parametrize("step,state,shown", [
    ((0, 3), "running", (1, 3)), ((1, 3), "slow", (2, 3)), ((3, 3), "running", (3, 3)),  # 進行中：正在做下一步，不超過總數
    ((3, 3), "succeeded", (3, 3)), ((2, 3), "failed", (2, 3)), ((1, 3), "cancelled", (1, 3)),  # 終態：最後做的那一步
    (None, "running", None), ((0, 0), "running", (0, 0)),
])
def test_shown_step_is_the_step_in_progress(step, state, shown):
    assert shown_step(step, state) == shown


@pytest.mark.parametrize("path", [["succeeded", "running"], ["failed", "slow"], ["cancelled", "cancelled"], ["queued", "created"]])
def test_illegal_transitions_raise_and_emit_nothing(rig, path):
    _, tm, seen = rig
    task = tm.create("x")
    tm.transition(task, path[0])
    n = len(seen)
    with pytest.raises(IllegalTransition):
        tm.transition(task, path[1])
    assert len(seen) == n and task.state == path[0]


def test_salience_defaults_follow_the_narrator_table(rig):
    _, tm, seen = rig
    task = tm.create("x")
    tm.transition(task, "queued")
    tm.transition(task, "running", "step_failed")
    tm.transition(task, "slow")
    tm.transition(task, "failed")
    assert [e.salience for e in seen] == [0.1, 0.3, 0.8, 0.6, 1.0]


def test_chat_origin_tasks_are_hidden_until_planned(rig):
    _, tm, _ = rig
    chat = tm.create("我好無聊，你幫我開點音樂", origin="chat")
    agent = tm.create("打開 Safari")
    assert [t.id for t in tm.active()] == [agent.id] and [b["task_id"] for b in tm.board()] == [agent.id]
    tm.transition(chat, "running", "planned", step=(0, 1))
    assert [t.id for t in tm.active()] == [chat.id, agent.id]


def test_cancel_only_flags_live_tasks(rig):
    _, tm, _ = rig
    task = tm.create("x")
    assert tm.cancel(task.id) is True and task.cancel_requested and task.state == "created"  # 下一次 tick 才生效
    tm.transition(task, "cancelled")
    assert tm.cancel(task.id) is False and tm.cancel(999) is False and tm.active() == []


def test_forget_done_keeps_live_tasks_and_only_the_latest_finished(rig):
    _, tm, _ = rig
    a, b, c = tm.create("a"), tm.create("b"), tm.create("c")
    tm.transition(c, "succeeded")
    tm.transition(a, "failed")  # 最新結束的是 a（可重啟的紀錄只看它）
    tm.forget_done()
    assert tm.get(a.id) is a and tm.get(b.id) is b and tm.get(c.id) is None


# ---------- T2：優先序與例外隔離 ----------
def test_hooks_run_by_priority_and_one_failure_does_not_stop_the_others(clock):
    logs, order = [], []
    bus = EventBus(log=logs.append)

    def boom(e, t):
        order.append(10)
        raise RuntimeError("壞掉")

    for p in (90, 30, 0, 20):
        bus.register(f"h{p}", p, lambda e, t, p=p: order.append(p))
    bus.register("boom", 10, boom)
    tm = TaskManager(bus, clock=clock)
    task = tm.create("x")
    tm.transition(task, "running", "planned")
    assert order == [0, 10, 20, 30, 90] * 2 and task.state == "running"
    assert len(logs) == 2 and "boom" in logs[0] and "壞掉" in logs[0]


# ---------- T3（機制；safety 的規則在第 4、6 步）----------
def test_before_run_returns_the_first_veto_by_priority(rig):
    bus, tm, _ = rig
    task = tm.create("x")
    asked = []
    bus.register_veto("late", 50, lambda t, n, a: asked.append("late") or "late 否決")
    bus.register_veto("safety", 0, lambda t, n, a: asked.append("safety") or ("電源工具" if n == "system_power_action" else None))
    assert bus.before_run(task, "system_power_action", {"action": "sleep"}) == "電源工具" and asked == ["safety"]
    assert bus.before_run(task, "control_mac_app", {}) == "late 否決"
    assert EventBus().before_run(task, "control_mac_app", {}) is None  # 沒有否決 Hook：放行


def test_a_veto_hook_that_raises_vetoes(rig):
    bus, tm, _ = rig
    bus.register_veto("safety", 0, lambda t, n, a: 1 / 0)
    assert "safety 檢查失敗" in bus.before_run(tm.create("x"), "front_action", {"id": "next_tab"})  # 寧可不做


# ---------- T4：promises → 剛好一個 slow ----------
def _promises(rig, clock, slow_s=4.0):
    bus, tm, seen = rig
    p = Promises(tm, slow_s=slow_s)
    bus.register("promises", PROMISES_PRIORITY, p)
    return tm, p, seen


def test_agent_task_gets_exactly_one_slow_counted_from_created(rig, clock):
    tm, p, seen = _promises(rig, clock)
    task = tm.create("x")
    clock.now += 3.9
    p.poll()
    tm.transition(task, "running", "planned", step=(0, 2))
    clock.now += 0.1
    p.poll()
    p.poll()
    clock.now += 10
    p.poll()
    assert _kinds(seen).count("slow") == 1 and task.state == "slow"
    tm.transition(task, "running", "step", step=(1, 2))
    tm.transition(task, "succeeded")
    clock.now += 10
    p.poll()
    assert _kinds(seen) == ["created", "planned", "slow", "step", "succeeded"]


def test_chat_task_counts_from_planned_and_never_before(rig, clock):
    tm, p, seen = _promises(rig, clock)
    task = tm.create("x", origin="chat")
    clock.now += 30
    p.poll()
    assert "slow" not in _kinds(seen)  # 排出步驟前不發 slow
    tm.transition(task, "running", "planned", step=(0, 1))
    clock.now += 3.9
    p.poll()
    assert "slow" not in _kinds(seen)
    clock.now += 0.1
    p.poll()
    assert _kinds(seen).count("slow") == 1


def test_awaiting_never_goes_slow_and_counts_again_from_approval(rig, clock):
    tm, p, seen = _promises(rig, clock)
    task = tm.create("x", origin="chat")
    tm.transition(task, "running", "replanning")
    tm.transition(task, "awaiting", "awaiting", step=(0, 1))
    clock.now += 60
    p.poll()
    assert "slow" not in _kinds(seen)  # S7：等點頭不計時
    tm.transition(task, "running", "approved", step=(0, 1))
    clock.now += 3.9
    p.poll()
    assert "slow" not in _kinds(seen)
    clock.now += 0.1
    p.poll()
    assert _kinds(seen).count("slow") == 1


def test_no_slow_after_a_terminal_state(rig, clock):
    tm, p, seen = _promises(rig, clock)
    task = tm.create("x")
    tm.transition(task, "failed")
    clock.now += 60
    p.poll()
    assert "slow" not in _kinds(seen)


def test_queued_task_can_go_slow_then_run(rig, clock):
    tm, p, seen = _promises(rig, clock)
    task = tm.create("x")
    tm.transition(task, "queued")
    clock.now += 5
    p.poll()
    tm.transition(task, "running", "planned")
    assert _kinds(seen) == ["created", "queued", "slow", "planned"]


# ---------- T5：雙軌記憶 ----------
@pytest.fixture
def store(clock):
    return memory.MemoryStore(clock=clock)


@pytest.mark.parametrize("state, status", [("succeeded", "ok"), ("failed", "failed"), ("cancelled", "cancelled")])
def test_terminal_states_only_write_the_action_track(rig, store, state, status):
    bus, tm, _ = rig
    bus.register("memory", MEMORY_PRIORITY, memory_hook(store))
    task = tm.create("打開 Safari")
    tm.transition(task, "running", "planned", step=(0, 1))
    task.calls.append(SAFARI)
    tm.transition(task, "running", "step", step=(1, 1), fact="打開了 Safari")
    assert store.action_history() == []  # 不是終態不寫
    tm.transition(task, state, fact="打開了 Safari")
    (a,) = store.action_history()
    assert (a["intent"], a["calls"], a["fact_summary"], a["status"], a["origin"]) == ("打開 Safari", [SAFARI], "打開了 Safari", status, "task")
    assert store.chat_turns() == []


def test_chat_origin_empty_writes_nothing_but_agent_empty_does(rig, store):
    bus, tm, _ = rig
    bus.register("memory", MEMORY_PRIORITY, memory_hook(store))
    tm.transition(tm.create("好無聊喔", origin="chat"), "succeeded", "empty")
    assert store.action_history() == []
    tm.transition(tm.create("嗨"), "succeeded", "empty")
    assert [a["intent"] for a in store.action_history()] == ["嗨"]


def test_declined_proposal_writes_nothing(rig, store):
    bus, tm, _ = rig
    bus.register("memory", MEMORY_PRIORITY, memory_hook(store))
    task = tm.create("好無聊喔", origin="chat")
    tm.transition(task, "running", "replanning")
    tm.transition(task, "awaiting", "awaiting")
    tm.transition(task, "cancelled", "declined")
    assert store.action_history() == []


def test_narration_text_never_reaches_memory(rig, store):
    bus, tm, _ = rig
    bus.register("memory", MEMORY_PRIORITY, memory_hook(store))
    task = tm.create("打開 Safari")
    task.last_narration = "哼，本座早就弄好了"
    tm.transition(task, "succeeded", fact="打開了 Safari")
    assert "本座" not in json.dumps(store.action_history(), ensure_ascii=False) and store.chat_turns() == []


def test_concurrent_tasks_writing_memory_lose_nothing(clock):
    store = memory.MemoryStore(clock=clock, actions=1000)
    bus = EventBus()
    bus.register("memory", MEMORY_PRIORITY, memory_hook(store))
    tm = TaskManager(bus, clock=clock)

    def run(k):
        for i in range(250):
            tm.transition(tm.create(f"{k}-{i}"), "succeeded")

    threads = [threading.Thread(target=run, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({a["intent"] for a in store.action_history()}) == 1000 and len({t for t in range(1, 1001) if tm.get(t)}) == 1000


# ---------- T6：承諾競態 ----------
# ---------- Chat 的提議台詞（計畫 2026-12-15-chat-agent-handoff §3.3） ----------
def test_chat_line_before_the_first_pass_ends_is_kept_and_taken_once(rig):
    _, tm, seen = rig
    task = tm.create("好無聊喔", origin="chat")
    assert tm.attach_chat_line(task.id, "我想打開你備忘錄偷看") == "kept"
    assert tm.close_line(task) == "我想打開你備忘錄偷看" and tm.close_line(task) is None
    assert _kinds(seen) == ["created"]  # 記帳不發事件


def test_chat_line_after_the_first_pass_found_nothing_is_late(rig):
    _, tm, _ = rig
    task = tm.create("好無聊喔", origin="chat")
    assert tm.close_line(task) is None  # 第一關沒排出步驟、台詞還沒到
    assert tm.attach_chat_line(task.id, "我想打開你備忘錄偷看") == "late"
    tm.transition(task, "succeeded", "empty")
    assert tm.attach_chat_line(task.id, "我想打開你備忘錄偷看") == "late"


def test_chat_line_after_steps_or_a_failure_or_for_no_task_is_ignored(rig):
    _, tm, _ = rig
    planned = tm.create("x", origin="chat")
    tm.transition(planned, "running", "planned")
    failed = tm.create("y", origin="chat")
    tm.transition(failed, "failed")
    assert [tm.attach_chat_line(t, "我幫你打開") for t in (planned.id, failed.id, 999)] == ["ignored"] * 3


def test_awaiting_is_visible_and_only_goes_to_running_queued_or_cancelled(rig):
    _, tm, seen = rig
    task = tm.create("好無聊喔", origin="chat")
    tm.transition(task, "running", "replanning")
    assert not task.visible and tm.active() == []
    tm.transition(task, "awaiting", "awaiting", step=(0, 2), fact="打開 Notes、看畫面")
    assert task.visible and tm.active() == [task] and tm.board()[0]["state"] == "awaiting"
    with pytest.raises(IllegalTransition):
        tm.transition(task, "succeeded")
    tm.transition(task, "cancelled", "declined")
    assert _kinds(seen)[-1] == "declined" and task.done


# ---------- board Hook ----------
def test_board_hook_sends_visible_tasks_and_logs_every_event_with_home_hidden(rig, clock, tmp_path):
    bus, tm, _ = rig
    sent = []
    log = tmp_path / "logs" / "tasks.jsonl"
    bus.register("board", BOARD_PRIORITY, board_hook(sent.append, log))
    hidden = tm.create("投機任務", origin="chat")
    task = tm.create(f"打開 {Path.home()}/報告")
    clock.now += 1.25
    tm.transition(task, "running", "step", step=(1, 2), tool="control_mac_app", fact="打開了 Safari")
    tm.transition(hidden, "succeeded", "empty")
    assert [s["task_id"] for s in sent] == [task.id, task.id]  # 投機任務不送 UI
    assert sent[-1] == {"type": "task", "task_id": task.id, "intent": "打開 ~/報告".replace("~", str(Path.home())), "state": "running",
                        "step": [2, 2], "fact": "打開了 Safari", "elapsed_s": 1.2}
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [x["kind"] for x in lines] == ["created", "created", "step", "empty"]
    assert str(Path.home()) not in log.read_text(encoding="utf-8") and lines[2]["intent"] == "打開 ~/報告"


# ---------- L14：可重啟的紀錄（計畫 2026-12-15-chat-agent-handoff §3.6），四個條件逐條各有反例 ----------
def _quiet_empty(tm, intent="好無聊喔"):
    task = tm.create(intent, origin="chat", proposal="我去幫你開備忘錄")
    tm.transition(task, "succeeded", "empty")
    return task


def test_restartable_proposal_empty_or_failed_in_the_window(rig, clock):
    _, tm, _ = rig
    old = _quiet_empty(tm)
    assert tm.restartable() is old
    failed = tm.create("幫我調暗")
    tm.transition(failed, "failed")
    assert tm.restartable() is failed  # 只看最新結束的那件


def test_restartable_needs_no_task_in_progress(rig):
    _, tm, _ = rig
    _quiet_empty(tm)
    quiet = tm.create("想弄讀書環境", origin="chat")  # 規劃中的靜默任務也算進行中
    assert tm.restartable() is None
    tm.transition(quiet, "cancelled")
    assert tm.restartable() is None  # 最新結束的變成它（cancelled）


def test_restartable_only_inside_the_window(rig, clock):
    _, tm, _ = rig
    old = _quiet_empty(tm)
    clock.now += config.RETRY_WINDOW_S
    assert tm.restartable() is old
    clock.now += 0.1
    assert tm.restartable() is None


@pytest.mark.parametrize("make", [
    lambda tm: tm.transition(tm.create("嗨", origin="chat"), "succeeded", "empty"),  # 沒有提議的 EMPTY
    lambda tm: tm.transition(tm.create("幫我調暗"), "succeeded", "succeeded"),         # 做成了
    lambda tm: tm.transition(tm.create("幫我調暗"), "cancelled"),                      # 使用者喊停
])
def test_restartable_only_for_a_proposal_empty_or_a_failure(rig, make):
    _, tm, _ = rig
    make(tm)
    assert tm.restartable() is None


def test_restartable_once_per_chain_and_a_declined_judge_does_not_count(rig):
    _, tm, _ = rig
    old = _quiet_empty(tm)
    judge = tm.create("為什麼沒動", origin="chat", retry_of=old, judge=True)
    assert judge.visible  # 重啟的任務建立即可見
    tm.transition(judge, "awaiting", "awaiting")
    tm.transition(judge, "cancelled", "declined")
    assert tm.restartable() is old  # 作廢的重啟判斷不算重啟
    retry = tm.create("再試一次", origin="chat", retry_of=old)
    tm.transition(retry, "succeeded", "empty")
    assert tm.restartable() is None  # 這條鏈已經重啟過


def test_proposal_empty_is_written_as_empty_and_plain_chat_empty_is_not(rig, store):
    bus, tm, _ = rig
    bus.register("memory", MEMORY_PRIORITY, memory_hook(store))
    tm.transition(tm.create("嗨", origin="chat"), "succeeded", "empty")
    _quiet_empty(tm)
    assert [(a["intent"], a["status"]) for a in store.action_history()] == [("好無聊喔", "empty")]
