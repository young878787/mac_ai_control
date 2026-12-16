"""搶工作（計畫 docs/plans/active/2026-12-15-chat-agent-handoff.md §1.4 W-1～W-3、§6.2 W1～W3）：
同一件事不被做兩次、前景做過的背景不再做、規劃中的靜默任務問得到進度。"""
import pytest

import mac_ai.router as r
from support import invariants
from support.fakes.cloud_script import Script
from support.fakes.llm import tc

pytestmark = pytest.mark.flow

BRIGHT = "螢幕太亮了眼睛好痛幫我調低"  # Fast Path 未命中、有動作詞；本機沒選工具 → origin=agent
QUIET = "想弄一個適合讀書的環境"         # 沒有動作詞；本機沒選工具 → origin=chat 的靜默任務
DIM = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})
NOTES = tc("control_mac_app", {"app_name": "Notes", "action": "open"})


def test_w1_same_request_while_planning_does_not_launch_twice(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[DIM], [DIM]], chat=["交給本座", "還在弄啦", "調暗了"])
    r.process_voice_command(BRIGHT)
    out = r.process_voice_command(BRIGHT)  # 第一個任務還在規劃
    assert len(runner.timeline.tasks) == 1
    assert out["steps"][0].get("chat_scene") == "status"
    runner.finish()
    assert ran.names == ["adjust_screen_brightness"]
    invariants.check(runner.timeline)


def test_w2_step_already_done_by_the_foreground_is_skipped(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[NOTES]], chat=["交給本座", "開好了"])
    r.process_voice_command(BRIGHT)
    runner.step()  # 排出步驟：打開 Notes
    r.process_voice_command("打開備忘錄")  # 前景 Fast Path 先開了
    runner.finish()
    (task,) = runner.timeline.tasks.values()
    assert ran.names == ["control_mac_app"] and task.kind == "succeeded"
    invariants.check(runner.timeline)


def test_w3_status_while_a_quiet_task_is_still_planning(cloud, silent, ran, runner):
    cloud.reply = script = Script(agent=[[]], chat=["哼，讀書喔", "還在看要不要動手啦"])
    r.process_voice_command(QUIET)
    (task,) = runner.timeline.tasks.values()
    assert task.origin == "chat" and not task.planned
    out = r.process_voice_command("好了沒")
    (step,) = out["steps"]
    assert step.get("task_control") == "status" and step.get("chat_scene") == "status"
    assert len(runner.timeline.tasks) == 1
    runner.finish()
    assert len(script.bodies["agent"]) == 1
    invariants.check(runner.timeline)


def test_cancel_words_quietly_cancel_a_planning_quiet_task_and_chat_as_usual(cloud, silent, ran, runner):
    cloud.reply = script = Script(agent=[[]], chat=["哼，讀書喔", "好啦不弄了"])
    r.process_voice_command(QUIET)
    out = r.process_voice_command("算了")
    (step,) = out["steps"]
    assert step["kind"] == "slow" and "task_control" not in step and out["replies"] == ["好啦不弄了"]
    runner.finish()
    first = runner.timeline.tasks[1]
    assert first.state == "cancelled" and ran == [] and runner.of("narration") == []
    assert len(script.bodies["agent"]) == 1  # 被取消的還沒規劃；只有「算了」那句照原路啟動的任務規劃
    assert [e for e in runner.of("task") if e["task_id"] == first.id] == []  # 一直看不到：不送 UI


def test_w1_repeating_a_finished_request_launches_a_new_task(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[DIM], [DIM]], chat=["交給本座", "調暗了", "又要調啊", "再暗一點了"])
    r.process_voice_command(BRIGHT)
    runner.finish()
    r.process_voice_command(BRIGHT)  # 上一個已經做完：是新的請求
    runner.finish()
    assert len(runner.timeline.tasks) == 2 and ran.names == ["adjust_screen_brightness"] * 2
