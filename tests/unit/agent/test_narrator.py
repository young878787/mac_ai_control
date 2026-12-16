"""旁白導演（計畫 docs/plans/active/v1_0_chat_agent.md §5；N1～N10）：假時鐘、假 speak，不起執行緒"""
import pytest

from mac_ai.router.background.narrator import FIXED_EMPTY, FIXED_FAIL, FIXED_OK, Narrator, TalkerGate
from mac_ai.router.background.tasks import EventBus, Promises, TaskManager
from support.clock import Clock

pytestmark = pytest.mark.unit


class Rig:
    def __init__(self, reply="哼，好了啦"):
        self.clock = Clock(0.0)
        self.bus = EventBus(log=lambda m: None)
        self.tm = TaskManager(self.bus, clock=self.clock)
        self.spoken, self.sent, self.reply = [], [], reply
        self.gate = TalkerGate()
        self.n = Narrator(self.speak, self.sent.append, self.clock, self.gate, gap_s=8.0, merge_s=1.5, ttl_s=3.0, log=lambda m: None)
        self.bus.register("narrate", 90, self.n)

    def speak(self, scene, tasks, **kw):
        self.spoken.append((scene, [t.id for t in tasks], kw))
        return self.reply(scene) if callable(self.reply) else self.reply

    def task(self, intent="幫我整理巴哈熱門", origin="agent"):
        t = self.tm.create(intent, origin=origin)
        self.tm.transition(t, "running", "planned", step=(0, 2))
        return t

    def at(self, s):
        self.clock.now = s
        return self.n.tick()

    @property
    def scenes(self):
        return [m["scene"] for m in self.sent]


# ---------- N1：門檻 ----------
def test_n1_low_salience_progress_is_silent_but_slow_and_terminal_always_speak():
    rig = Rig()
    t = rig.task()
    rig.tm.transition(t, "running", "step", step=(1, 2), fact="打開了 Safari")
    rig.tm.transition(t, "running", "step_failed", step=(2, 2), fact="沒能打開網頁", salience=0.4)
    rig.tm.transition(t, "running", "replanning")
    rig.at(0)
    assert rig.sent == []
    rig.tm.transition(t, "slow")
    rig.at(1)
    rig.tm.transition(t, "succeeded", fact="打開了 Safari")
    rig.at(2)
    assert rig.scenes == ["slow", "result"] and rig.spoken[0][2]["n"] == 1
    assert rig.sent[-1] == {"type": "narration", "task_ids": [t.id], "scene": "result", "text": "哼，好了啦"}


# ---------- N2：節流 ----------
def test_n2_second_narration_within_8_seconds_waits_and_merges():
    rig = Rig()
    t = rig.task()
    rig.n.note_spoken(t.id)  # 前景開場算一則
    rig.clock.now = 1
    rig.tm.transition(t, "running", "step_failed", fact="沒能打開網頁")
    rig.tm.transition(t, "running", "step_failed", fact="又沒能打開網頁")  # 期間的進度合併
    rig.at(2)
    assert rig.sent == []
    rig.tm.transition(t, "slow")
    assert rig.at(7.9) == 0
    rig.at(8.0)
    assert rig.scenes == ["slow"]  # progress 等太久（TTL 3 秒）被丟掉；slow 不過期，8 秒到就講


def test_n2_terminal_does_not_wait_for_the_gap():
    rig = Rig()
    t = rig.task()
    rig.n.note_spoken(t.id)
    rig.clock.now = 1
    rig.tm.transition(t, "succeeded", fact="打開了 Safari")
    assert rig.at(1) == 1 and rig.scenes == ["result"]


# ---------- N3：合併 ----------
def test_n3_events_of_two_tasks_within_1_5_seconds_become_one_merged_line():
    rig = Rig()
    a, b = rig.task("打開 Safari"), rig.task("查天氣")
    rig.clock.now = 10
    rig.tm.transition(a, "succeeded", fact="打開了 Safari")
    rig.clock.now = 11
    rig.tm.transition(b, "failed", fact="沒能查到資料")
    rig.at(11)
    assert rig.scenes == ["merged"] and rig.sent[0]["task_ids"] == [a.id, b.id]
    assert rig.spoken[0][2]["items"] == "「打開 Safari」成了：打開了 Safari；「查天氣」沒成：沒能查到資料"


