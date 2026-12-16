"""生命週期與重啟（計畫 docs/plans/active/2026-12-15-chat-agent-handoff.md §3.6、§6.2 L1～L13）：
上次沒做成（Chat 提議過的 EMPTY、failed）、窗內、沒有任務在跑時，下一句的 Agent 看「## 上次沒做成」自己判斷要不要重做；
請求句照計畫直接做，G1／提問句只排到 awaiting 等點頭；每條鏈最多重啟一次，只能做上次那件事。"""
import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router.chat import memory
from mac_ai.router.llm.cloud_client import CloudError
from support.fakes.cloud_script import Script
from support.fakes.llm import tc

pytestmark = pytest.mark.flow

BORED = "好無聊喔"
LINE = "我去幫你開備忘錄"
NOTES = tc("control_mac_app", {"app_name": "Notes", "action": "open"})
SAFARI = tc("control_mac_app", {"app_name": "Safari", "action": "open"})
RETRY = "## 上次沒做成"
QUIET_EMPTY = "沒找到能動手的地方"


def _agent_users(script):
    return [b["messages"][1]["content"] for b in script.bodies["agent"]]


def _chat_users(script):
    return [b["messages"][1]["content"] for b in script.bodies["chat"]]


def _quiet_proposal(cloud, runner, agent=(), chat=()):
    """L1 的前半：Chat 提議開備忘錄，兩關都 EMPTY → 安靜結束、寫一筆 empty（可重啟的紀錄）"""
    cloud.reply = script = Script(agent=[[], [], *agent], chat=[LINE, *chat])
    r.process_voice_command(BORED)
    runner.finish()
    (old,) = runner.tasks
    assert old.kind == "empty" and runner.of("narration") == [] and runner.tm.restartable() is old
    assert [(a["intent"], a["status"]) for a in memory.STORE.action_history()] == [(BORED, "empty")]
    return script, old


# ---------- L1：請求句 → 照第一關的計畫直接做 ----------
def test_l1_request_after_a_quiet_proposal_retries_and_runs(cloud, silent, ran, runner):
    script, old = _quiet_proposal(cloud, runner, agent=[[NOTES]], chat=["哼，又要", "備忘錄開了"])
    out = r.process_voice_command("再試一次")
    new = runner.tm.get(out["steps"][0]["task_id"])
    assert new.extra["retry_of"] is old and out["steps"][0]["retry_of"] == old.id and new.visible  # 建立即可見
    runner.finish()
    user = _agent_users(script)[-1]
    assert f"{RETRY}\n<last_request>{BORED}</last_request>\n<result>上次沒有排出步驟</result>\n<proposal>{LINE}</proposal>" in user
    assert ran.names == ["control_mac_app"] and new.kind == "succeeded" and runner.of("narration")[-1]["text"] == "備忘錄開了"


# ---------- L2、L3：提問句、G1 句 → 這一句不做，awaiting 等點頭 ----------
@pytest.mark.parametrize("text, guard", [("為什麼沒動", "info_question"), ("你沒開啊", "no_action")])
def test_l2_l3_question_or_g1_only_proposes_and_waits(cloud, silent, ran, runner, text, guard):
    script, old = _quiet_proposal(cloud, runner, agent=[[NOTES]], chat=["哼，本座忘了", "好啦開了", "開了"])
    chats = len(script.bodies["chat"])
    out = r.process_voice_command(text)
    (step,) = out["steps"]
    assert step["guard"] == guard and step["retry_of"] == old.id and len(script.bodies["chat"]) == chats + 1
    runner.run()
    new = runner.tm.get(step["task_id"])
    assert new.state == "awaiting" and ran == [] and RETRY in _agent_users(script)[-1]
    r.process_voice_command("可以啊")
    runner.finish()
    assert ran.names == ["control_mac_app"] and new.kind == "succeeded"


# ---------- L4、L5：不用重做 ----------
@pytest.mark.parametrize("text", ["不要開了", "今天好熱"])
def test_l4_l5_nothing_to_redo_ends_empty_without_awaiting(cloud, silent, ran, runner, text):
    script, old = _quiet_proposal(cloud, runner, chat=["好啦好啦"])
    chats = len(script.bodies["chat"])
    out = r.process_voice_command(text)
    runner.finish()
    new = runner.tm.get(out["steps"][0]["task_id"])
    assert new.extra["retry_of"] is old and new.kind == "empty" and ran == []
    assert [e for e in runner.of("task") if e["state"] == "awaiting"] == [] and len(script.bodies["chat"]) == chats + 1


