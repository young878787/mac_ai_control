"""雲端分線的 Agent 線與任務控制（計畫 docs/plans/active/v1_0_chat_agent.md §2.1、§2.2、§6.6；S2、S3、S18～S21、S24～S27、S29～S31、S33）：
前景先啟動背景任務再開口（不等 Agent）；好了沒／算了只在有進行中的任務時才算；Chat 台詞的提議只在第二關排出步驟、等點頭（計畫 2026-12-15-chat-agent-handoff §3.3）"""
import pytest

import mac_ai.router as r
from mac_ai.router import pipeline, slow_path
from mac_ai.router.chat import companion, memory
from mac_ai.router.llm.cloud_client import CloudError
from support.fakes.cloud_script import Script
from support.fakes.llm import FakeLLM, tc

pytestmark = pytest.mark.flow

BRIGHT = "螢幕太亮了眼睛好痛幫我調低"  # Fast Path 未命中、有動作詞；本機沒選工具 → opening
DIM = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})
VOL = tc("set_system_volume", {"level": 30})


@pytest.fixture
def ran(monkeypatch):
    """前景與背景的工具都換成記錄器（回 ✅；ran.fail 裡的工具回 ❌）"""
    class Ran(list):
        fail: set = set()

    calls = Ran()

    def fake(name, args, ctx):
        if name != "chat_reply":  # 只是回話的標記
            calls.append(name)
        ctx.calls.append((name, args, name not in calls.fail))
        return f"❌ {name} 失敗" if name in calls.fail else f"✅ {name}"
    monkeypatch.setattr(pipeline, "run_tool", fake)
    monkeypatch.setattr(slow_path, "run_tool", fake)
    return calls


@pytest.fixture
def silent(monkeypatch):
    """本機規劃沒選任何工具（升級 → opening）"""
    return FakeLLM(plan={"content": "嗯"}, chat="不該出現").install(monkeypatch)


def _scenes(script):
    return [next(k for k, v in companion.SCENES.items() if v.split("{")[0] in b["messages"][1]["content"]) for b in script.bodies["chat"]]


# ---------- S3：本機沒選 → 背景 1 步成功 ----------
def test_s3_opening_is_sent_before_the_agent_plans_then_result_narration(cloud, silent, ran, runner):
    cloud.reply = script = Script(agent=[[DIM]], chat=["哼，交給本座", "螢幕調暗了，還不快謝我"])
    out = r.process_voice_command(BRIGHT)
    (step,) = out["steps"]
    assert step["route"] == "agent" and step["lane"] == "opening" and out["replies"] == ["哼，交給本座"]
    assert script.bodies["agent"] == [] and ran == []  # 前景回來時 Agent 還沒規劃、什麼都沒做
    assert runner.finish() == ["螢幕調暗了，還不快謝我"]
    (task,) = runner.tasks
    assert task.origin == "agent" and task.kind == "succeeded" and ran == ["adjust_screen_brightness"]
    assert _scenes(script) == ["opening", "result"]
    assert [e["state"] for e in runner.of("task")][-1] == "succeeded"
    rows = memory.STORE.action_history()
    assert [x["origin"] for x in rows] == ["task"] and rows[0]["intent"] == BRIGHT


def test_opening_chat_failure_falls_back_and_task_still_runs(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[DIM]], chat=[CloudError("bad_response")])
    out = r.process_voice_command(BRIGHT)
    assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format(BRIGHT)]
    runner.finish()
    assert runner.tasks[0].kind == "succeeded"


