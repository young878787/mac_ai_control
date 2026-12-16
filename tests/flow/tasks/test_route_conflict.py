"""衝突執行（計畫 docs/plans/active/2026-12-15-chat-agent-handoff.md §1.4 X-1、X-3、§6.2 X1、X2、X4）：
後下的指令為準、舊任務不推翻它；取消落在步驟執行中時，那一步做完、下一步不做。"""
import pytest

import mac_ai.router as r
from support import invariants
from support.fakes.cloud_script import Script
from support.fakes.llm import tc

pytestmark = pytest.mark.flow

BRIGHT = "螢幕太亮了眼睛好痛幫我調低"
DIM = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})
VOL = tc("set_system_volume", {"level": 30})


def test_x1_later_foreground_quit_vetoes_the_older_open(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[tc("control_mac_app", {"app_name": "Safari", "action": "open"})]], chat=["交給本座", "沒開成"])
    r.process_voice_command(BRIGHT)
    runner.step()  # 排出步驟：打開 Safari
    r.process_voice_command("關掉 Safari")
    runner.finish()
    assert ran == [("control_mac_app", {"app_name": "Safari", "action": "quit"})]
    (task,) = runner.timeline.tasks.values()
    assert "使用者後來改了主意" in (task.fact or "")
    invariants.check(runner.timeline)


def test_x2_older_task_mute_after_newer_unmute_is_vetoed(cloud, ran, runner):
    cloud.reply = Script(agent=[[tc("set_system_volume", {"mute": True})], [tc("set_system_volume", {"mute": False})]])
    a = runner.launch("把聲音關掉")
    b = runner.launch("把靜音解除")
    a.extra["fsm"].tick()  # A 排出：靜音
    b.extra["fsm"].tick()  # B 排出：解除靜音
    b.extra["fsm"].tick()  # B 先做
    a.extra["fsm"].tick()  # A 晚輪到
    runner.finish()
    assert ran == [("set_system_volume", {"mute": False})]
    invariants.check(runner.timeline)


def test_x4_cancel_during_a_step_finishes_that_step_and_skips_the_next(cloud, silent, ran, runner):
    cloud.reply = script = Script(agent=[[DIM, VOL]], chat=["交給本座", "哼，停就停"])
    r.process_voice_command(BRIGHT)
    runner.step()  # 排出兩步
    ran.during["adjust_screen_brightness"] = lambda: r.process_voice_command("算了")  # 第 1 步執行到一半時喊停
    runner.finish()
    (task,) = runner.timeline.tasks.values()
    assert ran.names == ["adjust_screen_brightness"] and task.state == "cancelled"
    assert task.fact == "把螢幕調暗了"  # 終態的事實含做完的那一步
    assert [e["fact"] for e in runner.of("task") if e["state"] == "cancelled"] == ["把螢幕調暗了"]
    assert runner.of("narration") == [] and len(script.bodies["chat"]) == 2  # 開場＋前景 cancelled，終態旁白 0 則
    invariants.check(runner.timeline)


def test_newer_task_still_runs_after_an_older_opposite_action(cloud, ran, runner):
    cloud.reply = Script(agent=[[tc("set_system_volume", {"mute": False})], [tc("set_system_volume", {"mute": True})]])
    b = runner.launch("把靜音解除")  # 先下的
    a = runner.launch("把聲音關掉")  # 後下的
    b.extra["fsm"].tick()
    b.extra["fsm"].tick()  # 先下的先做：解除靜音
    a.extra["fsm"].tick()
    a.extra["fsm"].tick()  # 後下的照做：以後下的為準
    runner.finish()
    assert ran == [("set_system_volume", {"mute": False}), ("set_system_volume", {"mute": True})]
    assert a.kind == b.kind == "succeeded"
