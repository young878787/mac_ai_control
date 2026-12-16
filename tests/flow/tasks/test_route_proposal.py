"""感知觸發與提議（計畫 docs/plans/active/2026-12-15-chat-agent-handoff.md §3.3、§3.4、§6.2 C1～C10、C15、C16、W4、X3、S6、S7）：
第一關只看原句；第一關 EMPTY 而 Chat 的台詞有提議 → 第二關排提議計畫、停在 awaiting，下一句整句肯定才執行，其他一律安靜作廢。"""
import pytest

import mac_ai.router as r
from mac_ai import config
from support import invariants
from support.fakes.cloud_script import Script
from support.fakes.llm import tc

pytestmark = pytest.mark.flow

BORED = "好無聊喔"  # 沒有動作詞 → origin=chat、reply
PEEK = "我想打開你備忘錄偷看"
OPEN_NOTES = tc("control_mac_app", {"app_name": "Notes", "action": "open"})
LOOK = tc("read_screen")
HEAD = "## 它剛提議"


def _agent_users(script):
    return [b["messages"][1]["content"] for b in script.bodies["agent"]]


def _awaiting(runner):
    return [e for e in runner.of("task") if e["state"] == "awaiting"]


def _propose(cloud, runner, chat=(), plan=(OPEN_NOTES, LOOK)):
    """C3：「好無聊喔」→ Chat 提議偷看備忘錄 → 第一關 EMPTY、第二關排出計畫 → awaiting"""
    cloud.reply = script = Script(agent=[[], list(plan)], chat=[PEEK, *chat])
    r.process_voice_command(BORED)
    runner.run()
    (task,) = runner.tasks
    assert task.state == "awaiting"
    return script, task


# ---------- C1：純聊天，台詞沒有提議 ----------
def test_c1_plain_chat_without_a_proposal_ends_quietly(cloud, silent, ran, runner):
    cloud.reply = script = Script(agent=[[]], chat=["哼，無聊就去睡覺"])
    r.process_voice_command(BORED)
    assert runner.finish() == [] and ran == [] and len(script.bodies["agent"]) == 1
    assert _awaiting(runner) == [] and runner.tasks[0].kind == "empty"


# ---------- C3：提議 → 第二關 → awaiting ----------
def test_c3_proposal_goes_through_the_second_pass_and_waits(cloud, silent, ran, runner):
    script, task = _propose(cloud, runner)
    assert ran == [] and runner.narrate() == 0
    first, second = _agent_users(script)
    assert HEAD not in first and PEEK not in first  # I8：第一關看不到 Chat 的台詞
    assert f"{HEAD}\n{PEEK}" in second
    (event,) = _awaiting(runner)
    assert event["fact"] == "打開 Notes、看畫面"


# ---------- C4：整句肯定 → 照提議的計畫執行 ----------
def test_c4_yes_runs_the_proposed_plan_without_replanning(cloud, silent, ran, runner):
    script, task = _propose(cloud, runner, chat=["哼，那本座就看囉"])
    out = r.process_voice_command("可以啊")
    (step,) = out["steps"]
    assert step["route"] == "agent" and step["task_id"] == task.id and out["replies"] == ["哼，那本座就看囉"]
    assert runner.finish() == ["✅ read_screen"] and task.kind == "succeeded"  # 看畫面的回覆直接當終態旁白
    assert ran.names == ["control_mac_app", "read_screen"] and len(script.bodies["agent"]) == 2  # 不重新規劃
    assert all("tools" not in b for b in script.bodies["chat"])  # C15：前景與旁白的 Chat 都不帶工具


def test_approved_proposal_never_replans_after_a_failed_step(cloud, silent, ran, runner):
    script, task = _propose(cloud, runner, chat=["好啦", "備忘錄沒打開"], plan=(OPEN_NOTES,))
    ran.fail = {"control_mac_app"}
    r.process_voice_command("好")
    assert runner.finish() == ["備忘錄沒打開"] and task.kind == "failed"
    assert len(script.bodies["agent"]) == 2  # 重新規劃排出的步驟沒經過同意，不規劃


# ---------- C5、C6、X3：其他句子 → 安靜作廢，這一句照原路 ----------
def test_c5_no_declines_quietly_and_the_sentence_chats(cloud, silent, ran, runner):
    script, task = _propose(cloud, runner, chat=["好啦不看就不看"])
    out = r.process_voice_command("不要")
    assert task.state == "cancelled" and task.kind == "declined" and ran == []
    assert out["steps"][0]["route"] == "chat" and out["replies"] == ["好啦不看就不看"]
    assert runner.finish() == []


def test_c6_another_request_declines_and_takes_its_own_path(cloud, silent, ran, runner, sh):
    _, task = _propose(cloud, runner)
    r.process_voice_command("打開小算盤")
    assert task.kind == "declined" and "Notes" not in str(ran)
    assert runner.finish() == []


def test_x3_fast_path_quit_declines_the_open_proposal(cloud, silent, ran, runner):
    _, task = _propose(cloud, runner, plan=(OPEN_NOTES,))
    r.process_voice_command("關掉備忘錄")
    runner.finish()
    assert task.kind == "declined"
    assert ("control_mac_app", {"app_name": "Notes", "action": "open"}) not in ran


