"""前景 Chat 的請求與採用規則（計畫 docs/plans/completed/v1_0_chat_agent.md §2.1、§6；A3 的 Chat 部分、A6、A7）：
不帶工具、文字只顯示；完成宣稱、length、CloudError、空字串不採用；雙軌記憶。整條路線見 test_route_slow.py"""
import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router import slow_path
from mac_ai.router.chat import companion, emotion_va, memory
from mac_ai.router.local_tools import answer_tools
from mac_ai.router.llm import cloud_client
from support.fakes.cloud import tc
from support.fakes.cloud_script import Script

pytestmark = pytest.mark.flow


def _chat_bodies(cloud):
    return [b for b in cloud.requests if b["messages"][0]["content"] == cloud_client.CHAT_SYSTEM_PROMPT]


def _assert_chat_body(body):
    assert "tools" not in body and body["max_tokens"] == config.CHAT_MAX_TOKENS == 120
    assert {k: body[k] for k in config.CHAT_SAMPLING} == config.CHAT_SAMPLING and body["cache"] == {"no-cache": True}
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


# ---------- A3：Chat 的請求 ----------
def test_plain_chat_goes_to_the_chat_lane_once(cloud, sh):
    cloud.reply = {"content": "哼，無聊就去睡覺啦"}
    out = r.process_voice_command("好無聊喔")
    (body,) = cloud.requests
    _assert_chat_body(body)
    (step,) = out["steps"]
    assert step["route"] == "chat" and step["chat_scene"] == "reply" and step["status"] == "ok"
    assert out["replies"] == ["哼，無聊就去睡覺啦"] and sh == []
    user = body["messages"][1]["content"]
    assert "使用者剛剛說：「好無聊喔」。" in user and companion.SCENES["reply"] in user and user.endswith(companion.CLOSING)


@pytest.mark.parametrize("text", ["好無聊喔", "先別鎖螢幕"])
def test_unmet_promise_falls_back_to_no_action(cloud, sh, text):
    cloud.reply = {"content": "好啦，我去幫你開音樂"}
    out = r.process_voice_command(text)
    assert out["replies"] == [slow_path.NO_ACTION_REPLY] and out["steps"][0]["promise_unmet"]
    assert sh == []


def test_home_city_chats_with_a_narrative_note(cloud, sh, music_db):
    cloud.reply = {"content": "台北啊，本座記住了"}
    out = r.process_voice_command("我住台北")
    body = _chat_bodies(cloud)[-1]
    _assert_chat_body(body)
    assert "它已經默默記下使用者住在臺北市。" in body["messages"][1]["content"] and out["replies"] == ["台北啊，本座記住了"]


def test_home_city_cloud_failure_uses_the_home_reply(cloud, sh, music_db):
    cloud.reply = OSError("timed out")
    assert r.process_voice_command("我住台北")["replies"] == [answer_tools.home_reply("臺北市")]


# ---------- A7：length、CloudError、空字串 ----------
def _length(monkeypatch, cloud):
    def post(url, key, body, timeout):
        cloud.requests.append(body)
        return {"choices": [{"message": {"content": "哼，這種事情本座當然知道，不過你要先"}, "finish_reason": "length"}], "usage": {}}
    monkeypatch.setattr(cloud_client, "_post", post)


@pytest.mark.parametrize("failure", ["length", "error", "empty"])
def test_bad_chat_text_is_never_shown(cloud, sh, monkeypatch, failure):
    if failure == "length":
        _length(monkeypatch, cloud)
    else:
        cloud.reply = OSError("timed out") if failure == "error" else {"content": "  "}
    out = r.process_voice_command("好無聊喔")
    assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format("好無聊喔")] and len(cloud.requests) == 1
    assert memory.STORE.chat_turns() == [] and out["steps"][0]["status"] == "exec_failed"


# ---------- 雙軌記憶 ----------
def test_chat_track_feeds_the_next_chat_and_fast_actions_are_told_as_facts(cloud, sh):
    cloud.reply = {"content": "哼，誰叫你不好好休息。"}
    r.process_voice_command("今天好累喔")
    r.process_voice_command("打開小算盤")  # Fast Path：不開口
    cloud.reply = {"content": "欸你，又來了"}
    r.process_voice_command("好無聊喔")
    assert len(cloud.requests) == 2
    user = cloud.requests[1]["messages"][1]["content"]
    assert user.startswith("稍早，使用者說「今天好累喔」，它回了「哼，誰叫你不好好休息。」。\n"
                           "使用者說「打開小算盤」時，它打開了 Calculator。\n使用者剛剛說：「好無聊喔」。")
    assert "上一次它用「哼」開場" in user  # Fast 動作不進對話軌，但寫成事實句
    assert [t["user_text"] for t in memory.STORE.chat_turns()] == ["今天好累喔", "好無聊喔"]
    assert [a["intent"] for a in memory.STORE.action_history()] == ["打開小算盤"]


def test_fallback_text_is_not_written_to_the_chat_track(cloud, sh):
    cloud.reply = {"content": "已經幫你關掉睡眠了"}
    r.process_voice_command("先別鎖螢幕")
    assert memory.STORE.chat_turns() == []


# ---------- A6：user 訊息不放的東西 ----------
def test_user_message_has_no_numbers_urls_paths_or_marks(cloud, sh, monkeypatch):
    monkeypatch.setattr(emotion_va, "score", lambda text: (2.12, 7.34))
    memory.STORE.add_chat_turn("看 https://x.test/a", "✅ 好啦，/Users/owo/a.txt 在這")
    memory.STORE.add_action("找 ~/報告", [], fact_summary="❌ 找不到 /Users/owo/報告", status="failed", origin="task")
    cloud.reply = {"content": "哼"}
    r.process_voice_command("好無聊喔")
    user = cloud.requests[0]["messages"][1]["content"]
    for bad in ("2.12", "7.34", "http", "/Users/", "~/", "✅", "❌", "<", ">", "#"):
        assert bad not in user, bad
    assert "它直覺對方這句聽起來又急又煩" in user


# ---------- Agent 找到事情做 ----------
def test_empty_agent_stays_quiet_and_only_the_reply_is_remembered(cloud, sh, runner):
    cloud.reply = script = Script(chat=["哼，知道就好"])
    out = r.process_voice_command("謝謝你喔，你好棒")
    (task,) = runner.tasks
    assert out["replies"] == ["哼，知道就好"] and task.last_narration == "哼，知道就好"
    assert "小幫手" not in script.bodies["chat"][0]["messages"][1]["content"]
    assert runner.finish() == [] and task.kind == "empty" and len(script.bodies["chat"]) == 1  # 0 則旁白
    assert [a for a in memory.STORE.action_history() if a["origin"] == "task"] == []  # EMPTY 不寫記憶
    assert [t["chat_reply"] for t in memory.STORE.chat_turns()] == ["哼，知道就好"]


def test_agent_with_steps_runs_and_narrates(cloud, sh, runner):
    cloud.reply = script = Script(agent=[[tc("adjust_screen_brightness", {"direction": "down", "steps": 2})]], chat=["哼", "螢幕暗下來了"])
    r.process_voice_command("想弄一個適合讀書的環境")
    assert runner.finish() == ["螢幕暗下來了"] and runner.tasks[0].kind == "succeeded"
    assert sh and len(script.bodies["chat"]) == 2
