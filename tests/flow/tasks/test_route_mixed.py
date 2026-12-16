"""離線混合劇本（計畫 docs/plans/active/2026-12-15-chat-agent-handoff.md §6.3、A8；劇本在 support/corpus/mixed_cases.py）：
搶工作、衝突、沒狀態、提議、重啟串在同一個 runner 上逐句跑；每句的預期照劇本的 expect，收尾由 tests/flow/conftest.py 檢查 I1～I9。
本機一律沒選工具（silent），雲端是照劇本回話的 TurnCloud，工具換成記錄器（ran），不動 Mac。"""
import pytest

import mac_ai.router as r
from mac_ai.router.chat import memory
from support.corpus.agent_main_cases import pre_check
from support.corpus.mixed_cases import (CALC_OPEN, CLOSE_WINDOW, MIXED, MUSIC_OPEN, NOTES_OPEN, NOTES_QUIT, PEEK, SAFARI_OPEN,
                                        VOLUME_30, DIM)
from support.fakes.cloud_script import TurnCloud

pytestmark = pytest.mark.flow

TEXT_TURNS = [t for turns in MIXED.values() for t in turns if t.text]
RETRY = "## 上次沒做成"


@pytest.mark.parametrize("turn", TEXT_TURNS, ids=[t.id for t in TEXT_TURNS])
def test_pre_check_is_locked(turn):
    assert pre_check(turn.text) == turn.pre


class Mix:
    """一個劇本：say(輪) 換前景、送一句；new() 是上次 mark() 之後執行過的工具"""
    def __init__(self, case, cloud, runner, ran, front):
        self.turns = {t.id: t for t in MIXED[case]}
        self.cloud = cloud.reply = TurnCloud(MIXED[case])
        self.runner, self.ran, self.front = runner, ran, front
        self._ran = 0

    def say(self, tid: str) -> dict:
        t = self.turns[tid]
        self.cloud.at = list(self.turns).index(tid)
        self.front(t.front)
        self._ran = len(self.ran)
        return r.process_voice_command(t.text)

    def auto(self, tid: str) -> None:
        """沒有輸入的一輪（背景結果）：之後的旁白照這一輪的 chat 欄"""
        self.cloud.at = list(self.turns).index(tid)

    def new(self):
        return self.ran[self._ran:]

    def reply(self, tid, scene):
        return self.turns[tid].chat[scene]

    def task(self, n):
        return self.runner.timeline.tasks[n]

    def agent_users(self):
        return [b["messages"][1]["content"] for b in self.cloud.bodies["agent"]]

    def narrations(self):
        return [(e["scene"], tuple(sorted(e["task_ids"]))) for e in self.runner.of("narration")]


@pytest.fixture
def mix(cloud, silent, ran, runner, front):
    made = []
    yield lambda case: made.append(Mix(case, cloud, runner, ran, front)) or made[-1]
    for m in made:
        assert m.cloud.misses == []  # 每一次雲端請求都在劇本裡


def test_mixed_1_proposal_status_approve_foreground_change_and_cancel(mix):
    m = mix(1)
    out = m.say("X1-1")
    assert out["replies"] == [m.reply("X1-1", "reply")] and m.new() == []
    study = m.task(1)
    assert study.origin == "chat"
    m.runner.step()  # 排出 2 步
    m.runner.step()  # 做完第 1 步
    assert study.step == (1, 2) and m.ran == [VOLUME_30]

    out = m.say("X1-2")  # 任務 #1 還在跑：照常起任務 #2（Chat 的台詞有提議）
    assert out["replies"] == [PEEK] and out["steps"][0]["proposal"] == "kept" and m.new() == []
    peek = m.task(2)
    assert peek.origin == "chat" and not peek.done

    out = m.say("X1-3")  # 提議還在規劃：「好了沒」不作廢它，看板說任務 #1 的進度
    assert out["replies"] == [m.reply("X1-3", "status")] and out["steps"][0]["task_control"] == "status"
    assert m.new() == [] and not peek.done

    while peek.state != "awaiting":  # 只推進任務 #2：第一關 EMPTY → 第二關排出提議（任務 #1 停在第 2 步前）
        m.runner.step_only(peek)
    assert NOTES_OPEN not in m.ran and f"## 它剛提議\n{PEEK}" in m.agent_users()[-1]

    out = m.say("X1-4")  # 緊接著的整句肯定 → 核准
    assert out["replies"] == [m.reply("X1-4", "opening")] and out["steps"][0]["task_id"] == peek.id
    assert peek.state in ("running", "queued") and m.new() == []

    out = m.say("X1-5")  # 核准之後前景關掉備忘錄：後下的指令為準
    assert m.new() == [NOTES_QUIT] and out["replies"] == []
    while not peek.done:
        m.runner.step_only(peek)
    m.runner.narrate()
    assert peek.kind == "succeeded" and NOTES_OPEN not in m.ran and "使用者後來改了主意" in (peek.fact or "")
    assert m.narrations() == [("result", (2,))] and m.runner.of("narration")[-1]["text"] == m.reply("X1-5", "result")

    assert study.state == "running" and study.step == (1, 2)
    out = m.say("X1-6")  # 只剩任務 #1 在跑：取消它
    assert out["replies"] == [m.reply("X1-6", "cancelled")] and out["steps"][0]["task_control"] == "cancel"
    m.runner.finish()
    assert study.state == "cancelled" and MUSIC_OPEN not in m.ran and m.narrations() == [("result", (2,))]
    assert len(m.cloud.bodies["agent"]) == 3  # #1 一次、#2 兩關；核准不重新規劃


