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


@pytest.mark.xfail(strict=True, reason="2026-12-16 W-1：跨句沒有去重，規劃中又說一次會再建一個任務")
def test_w1_same_request_while_planning_does_not_launch_twice(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[DIM], [DIM]], chat=["交給本座", "還在弄啦", "調暗了"])
    r.process_voice_command(BRIGHT)
    out = r.process_voice_command(BRIGHT)  # 第一個任務還在規劃
    assert len(runner.timeline.tasks) == 1
    assert out["steps"][0].get("chat_scene") == "status"
    runner.finish()
    assert ran.names == ["adjust_screen_brightness"]
    invariants.check(runner.timeline)


@pytest.mark.xfail(strict=True, reason="2026-12-16 W-2：背景執行前不看前景剛做過什麼，同一個動作做兩次")
def test_w2_step_already_done_by_the_foreground_is_skipped(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[NOTES]], chat=["交給本座", "開好了"])
    r.process_voice_command(BRIGHT)
    runner.step()  # 排出步驟：打開 Notes
    r.process_voice_command("打開備忘錄")  # 前景 Fast Path 先開了
    runner.finish()
    (task,) = runner.timeline.tasks.values()
    assert ran.names == ["control_mac_app"] and task.kind == "succeeded"
    invariants.check(runner.timeline)


@pytest.mark.xfail(strict=True, reason="2026-12-16 W-3／S-1：origin=chat 的任務排出步驟前看不到，好了沒會走一般路由、再啟動一個任務")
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
