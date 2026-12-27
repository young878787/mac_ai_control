"""背景 Agent 與任務控制（計畫 docs/plans/active/v1_0_chat_agent.md §2.1、§2.2、§6.6；S2、S3、S18～S21、S24～S27、S29～S31、S33）：
前景 Chat 先回話再啟動背景任務（不等 Agent）；好了沒／算了只在有進行中的任務時才算；承諾要對得上計畫"""
import pytest

import mac_ai.router as r
from mac_ai.router import pipeline, slow_path
from mac_ai.router.chat import companion, memory
from mac_ai.router.llm.cloud_client import CloudError
from support.fakes.cloud_script import Script
from support.fakes.cloud import tc

pytestmark = pytest.mark.flow

BRIGHT = "螢幕太亮了眼睛好痛幫我調低"  # Fast Path 未命中 → Chat 回話＋背景任務
DIM = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})
VOL = tc("set_system_volume", {"level": 30})


@pytest.fixture
def ran(monkeypatch):
    """前景與背景的工具都換成記錄器（回 ✅；ran.fail 裡的工具回 ❌）"""
    class Ran(list):
        fail: set = set()

    calls = Ran()

    def fake(name, args, ctx):
        calls.append(name)
        ctx.calls.append((name, args, name not in calls.fail))
        return f"❌ {name} 失敗" if name in calls.fail else f"✅ {name}"
    monkeypatch.setattr(pipeline, "run_tool", fake)
    monkeypatch.setattr(slow_path, "run_tool", fake)
    return calls


def _scenes(script):
    return [next(k for k, v in companion.SCENES.items() if v.split("{")[0] in b["messages"][1]["content"]) for b in script.bodies["chat"]]


# ---------- S3：回話 → 背景 1 步成功 ----------
def test_s3_reply_is_sent_before_the_agent_plans_then_result_narration(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[DIM]], chat=["哼，交給本座", "螢幕調暗了，還不快謝我"])
    out = r.process_voice_command(BRIGHT)
    (step,) = out["steps"]
    assert step["route"] == "agent" and step["chat_scene"] == "reply" and out["replies"] == ["哼，交給本座"]
    assert script.bodies["agent"] == [] and ran == []  # 前景回來時 Agent 還沒規劃、什麼都沒做
    assert runner.finish() == ["螢幕調暗了，還不快謝我"]
    (task,) = runner.tasks
    assert task.origin == "chat" and task.kind == "succeeded" and ran == ["adjust_screen_brightness"]
    assert _scenes(script) == ["reply", "result"]
    assert [e["state"] for e in runner.of("task")][-1] == "succeeded"
    rows = memory.STORE.action_history()
    assert [x["origin"] for x in rows] == ["task"] and rows[0]["intent"] == BRIGHT


def test_reply_chat_failure_falls_back_and_task_still_runs(cloud, ran, runner):
    cloud.reply = Script(agent=[[DIM]], chat=[CloudError("bad_response")])
    out = r.process_voice_command(BRIGHT)
    assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format(BRIGHT)]
    runner.finish()
    assert runner.tasks[0].kind == "succeeded"


# ---------- S2：同一句 Fast Path 做過的事，Agent 不能再做一次 ----------
def test_s2_tools_used_by_the_fast_segment_are_blocked_for_the_agent(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[VOL]], chat=["音量本座調好了，還有什麼"])
    out = r.process_voice_command("音量調到 30，陪我聊聊")
    assert [s["kind"] for s in out["steps"]] == ["fast", "slow"] and ran == ["set_system_volume"]
    assert runner.finish() == []  # Agent 想再調一次 → 被封鎖略過 → EMPTY：安靜結束
    (task,) = runner.tasks
    assert task.origin == "chat" and task.kind == "empty" and task.extra["cloud_blocked"] == ["set_system_volume"]
    assert ran == ["set_system_volume"] and [x["origin"] for x in memory.STORE.action_history()] == ["fast"]
    assert "## 本機已用過的工具\nset_system_volume" in script.bodies["agent"][0]["messages"][1]["content"]


# ---------- S25～S27：空計畫與承諾 ----------
def test_s25_every_sentence_launches_a_chat_origin_task(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[DIM]], chat=["哼，本座看看", "暗下來了吧"])
    out = r.process_voice_command("幫我整理一下螢幕亮度")
    assert out["steps"][0]["chat_scene"] == "reply" and out["replies"] == ["哼，本座看看"] and script.bodies["agent"] == []
    assert runner.finish() == ["暗下來了吧"]
    assert runner.tasks[0].origin == "chat" and ran == ["adjust_screen_brightness"]


def test_s26_chat_origin_empty_without_promise_is_silent(cloud, ran, runner):
    cloud.reply = Script(agent=[[]], chat=["哼，本座看看"])
    r.process_voice_command("幫我整理一下心情")
    assert runner.finish() == [] and runner.of("task") == [] and memory.STORE.action_history() == []


def test_s27_promise_then_empty_speaks_unmet_once(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[]], chat=["本座這就幫你打開", "呃，那句其實沒什麼好開的"])
    out = r.process_voice_command("幫我整理一下心情")
    assert out["steps"][0]["promised"] and runner.tasks[0].promised
    assert runner.finish() == ["呃，那句其實沒什麼好開的"] and _scenes(script) == ["reply", "unmet"]