def test_n3_events_further_apart_are_separate():
    rig = Rig()
    a, b = rig.task("a"), rig.task("b")
    rig.clock.now = 10
    rig.tm.transition(a, "succeeded")
    rig.clock.now = 12
    rig.tm.transition(b, "succeeded")
    rig.at(12)
    assert rig.scenes == ["result", "result"]


# ---------- N4：讓位與 TTL ----------
def test_n4_foreground_holding_the_gate_drops_progress_but_keeps_slow_and_results():
    rig = Rig()
    a, b, c = rig.task("a"), rig.task("b"), rig.task("c")
    with rig.gate:
        rig.tm.transition(a, "running", "step_failed", fact="沒能打開網頁")
        rig.tm.transition(b, "slow")
        rig.tm.transition(c, "succeeded", fact="打開了 Safari")
        assert rig.at(1) == 0 and rig.at(3.5) == 0
    rig.at(3.6)
    assert sorted(rig.scenes) == ["merged"] and rig.sent[0]["task_ids"] == [b.id, c.id]


def test_text_ready_while_the_foreground_starts_talking_is_sent_after_it():
    rig = Rig()

    def reply(scene):
        rig.gate.__enter__()  # Chat 呼叫期間前景開口了
        return "哼"
    rig.reply = reply
    t = rig.task()
    rig.tm.transition(t, "succeeded")
    assert rig.at(1) == 0 and rig.sent == []
    rig.gate.__exit__()
    rig.reply = "不該再呼叫"
    assert rig.at(2) == 1 and rig.sent[0]["text"] == "哼" and len(rig.spoken) == 1


# ---------- N5：不重複 ----------
def test_n5_scene_gets_the_last_narration_of_the_task():
    rig = Rig()
    t = rig.task()
    rig.tm.transition(t, "slow")
    rig.at(0)
    rig.tm.transition(t, "running", "step")
    rig.tm.transition(t, "succeeded", fact="x")
    rig.at(1)
    assert rig.spoken[1][2]["last_narration"] == "哼，好了啦" and t.last_narration == "哼，好了啦"


# ---------- N6：工具結果直接送 ----------
def test_n6_tool_reply_is_sent_without_chat():
    rig = Rig()
    t = rig.task()
    t.extra["reply"] = "這季新番有：…"
    rig.tm.transition(t, "succeeded", fact="查到資料了")
    rig.at(0)
    assert rig.spoken == [] and rig.sent[0]["text"] == "這季新番有：…" and rig.scenes == ["result"]


def test_local_miss_empty_sends_the_fixed_reply():
    rig = Rig()
    t = rig.task()
    t.extra["local_miss_reply"] = "❌ 找不到「報告」"
    rig.tm.transition(t, "succeeded", "empty")
    rig.at(0)
    assert rig.spoken == [] and rig.sent[0]["text"] == "❌ 找不到「報告」"


# ---------- N7、N8：Chat 失敗 ----------
@pytest.mark.parametrize("state, fact, fixed", [("failed", "沒能打開網頁", f"{FIXED_FAIL}：沒能打開網頁"),
                                                ("succeeded", "打開了 Safari", f"{FIXED_OK}：打開了 Safari"),
                                                ("succeeded", None, FIXED_OK)])
def test_n7_terminal_chat_failure_sends_the_fixed_line(state, fact, fixed):
    rig = Rig(reply=None)
    t = rig.task()
    rig.tm.transition(t, state, fact=fact)
    rig.at(0)
    assert rig.spoken[0][0] == ("failure" if state == "failed" else "result") and rig.sent[0]["text"] == fixed


def test_n8_progress_and_slow_chat_failure_sends_nothing():
    rig = Rig(reply=None)
    t = rig.task()
    rig.tm.transition(t, "running", "step_failed", fact="沒能打開網頁")
    rig.at(0)
    rig.tm.transition(t, "slow")
    rig.at(9)
    assert len(rig.spoken) == 2 and rig.sent == []