# ---------- S2：chat_reply＋本機動作（有雲端時本機整份不執行，計畫 2026-12-15-chat-agent-handoff §3.1） ----------
def test_s2_local_choice_with_chat_reply_is_dropped_and_the_agent_does_it(cloud, ran, runner, monkeypatch):
    FakeLLM(plan=[tc("chat_reply", "{}"), DIM], chat="不該出現").install(monkeypatch)
    cloud.reply = script = Script(agent=[[DIM]], chat=["交給本座", "螢幕本座調暗了"])
    out = r.process_voice_command(BRIGHT + "陪我聊聊")
    (step,) = out["steps"]
    assert step["lane"] == "opening" and step["local_dropped"] == ["chat_reply", "adjust_screen_brightness"] and ran == []
    assert runner.finish() == ["螢幕本座調暗了"]
    (task,) = runner.tasks
    assert task.origin == "agent" and task.kind == "succeeded" and not task.extra.get("cloud_blocked")
    assert ran == ["adjust_screen_brightness"] and _scenes(script) == ["opening", "result"]
    assert "## 本機已用過的工具" not in script.bodies["agent"][0]["messages"][1]["content"]


# ---------- S25～S27：只有 chat_reply；有動作詞 → origin=agent，沒有 → origin=chat（分線只看原句，計畫 2026-12-15 §3.2）；台詞的提議走第二關（§3.3） ----------
QUIET = "今天心情不太好"  # 沒有動作詞、Fast Path 未命中
@pytest.fixture
def chatty(monkeypatch):
    return FakeLLM(plan=[tc("chat_reply", "{}")], chat="不該出現").install(monkeypatch)


def test_s25_action_cue_launches_an_agent_origin_task(cloud, chatty, ran, runner):
    cloud.reply = script = Script(agent=[[DIM]], chat=["哼，本座看看", "暗下來了吧"])
    out = r.process_voice_command("幫我整理一下螢幕亮度")
    assert out["steps"][0]["lane"] == "opening" and out["replies"] == ["哼，本座看看"] and script.bodies["agent"] == []
    assert runner.tasks[0].origin == "agent" and runner.tm.board()  # 一建立就上看板
    assert runner.finish() == ["暗下來了吧"] and ran == ["adjust_screen_brightness"]


def test_s26_chat_origin_empty_without_promise_is_silent(cloud, chatty, ran, runner):
    cloud.reply = Script(agent=[[]], chat=["哼，本座看看"])
    r.process_voice_command(QUIET)
    assert runner.finish() == [] and runner.of("task") == [] and memory.STORE.action_history() == []


def test_s27_proposal_with_nothing_concrete_ends_quietly(cloud, chatty, ran, runner):
    cloud.reply = script = Script(agent=[[], []], chat=["本座這就幫你打開"])
    out = r.process_voice_command(QUIET)
    assert out["steps"][0]["proposal"] == "kept"
    assert runner.finish() == [] and _scenes(script) == ["reply"] and len(script.bodies["agent"]) == 2  # 第二關也 EMPTY：不更正


def test_s33_task_empty_before_the_reply_returns_runs_the_second_pass_as_a_new_task(cloud, chatty, ran, runner):
    def reply_after_the_agent_finished(body):
        runner.run()  # 前景 Chat 還沒回來，背景已經排不出步驟（規劃不必等前景）
        assert runner.tasks[0].kind == "empty"
        return "本座這就幫你打開"
    cloud.reply = script = Script(agent=[[], []], chat=[reply_after_the_agent_finished])
    out = r.process_voice_command(QUIET)
    assert out["steps"][0]["proposal"] == "late"
    assert runner.finish() == [] and _scenes(script) == ["reply"] and len(script.bodies["agent"]) == 2


def test_chat_origin_task_cannot_use_power_tools(cloud, chatty, ran, runner):
    cloud.reply = script = Script(agent=[[tc("system_power_action", {"action": "sleep"})]] * 2)
    r.process_voice_command("累死了，好想睡覺")
    runner.finish()
    names = {t["function"]["name"] for t in script.bodies["agent"][0]["tools"]}
    assert "system_power_action" not in names and "dark_mode" in names and ran == []