def test_mixed_2_quiet_proposal_follow_up_retry_once(mix):
    m = mix(2)
    out = m.say("X2-1")
    m.runner.finish()
    old = m.task(1)
    assert out["replies"] == [m.reply("X2-1", "reply")] and old.kind == "empty" and m.ran == [] and m.narrations() == []
    assert [(a["intent"], a["status"]) for a in memory.STORE.action_history()] == [("好無聊喔", "empty")]

    out = m.say("X2-2")  # 提問句：重啟判斷只排到等點頭
    (step,) = out["steps"]
    assert out["replies"] == [m.reply("X2-2", "reply")] and step["guard"] == "info_question" and step["retry_of"] == old.id
    m.runner.run()
    judge = m.task(step["task_id"])
    assert judge.id == 2 and judge.state == "awaiting" and m.ran == []
    assert RETRY in m.agent_users()[-1] and "<proposal>我去幫你開備忘錄</proposal>" in m.agent_users()[-1]
    assert "沒找到能動手的地方" in m.cloud.bodies["chat"][-1]["messages"][1]["content"]

    out = m.say("X2-3")
    assert out["replies"] == [m.reply("X2-3", "opening")]
    m.runner.finish()
    assert judge.kind == "succeeded" and m.ran == [NOTES_OPEN] and m.narrations() == [("result", (2,))]

    out = m.say("X2-4")  # 成功的重啟之後不再重啟
    (step,) = out["steps"]
    assert "retry_of" not in step and out["replies"] == [m.reply("X2-4", "reply")]
    m.runner.finish()
    assert m.task(3).extra.get("retry_of") is None and m.task(3).kind == "empty" and m.ran == [NOTES_OPEN]


def test_mixed_3_duplicate_result_declined_by_negation_and_stray_yes(mix):
    m = mix(3)
    out = m.say("X3-1")
    dim = m.task(1)
    assert out["replies"] == [m.reply("X3-1", "opening")] and dim.origin == "agent"
    m.runner.step()
    m.runner.step()
    assert m.ran == [DIM]

    out = m.say("X3-2")  # 同一件事還沒做完：不建新任務，照看板說進度
    (step,) = out["steps"]
    assert step["duplicate"] == dim.id and out["replies"] == [m.reply("X3-2", "status")] and len(m.runner.timeline.tasks) == 1

    m.auto("X3-3")
    m.runner.finish()
    assert dim.kind == "succeeded" and m.ran == [DIM, VOLUME_30] and m.narrations() == [("result", (1,))]

    out = m.say("X3-4")
    m.runner.run()
    peek = m.task(2)
    assert out["replies"] == [PEEK] and peek.state == "awaiting" and len(m.ran) == 2

    out = m.say("X3-5")  # 否定句：提議作廢、只聊天、不起重啟判斷
    (step,) = out["steps"]
    assert peek.kind == "declined" and step["guard"] == "no_action" and "task_id" not in step and "retry_of" not in step
    assert out["replies"] == [m.reply("X3-5", "reply")] and len(m.runner.timeline.tasks) == 2

    out = m.say("X3-6")  # 沒有待確認的提議：「可以啊」照原路
    m.runner.finish()
    assert out["replies"] == [m.reply("X3-6", "reply")] and m.task(3).kind == "empty"
    assert NOTES_OPEN not in m.ran and [a["status"] for a in memory.STORE.action_history()] == ["ok"]


def test_mixed_4_failure_judge_declined_then_request_retries_once(mix):
    m = mix(4)
    out = m.say("X4-1")
    tidy = m.task(1)
    assert out["replies"] == [m.reply("X4-1", "reply")] and tidy.extra["front_app"] == "Notes"
    m.runner.step()  # 排出 front_action
    out = m.say("X4-2")  # 前景換成 Safari 時下了 Fast 指令
    assert m.new() == [CALC_OPEN]
    m.runner.finish()
    assert tidy.state == "failed" and CLOSE_WINDOW not in m.ran and ("failure", (1,)) in m.narrations()

    out = m.say("X4-4")  # 提問句：重啟判斷只排到等點頭
    (step,) = out["steps"]
    assert step["retry_of"] == tidy.id
    m.runner.run()
    judge = m.task(2)
    assert judge.state == "awaiting" and CLOSE_WINDOW not in m.ran

    out = m.say("X4-5")  # Fast 指令不是肯定：重啟判斷安靜作廢
    assert m.new() == [SAFARI_OPEN] and judge.kind == "declined" and m.runner.tm.restartable() is tidy

    out = m.say("X4-6")  # 請求句：帶上次沒做成、直接做
    (step,) = out["steps"]
    retry = m.task(3)
    assert step["retry_of"] == tidy.id and retry.extra["retry_of"] is tidy
    m.runner.finish()
    assert retry.kind == "succeeded" and m.ran.count(CLOSE_WINDOW) == 1 and m.narrations()[-1] == ("result", (3,))

    out = m.say("X4-7")
    (step,) = out["steps"]
    m.runner.finish()
    assert "retry_of" not in step and m.task(4).extra.get("retry_of") is None and m.ran.count(CLOSE_WINDOW) == 1