def test_speak_exception_does_not_kill_the_narrator():
    rig = Rig(reply=lambda scene: 1 / 0)
    t = rig.task()
    rig.tm.transition(t, "failed", fact="沒能打開網頁")
    assert rig.at(0) == 1 and rig.sent[0]["text"] == f"{FIXED_FAIL}：沒能打開網頁"


# ---------- N9：每個任務 ≤ 3 則 ----------
def test_n9_at_most_one_progress_one_slow_one_terminal_per_task():
    rig = Rig()
    t = rig.task()
    for k in range(4):
        rig.tm.transition(t, "running", "step_failed", fact=f"失敗{k}")
        rig.at(10 * k)
    rig.tm.transition(t, "slow")
    rig.at(50)
    rig.tm.transition(t, "running", "step")
    rig.tm.transition(t, "slow")
    rig.at(60)
    rig.tm.transition(t, "succeeded")
    rig.at(70)
    assert rig.scenes == ["progress", "slow", "result"] and len(rig.spoken) == 3


def test_cancelled_and_quiet_kinds_never_speak():
    rig = Rig()
    t = rig.task()
    rig.tm.transition(t, "running", "step", fact="打開了 Safari")
    rig.tm.transition(t, "running", "replanning")
    rig.tm.transition(t, "cancelled", fact="打開了 Safari")
    rig.at(0)
    assert rig.sent == []


# ---------- N10：origin=chat ----------
def test_n10_chat_origin_no_slow_before_planned_and_empty_speaks_only_with_a_promise():
    rig = Rig()
    promises = Promises(rig.tm, slow_s=4.0)
    rig.bus.register("promises", 20, promises)
    quiet = rig.tm.create("好無聊喔", origin="chat")
    rig.clock.now = 30
    promises.poll()
    rig.tm.transition(quiet, "succeeded", "empty")
    rig.at(30)
    assert rig.sent == []
    promised = rig.tm.create("你幫我開點音樂", origin="chat")
    rig.tm.transition(promised, "succeeded", "empty")
    rig.tm.attach_promise(promised.id, frozenset({"front_action"}))
    rig.tm.attach_promise(promised.id, frozenset({"front_action"}))
    rig.at(31)
    assert rig.scenes == ["unmet"] and rig.spoken[0][2]["utterance"] == "你幫我開點音樂"


def test_promise_before_empty_also_speaks_unmet_once():
    rig = Rig()
    task = rig.tm.create("你幫我開點音樂", origin="chat")
    rig.tm.attach_promise(task.id, frozenset({"front_action"}))  # 正常順序：前景回話先記帳，任務後來才排不出步驟
    rig.tm.transition(task, "succeeded", "empty")
    rig.at(1)
    rig.at(20)
    assert rig.scenes == ["unmet"] and rig.spoken[0][2]["utterance"] == "你幫我開點音樂"


def test_progress_and_slow_of_one_task_never_go_out_in_the_same_tick():
    rig = Rig()
    t = rig.tm.create("幫我整理桌面")
    rig.tm.transition(t, "running", "step_failed", fact="沒能打開 Finder")
    rig.tm.transition(t, "slow")
    rig.at(1)
    assert rig.scenes == ["progress"]
    rig.at(1 + 8)
    assert rig.scenes == ["progress", "slow"]  # slow 不過期，等節流後才講


def test_agent_origin_empty_uses_the_empty_scene():
    rig = Rig()
    t = rig.tm.create("你今天好嗎")
    rig.tm.transition(t, "succeeded", "empty")
    rig.at(0)
    assert rig.scenes == ["empty"] and rig.spoken[0][2]["utterance"] == "你今天好嗎"


def test_agent_origin_empty_with_chat_failure_sends_the_fixed_line():
    # 2026-12-16 S-2：以前 Chat 失敗就什麼都不送，使用者只聽過開場
    rig = Rig(reply=None)
    t = rig.tm.create("你今天好嗎")
    rig.tm.transition(t, "succeeded", "empty")
    assert rig.at(0) == 1 and rig.sent[0]["text"] == FIXED_EMPTY and rig.sent[0]["scene"] == "empty"