# ---------- C7：台詞比第一關早到／晚到 ----------
@pytest.mark.parametrize("late", [False, True])
def test_c7_line_before_or_after_the_first_pass_runs_one_second_pass(cloud, silent, ran, runner, late):
    def line(body):
        if late:
            runner.run()  # 前景 Chat 還沒回來，第一關已經 EMPTY 結束
            assert runner.tasks[0].kind == "empty"
        return PEEK
    cloud.reply = script = Script(agent=[[], [OPEN_NOTES]], chat=[line])
    out = r.process_voice_command(BORED)
    assert out["steps"][0]["proposal"] == ("late" if late else "kept")
    runner.run()
    assert len(script.bodies["agent"]) == 2 and sum(HEAD in u for u in _agent_users(script)) == 1
    (waiting,) = [t for t in runner.tasks if t.state == "awaiting"]
    assert waiting.origin == "chat" and waiting.extra["plan_fact"] == "打開 Notes" and ran == []
    assert waiting.id == (2 if late else 1)  # 晚到：另建提議任務


# ---------- C8：第一關有步驟 → 台詞不影響 ----------
def test_c8_first_pass_steps_win_and_the_line_is_ignored(cloud, silent, ran, runner):
    dim = tc("adjust_screen_brightness", {"direction": "down", "steps": 2})
    cloud.reply = script = Script(agent=[[dim]], chat=[PEEK, "螢幕暗了"])
    r.process_voice_command(BORED)
    assert runner.finish() == ["螢幕暗了"] and ran.names == ["adjust_screen_brightness"]
    assert len(script.bodies["agent"]) == 1 and _awaiting(runner) == []


# ---------- C9：第二關也 EMPTY ----------
def test_c9_second_pass_empty_stays_quiet(cloud, silent, ran, runner):
    cloud.reply = script = Script(agent=[[], []], chat=[PEEK])
    r.process_voice_command(BORED)
    assert runner.finish() == [] and ran == [] and len(script.bodies["agent"]) == 2
    assert runner.tasks[0].kind == "empty" and _awaiting(runner) == []  # 不送 unmet（場景已刪）


# ---------- C10：G1 不啟動 Agent ----------
def test_c10_g1_line_with_a_proposal_never_reaches_the_agent(cloud, silent, ran, runner):
    cloud.reply = script = Script(chat=["那我幫你打開別的"])
    r.process_voice_command("不要開小算盤")
    assert script.bodies["agent"] == [] and runner.tasks == [] and ran == []


# ---------- C16：完成宣稱換固定句，不進第二關 ----------
def test_c16_done_claim_is_replaced_and_never_becomes_a_proposal(cloud, silent, ran, runner):
    cloud.reply = script = Script(agent=[[], [OPEN_NOTES]], chat=["已經幫你打開備忘錄了"])
    out = r.process_voice_command(BORED)
    assert out["steps"][0]["claims_blocked"] is True and "proposal" not in out["steps"][0]
    assert runner.finish() == [] and len(script.bodies["agent"]) == 1 and _awaiting(runner) == []


# ---------- W4：同時只有一個提議 ----------
def test_w4_a_new_proposal_declines_the_old_one(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[], [], [OPEN_NOTES], [OPEN_NOTES]], chat=[PEEK, "要不要我幫你打開備忘錄"])
    r.process_voice_command(BORED)  # 第一關還沒跑，下一句就來了（還沒有待確認的提議）
    r.process_voice_command("還是好無聊")
    runner.run()
    states = sorted((t.state, t.kind) for t in runner.tasks)
    assert states == [("awaiting", "awaiting"), ("cancelled", "declined")] and ran == []
    held = runner.take_proposal()
    assert held is not None and held.state == "awaiting"
    runner.decline(held)


# ---------- S6、S7：逾時作廢；等點頭不計時 ----------
def test_s6_proposal_expires_after_the_ttl_without_a_word(cloud, silent, ran, runner):
    _, task = _propose(cloud, runner)
    runner.narrate(now=runner.fake_clock.now + config.PROPOSAL_TTL_S - 1)
    assert task.state == "awaiting"
    runner.narrate(now=runner.fake_clock.now + 1)
    assert task.kind == "declined" and runner.of("task")[-1]["state"] == "cancelled"
    assert runner.of("narration") == [] and ran == []


def test_s7_awaiting_never_goes_slow_and_the_deadline_counts_from_approval(cloud, silent, ran, runner):
    _, task = _propose(cloud, runner, chat=["好，本座看了"])
    runner.narrate(now=runner.fake_clock.now + config.PROPOSAL_TTL_S - 1)  # 已經超過 AGENT_SLOW_S
    assert config.PROPOSAL_TTL_S - 1 > config.AGENT_SLOW_S
    assert [e for e in runner.of("task") if e["state"] == "slow"] == []
    r.process_voice_command("好")
    runner.narrate(now=runner.fake_clock.now + config.AGENT_TASK_DEADLINE_S - 1)  # 從建立算早就過期限，從核准算還沒
    assert not task.done and task.extra.get("fail_reason") is None
    runner.finish()
    assert task.kind == "succeeded"
    invariants.check(runner.timeline)
