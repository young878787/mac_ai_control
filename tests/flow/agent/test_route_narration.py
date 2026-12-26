"""背景任務的旁白，走完整條路由（計畫 docs/plans/active/v1_0_chat_agent.md §5；S4、S5、S7、S8、S22、S23）：
前景回話算一則（節流 8 秒）、進度要過門檻、slow 等節流、結果一定出現（Chat 失敗送固定文字）、看畫面的結果直接送"""
import pytest

import mac_ai.router as r
from mac_ai.router import pipeline, slow_path
from mac_ai.router.background import narrator
from mac_ai.router.chat import companion
from mac_ai.router.llm.cloud_client import CloudError
from support.fakes.cloud_script import Script
from support.fakes.cloud import tc

pytestmark = pytest.mark.flow

BRIGHT = "螢幕太亮了眼睛好痛幫我調低"  # Fast Path 未命中 → Chat 回話＋背景任務
DIM = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})
VOL = tc("set_system_volume", {"level": 30})


@pytest.fixture
def ran(monkeypatch):
    class Ran(list):
        fail: set = set()

    calls = Ran()

    def fake(name, args, ctx):
        calls.append(name)
        ok = name not in calls.fail
        ctx.calls.append((name, args, ok))
        if name == "read_screen" and ok:
            ctx.replies.append("畫面上是一隻在睡覺的貓")
        return f"✅ {name}" if ok else f"❌ {name} 失敗"
    monkeypatch.setattr(pipeline, "run_tool", fake)
    monkeypatch.setattr(slow_path, "run_tool", fake)
    return calls


def _scenes(script):
    return [next(k for k, v in companion.SCENES.items() if v.split("{")[0] in b["messages"][1]["content"]) for b in script.bodies["chat"]]


def test_s4_read_screen_result_is_relayed_by_chat(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[tc("read_screen")]], chat=["本座瞄一眼", "哼，一隻貓睡死了"])
    r.process_voice_command(BRIGHT)
    assert runner.finish() == ["哼，一隻貓睡死了"]
    assert "畫面上是一隻在睡覺的貓" in script.bodies["chat"][1]["messages"][1]["content"]  # 看到的內容是轉述的事實
    assert _scenes(script) == ["reply", "result"] and len(script.bodies["agent"]) == 2  # 停在資訊採集：帶結果重新規劃一次（空）→ 收工


def test_s5_empty_plan_after_the_reply_is_silent(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[]], chat=["本座看看"])
    r.process_voice_command(BRIGHT)
    assert runner.finish() == [] and _scenes(script) == ["reply"] and runner.tasks[0].kind == "empty"


def test_s5_agent_origin_empty_asks_chat_once_and_remembers_the_last_line(cloud, ran, runner):
    """origin=agent 而且不是本機搜尋轉交（現在的路線不會產生，旁白仍照規則講）：空計畫由 Chat 講一次，記得上一句說過什麼"""
    cloud.reply = script = Script(agent=[[]], chat=["這種事用不著動電腦啦"])
    runner.launch(BRIGHT, "agent").last_narration = "本座看看"
    assert runner.finish() == ["這種事用不著動電腦啦"] and _scenes(script) == ["empty"]
    assert runner.of("narration")[0]["scene"] == "empty"
    assert "它記得上一次是這樣說的：「本座看看」" in script.bodies["chat"][0]["messages"][1]["content"]


def test_s7_failure_then_replan_succeeds_progress_then_result(cloud, ran, runner):
    ran.fail = {"set_system_volume"}
    cloud.reply = script = Script(agent=[[VOL], [DIM]], chat=["交給本座", "音量那邊卡了一下", "換個方法，螢幕暗了"])
    r.process_voice_command(BRIGHT)  # 前景回話算一則：t=100
    runner.step()                    # 規劃
    runner.fake_clock.now += narrator.config.NARRATE_TASK_GAP_S + 1
    runner.step()                    # 第 1 步失敗 → 重新規劃
    assert runner.narrate() == 1
    assert runner.finish() == ["音量那邊卡了一下", "換個方法，螢幕暗了"]
    assert _scenes(script) == ["reply", "progress", "result"] and runner.tasks[0].kind == "succeeded"
    assert "把螢幕調暗了" in script.bodies["chat"][2]["messages"][1]["content"]


def test_progress_within_the_gap_after_the_reply_is_dropped(cloud, ran, runner):
    ran.fail = {"set_system_volume"}
    cloud.reply = script = Script(agent=[[VOL], [DIM]], chat=["交給本座", "螢幕暗了"])
    r.process_voice_command(BRIGHT)
    assert runner.finish() == ["螢幕暗了"] and _scenes(script) == ["reply", "result"]  # 結果出來了：還沒講的進度過時


def test_s8_replan_fails_again_failure_once(cloud, ran, runner):
    ran.fail = {"set_system_volume", "adjust_screen_brightness"}
    cloud.reply = script = Script(agent=[[VOL], [DIM]], chat=["交給本座", "電腦不爭氣，沒弄成"])
    r.process_voice_command(BRIGHT)
    assert runner.finish() == ["電腦不爭氣，沒弄成"] and _scenes(script) == ["reply", "failure"]
    (task,) = runner.tasks
    assert task.state == "failed" and len(script.bodies["agent"]) == 2


def test_result_chat_failure_sends_the_fixed_line(cloud, ran, runner):
    cloud.reply = Script(agent=[[DIM]], chat=["交給本座", CloudError("bad_response")])
    r.process_voice_command(BRIGHT)
    assert runner.finish() == [f"{narrator.FIXED_OK}：把螢幕調暗了"]


def test_s22_two_tasks_finishing_together_are_merged(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[DIM], [VOL]], chat=["交給本座", "這個也交給本座", "兩件都搞定了"])
    r.process_voice_command(BRIGHT)
    r.process_voice_command("頭好痛耳朵也好吵")
    assert runner.finish() == ["兩件都搞定了"]
    (event,) = runner.of("narration")
    assert event["scene"] == "merged" and sorted(event["task_ids"]) == [t.id for t in runner.tasks]
    assert _scenes(script)[-1] == "merged"


def test_s23_slow_waits_for_the_gap_then_result(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[DIM]], chat=["交給本座", "還在弄啦，這電腦真慢", "好了"])
    r.process_voice_command(BRIGHT)
    t0 = runner.fake_clock.now
    runner.step()  # 規劃好，還沒執行
    assert runner.narrate(now=t0 + narrator.config.AGENT_SLOW_S) == 0  # slow 發了，但離前景回話不到 8 秒
    assert runner.narrate(now=t0 + narrator.config.NARRATE_TASK_GAP_S) == 1
    assert runner.finish() == ["還在弄啦，這電腦真慢", "好了"] and _scenes(script) == ["reply", "slow", "result"]


def test_the_reply_is_remembered_as_the_tasks_last_narration(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[DIM]], chat=["本座看看", "暗了"])
    r.process_voice_command(BRIGHT)
    assert runner.tasks[0].last_narration == "本座看看" and runner.finish() == ["暗了"]
    assert "它記得上一次是這樣說的：「本座看看」" in script.bodies["chat"][1]["messages"][1]["content"]
