"""沒有狀態（計畫 docs/plans/active/2026-12-15-chat-agent-handoff.md §1.4 S-2～S-4、§6.2 S1～S3、S5）：
使用者一定等得到回音——EMPTY 的旁白失敗有保底、關閉中不假裝接下、卡住有期限、前景講完旁白才送。"""
import pytest

import mac_ai.router as r
from mac_ai.router.llm.cloud_client import CloudError
from support import invariants
from support.fakes.cloud_script import Script
from support.fakes.llm import tc

pytestmark = pytest.mark.flow

BRIGHT = "螢幕太亮了眼睛好痛幫我調低"
DIM = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})


@pytest.mark.xfail(strict=True, reason="2026-12-16 S-2：origin=agent 的 EMPTY 旁白 Chat 失敗時什麼都不送")
def test_s1_agent_empty_with_chat_failure_still_says_something(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[]], chat=["交給本座", CloudError("bad_response")])
    r.process_voice_command(BRIGHT)
    assert runner.finish() == ["小幫手看完，這件事用不著動電腦。"]
    invariants.check(runner.timeline)


@pytest.mark.xfail(strict=True, reason="2026-12-16 S-3：關閉中啟動的任務只會停在 queued，前景照樣說已經接下")
def test_s2_launch_while_shutting_down_does_not_promise(cloud, silent, ran, runner):
    cloud.reply = script = Script(agent=[[DIM]], chat=["交給本座"])
    runner.shutdown(timeout=0)
    out = r.process_voice_command(BRIGHT)
    assert out["replies"] == ["現在收不了新工作"]
    assert runner.timeline.tasks == {} and script.bodies["chat"] == []
    invariants.check(runner.timeline)


@pytest.mark.xfail(strict=True, reason="2026-12-16 S-4：沒有任務層級的期限，規劃卡住時只會有一次 slow")
def test_s3_stuck_planning_fails_at_the_deadline(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[DIM]], chat=["交給本座", "還在弄", "弄不好啦"])
    r.process_voice_command(BRIGHT)
    (task,) = runner.timeline.tasks.values()
    runner.narrate(now=runner.fake_clock.now + 200)  # 規劃一直沒回來（ManualRunner 不推進）
    assert task.state == "failed" and task.extra.get("fail_reason") == "deadline"
    assert runner.timeline.narrations(task.id).count("failure") == 1
    invariants.check(runner.timeline, drive=False)


def test_s5_terminal_narration_waits_for_the_foreground_then_goes_first_tick(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[DIM]], chat=["交給本座", "調暗了"])
    r.process_voice_command(BRIGHT)
    with runner.gate:  # 前景連續講話占住 10 秒
        runner.run()
        assert runner.narrate(now=runner.fake_clock.now + 10) == 0
    assert runner.narrate() == 1 and [e["text"] for e in runner.of("narration")] == ["調暗了"]
    invariants.check(runner.timeline)