# ---------- S18～S21、S31：任務控制 ----------
def test_s18_chat_while_a_task_runs_sees_the_board(cloud, silent, ran, runner, monkeypatch):
    cloud.reply = script = Script(agent=[[DIM]], chat=["交給本座", "哼，無聊就去睡"])
    r.process_voice_command(BRIGHT)
    FakeLLM(plan=[tc("chat_reply", "{}")]).install(monkeypatch)
    out = r.process_voice_command("好無聊喔")
    assert out["replies"] == ["哼，無聊就去睡"] and ran == []  # 前景不等任務
    assert f"現在背景裡，「{BRIGHT}」那件事還在想要怎麼做" in script.bodies["chat"][1]["messages"][1]["content"]


def test_s19_status_asks_chat_and_never_the_agent(cloud, silent, ran, runner):
    cloud.reply = script = Script(agent=[[DIM, VOL]], chat=["交給本座", "第 1 步弄完了啦，催什麼"])
    r.process_voice_command(BRIGHT)
    runner.step()
    runner.step()  # 規劃好、做完第 1 步
    out = r.process_voice_command("好了沒")
    (step,) = out["steps"]
    assert step["kind"] == "task" and step["task_control"] == "status" and out["replies"] == ["第 1 步弄完了啦，催什麼"]
    assert len(script.bodies["agent"]) == 1 and _scenes(script) == ["opening", "status"]
    assert f"「{BRIGHT}」那件事正在做第 2 步（共 2 步）" in script.bodies["chat"][1]["messages"][1]["content"]


def test_s20_cancel_stops_the_task_and_no_terminal_narration(cloud, silent, ran, runner):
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
def test_s21_s31_cancel_words_without_a_visible_task_go_the_usual_way(cloud, chatty, ran, runner, launch):
    cloud.reply = Script(agent=[[]], chat=["本座看看"] * launch + ["哼，算了就算了"])
    if launch:  # S31：origin=chat 的任務還沒排出步驟 → 照沒有任務處理
        r.process_voice_command(QUIET)
        assert runner.tasks and not runner.tasks[0].planned
    out = r.process_voice_command("算了")
    (step,) = out["steps"]
    assert step["kind"] == "slow" and "task_control" not in step and out["replies"] == ["哼，算了就算了"]
    if launch:  # 規劃中的靜默任務被靜默取消（計畫 2026-12-15-chat-agent-handoff W-3）
        assert runner.tasks[0].cancel_requested


def test_status_fallback_is_the_board_when_chat_fails(cloud, silent, ran, runner):
    cloud.reply = Script(agent=[[DIM]], chat=["交給本座"])
    r.process_voice_command(BRIGHT)
    cloud.reply = Script(chat=[CloudError("bad_response")])
    out = r.process_voice_command("好了沒")
    assert out["replies"] == [slow_path.TASK_STATUS_REPLY.format(f"「{BRIGHT}」")]


# ---------- S24、S29、S30 ----------
def test_s24_without_key_no_task_is_ever_created(silent, ran, runner):
    out = r.process_voice_command(BRIGHT)
    assert runner.tasks == [] and out["replies"] == [slow_path.NO_CLOUD_REPLY.format(BRIGHT)]


def test_s29_fast_path_never_talks_or_launches(cloud, ran, runner, sh):
    cloud.reply = script = Script()
    r.process_voice_command("打開小算盤")
    assert runner.tasks == [] and script.bodies == {"agent": [], "chat": [], "answer": []}


def test_s30_chat_text_never_runs_a_tool(cloud, chatty, ran, runner):
    line = "好啦，本座這就幫你打開 Safari"
    cloud.reply = Script(agent=[[], [tc("control_mac_app", {"app_name": "Safari", "action": "open"})]], chat=[line])
    out = r.process_voice_command("好無聊喔")
    assert ran == [] and out["replies"] == [line]  # 承諾不再換成固定句（計畫 2026-12-15 §3.2）
    runner.run()
    (task,) = runner.tasks
    assert task.origin == "chat" and task.state == "awaiting"  # 純聊天也跑 Agent 第一關（Q8）；台詞變成提議，等點頭（§3.4）
    assert runner.narrate() == 0 and ran == []