# ---------- L6：只能做上次那件事 ----------
@pytest.mark.parametrize("text", ["為什麼沒動", "你沒開啊"])
def test_l6_retry_judge_cannot_open_something_never_mentioned(cloud, silent, ran, runner, text):
    _quiet_proposal(cloud, runner, agent=[[SAFARI], []], chat=["哼"])
    out = r.process_voice_command(text)
    runner.finish()
    new = runner.tm.get(out["steps"][0]["task_id"])
    assert ran == [] and new.state != "awaiting"


# ---------- L7：失敗之後催促 ----------
def test_l7_failed_task_then_hurry_shows_the_failed_step(cloud, silent, ran, runner):
    dim = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})
    cloud.reply = script = Script(agent=[[dim], [dim], [dim]], chat=["交給本座", "調不暗啦", "哼", "這次暗了"])
    ran.fail = {"adjust_screen_brightness"}
    r.process_voice_command("螢幕太亮了眼睛好痛幫我調低")
    runner.finish()
    (old,) = runner.tasks
    assert old.state == "failed" and runner.tm.restartable() is old
    ran.fail = set()
    r.process_voice_command("快點啦")
    runner.finish()
    user = _agent_users(script)[-1]
    assert f"{RETRY}\n<last_request>螢幕太亮了眼睛好痛幫我調低</last_request>" in user
    assert "<last_plan>adjust_screen_brightness(direction=down, steps=3)</last_plan>" in user and "<result>沒能把螢幕調暗" in user


# ---------- L8、L13：每條鏈最多重啟一次 ----------
def test_l8_a_retried_chain_never_restarts_again(cloud, silent, ran, runner):
    script, old = _quiet_proposal(cloud, runner, chat=["哼", "好啦"])
    r.process_voice_command("再試一次")
    runner.finish()
    assert runner.tm.restartable() is None
    agents = len(script.bodies["agent"])
    r.process_voice_command("你沒開啊")
    runner.finish()
    assert len(runner.timeline.tasks) == 2 and len(script.bodies["agent"]) == agents  # G1：不啟動重啟判斷
    assert _chat_users(script)[-1].count(QUIET_EMPTY) == 2  # 兩筆「沒找到能動手的地方」


def test_l13_retry_planning_error_fails_and_counts_as_the_restart(cloud, silent, ran, runner):
    _, old = _quiet_proposal(cloud, runner, agent=[CloudError("bad_response")], chat=["哼", "壞掉了"])
    out = r.process_voice_command("再試一次")
    runner.finish()
    new = runner.tm.get(out["steps"][0]["task_id"])
    assert new.state == "failed" and new.extra["retry_of"] is old and ran == []
    assert "result" not in [e["scene"] for e in runner.of("narration")] and runner.tm.restartable() is None


# ---------- L9～L12：沒有可重啟的紀錄 ----------
def test_l9_after_success_why_not_moving_never_restarts(cloud, silent, ran, runner):
    dim = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})
    cloud.reply = script = Script(agent=[[dim]], chat=["交給本座", "暗了", "明明就有"])
    r.process_voice_command("螢幕太亮了眼睛好痛幫我調低")
    runner.finish()
    r.process_voice_command("為什麼沒動")
    runner.finish()
    assert all(RETRY not in u for u in _agent_users(script)) and ran.names == ["adjust_screen_brightness"]
    assert "把螢幕調暗了" in _chat_users(script)[-1]


def test_l10_running_task_means_no_restart_and_chat_sees_the_board(cloud, silent, ran, runner):
    script, old = _quiet_proposal(cloud, runner, chat=["交給本座", "還在弄"])
    r.process_voice_command("螢幕太亮了眼睛好痛幫我調低")  # 新任務在跑（還沒規劃）
    r.process_voice_command("為什麼沒動")
    assert all(RETRY not in u for u in _agent_users(script))
    assert "那件事還在想要怎麼做" in _chat_users(script)[-1]


@pytest.mark.parametrize("past", [True, False])
def test_l11_outside_the_window_or_without_a_record_g1_just_chats(cloud, silent, ran, runner, past):
    if past:
        _quiet_proposal(cloud, runner, chat=["哼"])
        runner.fake_clock.now += config.RETRY_WINDOW_S + 1
    else:
        cloud.reply = Script(chat=["哼"])
    before = len(runner.timeline.tasks)
    out = r.process_voice_command("你沒開啊")
    assert "task_id" not in out["steps"][0] and len(runner.timeline.tasks) == before


def test_l12_plain_chat_empty_is_not_a_record(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[]], chat=["無聊就去睡"])
    r.process_voice_command(BORED)
    runner.finish()
    assert memory.STORE.action_history() == [] and runner.tm.restartable() is None