def test_s33_task_empty_before_the_promise_is_attached_still_speaks_unmet(cloud, ran, runner, monkeypatch):
    """背景執行緒可能在 launch 之後、attach_promise 之前就排不出步驟（真的執行器是另一條執行緒）"""
    attach = runner.tm.attach_promise

    def late(task_id, tools):
        runner.run()
        assert runner.tasks[0].kind == "empty"
        attach(task_id, tools)
    monkeypatch.setattr(runner.tm, "attach_promise", late)
    cloud.reply = script = Script(agent=[[]], chat=["本座這就幫你打開", "好啦，那句沒東西可開"])
    r.process_voice_command("幫我整理一下心情")
    assert runner.finish() == ["好啦，那句沒東西可開"] and _scenes(script) == ["reply", "unmet"]


def test_chat_origin_task_cannot_use_power_tools(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[tc("system_power_action", {"action": "sleep"})]] * 2)
    r.process_voice_command("幫我整理一下然後休息")
    runner.finish()
    names = {t["function"]["name"] for t in script.bodies["agent"][0]["tools"]}
    assert "system_power_action" not in names and "dark_mode" in names and ran == []


# ---------- S18～S21、S31：任務控制 ----------
def test_s18_chat_while_a_task_runs_sees_the_board(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[DIM]], chat=["交給本座", "哼，無聊就去睡"])
    r.process_voice_command(BRIGHT)
    runner.step()  # 排出步驟後看板才看得到
    out = r.process_voice_command("好無聊喔")
    assert out["replies"] == ["哼，無聊就去睡"] and ran == []  # 前景不等任務
    assert f"現在背景裡，「{BRIGHT}」那件事正在做第 1 步（共 1 步）" in script.bodies["chat"][1]["messages"][1]["content"]


def test_s19_status_asks_chat_and_never_the_agent(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[DIM, VOL]], chat=["交給本座", "第 1 步弄完了啦，催什麼"])
    r.process_voice_command(BRIGHT)
    runner.step()
    runner.step()  # 規劃好、做完第 1 步
    out = r.process_voice_command("好了沒")
    (step,) = out["steps"]
    assert step["kind"] == "task" and step["task_control"] == "status" and out["replies"] == ["第 1 步弄完了啦，催什麼"]
    assert len(script.bodies["agent"]) == 1 and _scenes(script) == ["reply", "status"]
    assert f"「{BRIGHT}」那件事正在做第 2 步（共 2 步）" in script.bodies["chat"][1]["messages"][1]["content"]


def test_s20_cancel_stops_the_task_and_no_terminal_narration(cloud, ran, runner):
    cloud.reply = script = Script(agent=[[DIM, VOL]], chat=["交給本座", "哼，不做就不做"])
    r.process_voice_command(BRIGHT)
    runner.step()
    runner.step()
    out = r.process_voice_command("算了")
    assert out["steps"][0]["task_control"] == "cancel" and out["replies"] == ["哼，不做就不做"]
    assert runner.finish() == []  # cancelled 由前景講過了
    (task,) = runner.tasks
    assert task.state == "cancelled" and ran == ["adjust_screen_brightness"]  # 第 2 步不執行，做完的不復原
    assert "停手前做完的有：把螢幕調暗了" in script.bodies["chat"][1]["messages"][1]["content"]


@pytest.mark.parametrize("launch", [False, True])
def test_s21_s31_cancel_words_without_a_visible_task_go_the_usual_way(cloud, ran, runner, launch):
    cloud.reply = Script(agent=[[]], chat=["本座看看"] * launch + ["哼，算了就算了"])
    if launch:  # S31：origin=chat 的任務還沒排出步驟 → 照沒有任務處理
        r.process_voice_command("幫我整理一下心情")
        assert runner.tasks and not runner.tasks[0].planned
    out = r.process_voice_command("算了")
    (step,) = out["steps"]
    assert step["kind"] == "slow" and "task_control" not in step and out["replies"] == ["哼，算了就算了"]


def test_status_fallback_is_the_board_when_chat_fails(cloud, ran, runner):
    cloud.reply = Script(agent=[[DIM]], chat=["交給本座"])
    r.process_voice_command(BRIGHT)
    runner.step()
    cloud.reply = Script(chat=[CloudError("bad_response")])
    out = r.process_voice_command("好了沒")
    assert out["replies"] == [slow_path.TASK_STATUS_REPLY.format(f"「{BRIGHT}」")]


# ---------- S24、S29、S30 ----------
def test_s24_without_key_no_task_is_ever_created(ran, runner):
    out = r.process_voice_command(BRIGHT)
    assert runner.tasks == [] and out["replies"] == [slow_path.NO_CLOUD_REPLY.format(BRIGHT)]


def test_s29_fast_path_never_talks_or_launches(cloud, ran, runner, sh):
    cloud.reply = script = Script()
    r.process_voice_command("打開小算盤")
    assert runner.tasks == [] and script.bodies == {"agent": [], "chat": [], "answer": []}


def test_s30_chat_text_never_runs_a_tool(cloud, ran, runner):
    """Chat 的文字只拿來顯示：說要打開 Chrome 也不會執行；背景沒有動手 → 把話收回"""
    cloud.reply = script = Script(chat=["好啦，本座這就幫你打開 Chrome", "剛剛那句當本座沒說"])
    out = r.process_voice_command("好無聊喔")
    assert out["replies"] == ["好啦，本座這就幫你打開 Chrome"] and runner.finish() == ["剛剛那句當本座沒說"]
    assert ran == [] and _scenes(script) == ["reply", "unmet"]
