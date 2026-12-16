"""雲端分線的前景 Chat（計畫 docs/plans/active/v1_0_chat_agent.md §2.1、§6；A3 的 Chat 部分、A6、A7）：
G1、「我住 X」、本機只選 chat_reply 又沒有動作詞 → Chat（不帶工具）；文字只顯示、不進路由。Agent 線在第 7 步接上"""
import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router import pipeline, slow_path
from mac_ai.router.chat import companion, emotion_va, memory
from mac_ai.router.local_tools import answer_tools
from mac_ai.router.llm import cloud_client
from mac_ai.router.llm.cloud_client import CloudError
from support.fakes.cloud_script import Script
from support.fakes.llm import FakeLLM, tc

pytestmark = pytest.mark.flow


@pytest.fixture
def ran(monkeypatch):
    calls = []
    monkeypatch.setattr(pipeline, "run_tool", lambda *a, **k: calls.append(a[:2]) or "✅")  # 換用到的地方（pipeline 載入時就綁定 run_tool）
    monkeypatch.setattr(slow_path, "run_tool", lambda *a, **k: calls.append(a[:2]) or "✅")
    return calls


@pytest.fixture
def chatty(monkeypatch):
    """本機規劃只選 chat_reply（判成聊天）"""
    return FakeLLM(plan=[tc("chat_reply", "{}")], chat="不該出現").install(monkeypatch)


def _chat_bodies(cloud):
    return [b for b in cloud.requests if b["messages"][0]["content"] == cloud_client.CHAT_SYSTEM_PROMPT]


def _assert_chat_body(body):
    assert "tools" not in body and body["max_tokens"] == config.CHAT_MAX_TOKENS == 120
    assert {k: body[k] for k in config.CHAT_SAMPLING} == config.CHAT_SAMPLING and body["cache"] == {"no-cache": True}
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


# ---------- A3：Chat 的請求 ----------
def test_plain_chat_goes_to_the_chat_lane_once(cloud, chatty, ran, sh):
    cloud.reply = {"content": "哼，無聊就去睡覺啦"}
    out = r.process_voice_command("好無聊喔")
    (body,) = cloud.requests
    _assert_chat_body(body)
    (step,) = out["steps"]
    assert step["route"] == "chat" and step["chat_scene"] == "reply" and step["status"] == "ok"
    assert out["replies"] == ["哼，無聊就去睡覺啦"] and chatty.chats == [] and sh == []
    user = body["messages"][1]["content"]
    assert "使用者剛剛說：「好無聊喔」。" in user and companion.SCENES["reply"] in user and user.endswith(companion.CLOSING)


@pytest.mark.parametrize("text", ["先別鎖螢幕", "昨天把音量調到50", "剛才關掉Safari了", "不要開小算盤"])
def test_g1_chats_without_tools_and_runs_nothing(cloud, chatty, ran, sh, native_calls, text):
    cloud.reply = {"content": "知道啦，本座才懶得動", "tool_calls": [tc("system_power_action", {"action": "sleep"})]}
    out = r.process_voice_command(text)
    (step,) = out["steps"]
    (body,) = cloud.requests
    _assert_chat_body(body)
    assert chatty.calls == [] and ran == [] and sh == [] and native_calls == []  # 本機 LLM 0 次、run_tool 0 次
    assert step["guard"] == "no_action" and step["route"] == "chat" and out["replies"] == ["知道啦，本座才懶得動"]
    assert companion.G1_NOTE in body["messages"][1]["content"]


def test_g1_reply_claiming_it_is_done_falls_back(cloud, chatty, ran, sh):
    cloud.reply = {"content": "已經幫你關掉睡眠了"}
    out = r.process_voice_command("先別鎖螢幕")
    assert out["replies"] == [slow_path.NO_ACTION_REPLY] and out["steps"][0]["claims_blocked"] is True


@pytest.mark.parametrize("text", ["好無聊喔", "先別鎖螢幕"])
def test_unmet_promise_falls_back_to_no_action(cloud, chatty, ran, sh, text):
    cloud.reply = {"content": "好啦，我去幫你開音樂"}
    out = r.process_voice_command(text)
    assert out["replies"] == [slow_path.NO_ACTION_REPLY] and out["steps"][0]["promise_unmet"]
    assert [n for n, _ in ran if n != "chat_reply"] == []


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


@pytest.mark.parametrize("text, fallback", [("先別鎖螢幕", slow_path.NO_ACTION_REPLY),
                                            ("好無聊喔", slow_path.NO_CLOUD_REPLY.format("好無聊喔"))])
@pytest.mark.parametrize("failure", ["length", "error", "empty"])
def test_bad_chat_text_is_never_shown(cloud, chatty, ran, sh, monkeypatch, text, fallback, failure):
    if failure == "length":
        _length(monkeypatch, cloud)
    else:
        cloud.reply = OSError("timed out") if failure == "error" else {"content": "  "}
    out = r.process_voice_command(text)
    assert out["replies"] == [fallback] and len(cloud.requests) == 1
    assert memory.STORE.chat_turns() == []
    assert out["steps"][0]["status"] == ("ok" if fallback == slow_path.NO_ACTION_REPLY else "exec_failed")


def test_cloud_error_type_is_caught(cloud, chatty, ran, sh, monkeypatch):
    def boom(*a, **k):
        raise CloudError("雲端暫時無法使用（熔斷中）")
    monkeypatch.setattr(cloud_client, "chat", boom)
    assert r.process_voice_command("好無聊喔")["replies"] == [slow_path.NO_CLOUD_REPLY.format("好無聊喔")]


# ---------- 雙軌記憶 ----------
def test_chat_track_feeds_the_next_chat_and_fast_actions_are_told_as_facts(cloud, chatty, sh):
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


def test_fallback_text_is_not_written_to_the_chat_track(cloud, chatty, ran, sh):
    cloud.reply = {"content": "已經幫你關掉睡眠了"}
    r.process_voice_command("先別鎖螢幕")
    assert memory.STORE.chat_turns() == []


# ---------- A6：user 訊息不放的東西 ----------
def test_user_message_has_no_numbers_urls_paths_or_marks(cloud, chatty, ran, sh, monkeypatch):
    monkeypatch.setattr(emotion_va, "score", lambda text: (2.12, 7.34))
    memory.STORE.add_chat_turn("看 https://x.test/a", "✅ 好啦，/Users/owo/a.txt 在這")
    memory.STORE.add_action("找 ~/報告", [], fact_summary="❌ 找不到 /Users/owo/報告", status="failed", origin="task")
    cloud.reply = {"content": "哼"}
    r.process_voice_command("好無聊喔")
    user = cloud.requests[0]["messages"][1]["content"]
    for bad in ("2.12", "7.34", "http", "/Users/", "~/", "✅", "❌", "<", ">", "#"):
        assert bad not in user, bad
    assert "它直覺對方這句聽起來又急又煩" in user


# ---------- 不走 Chat 的 ----------
def test_changing_fact_answers_with_web_answer_instead_of_chat(cloud, chatty, ran, sh, monkeypatch):
    monkeypatch.setattr(slow_path, "verify_query", lambda raw, s: "台積電股價")
    out = r.process_voice_command("好無聊喔")
    assert ran == [("chat_reply", {}), ("web_answer", {"query": "台積電股價"})] and cloud.requests == []
    assert out["steps"][0]["route"] == "cloud"


@pytest.mark.parametrize("text", ["幫我打開那個", "看一下畫面上寫什麼"])
def test_action_words_and_look_at_screen_do_not_take_the_chat_lane(cloud, chatty, ran, sh, text):
    cloud.reply = {"content": "好"}
    r.process_voice_command(text)
    assert _chat_bodies(cloud) == []


def test_without_cloud_nothing_changes(chatty, ran, sh):
    out = r.process_voice_command("好無聊喔")
    assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format("好無聊喔")] and "chat_scene" not in out["steps"][0]


# ---------- 分線只看原句（計畫 2026-12-15-chat-agent-handoff §3.2）----------
THANKS = "謝謝你喔，你好棒"


@pytest.mark.parametrize("text, kw, lane", [
    (THANKS, {}, "chat_agent"),
    ("誰發明了電話", {}, "chat_agent"),
    (THANKS, {"local_miss": {"query": "x"}}, "opening"),
    (THANKS, {"guard": "reference"}, "opening"),
    ("幫我打開那個", {}, "opening"),
    ("看一下畫面上寫什麼", {}, "opening"),
    ("台積電今天股價多少", {}, "answer"),
    ("台積電今天股價多少", {"blocked": {"web_answer"}}, "chat_agent"),
])
def test_lanes_only_look_at_the_utterance(text, kw, lane):
    args = {"guard": None, "local_miss": None, "blocked": set(), **kw}
    assert slow_path.cloud_lanes(text, args["guard"], args["local_miss"], args["blocked"]) == lane


DIM = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})
VOL = tc("set_system_volume", {"level": 30})
SAFARI = tc("control_mac_app", {"app_name": "Safari", "action": "open"})
BRIGHT = "螢幕太亮了眼睛好痛"


def _c(name, args):
    return (name, args)


@pytest.mark.parametrize("calls, error, rejected, ok", [
    ([_c("adjust_screen_brightness", {})], False, [], True),
    ([_c("adjust_screen_brightness", {}), _c("set_system_volume", {})], False, [], True),
    ([_c("adjust_screen_brightness", {})] * 3, False, [], False),
    ([], False, [], False),
    ([_c("chat_reply", {})], False, [], False),
    ([_c("control_mac_app", {}), _c("chat_reply", {})], False, [], False),
    ([_c("read_screen", {})], False, [], False),
    ([_c("control_mac_app", {})], False, ["x"], False),
    ([], True, [], False),
])
def test_local_primary_only_takes_one_or_two_primary_tools(calls, error, rejected, ok):
    assert slow_path.local_primary(calls, error, rejected) is ok


def test_c11_local_primary_tool_runs_without_chat_or_agent(cloud, ran, sh, runner, monkeypatch):
    FakeLLM(plan=[DIM]).install(monkeypatch)
    cloud.reply = script = Script()
    out = r.process_voice_command(BRIGHT)
    assert ran == [("adjust_screen_brightness", {"direction": "down", "steps": 3})] and runner.tasks == []
    assert script.bodies == {"agent": [], "chat": [], "answer": []} and "needs_cloud" not in out["steps"][0]


@pytest.mark.parametrize("plan", [[tc("read_screen", "{}")], [tc("web_search_or_open_url", {"query": "護眼"})],
                                  [tc("chat_reply", "{}"), SAFARI], [DIM, VOL, SAFARI], [tc("not_a_tool")]])
def test_c12_with_cloud_other_local_choices_never_run_and_go_to_the_agent(cloud, ran, sh, runner, monkeypatch, plan):
    FakeLLM(plan=plan).install(monkeypatch)
    cloud.reply = Script(agent=[[]], chat=["哼"])
    out = r.process_voice_command(BRIGHT)
    (step,) = out["steps"]
    assert ran == [] and step["route"] == "agent" and step["needs_cloud"] is True and len(runner.tasks) == 1


def test_c13_without_cloud_local_read_screen_still_runs(ran, sh, runner, monkeypatch):
    FakeLLM(plan=[tc("read_screen", "{}")]).install(monkeypatch)
    r.process_voice_command("看一下畫面上寫什麼")
    assert ran == [("read_screen", {})] and runner.tasks == []


def test_c14_reference_skips_the_local_model_and_opens_an_agent_task(cloud, ran, sh, runner, monkeypatch):
    local = FakeLLM(plan=[SAFARI]).install(monkeypatch)
    cloud.reply = Script(agent=[[]], chat=["哼，本座去找"])
    out = r.process_voice_command("把剛剛關掉的 Safari 打開")
    (step,) = out["steps"]
    assert local.calls == [] and ran == [] and step["guard"] == "reference" and step["lane"] == "opening"
    assert runner.tasks[0].origin == "agent"


@pytest.fixture
def blank(monkeypatch):
    """本機什麼都沒選"""
    return FakeLLM(plan={"content": "嗯"}, chat="不該出現").install(monkeypatch)


def test_chat_agent_replies_once_and_an_empty_agent_stays_quiet(cloud, blank, sh, runner):
    cloud.reply = script = Script(agent=[[]], chat=["哼，知道就好"])
    out = r.process_voice_command(THANKS)
    (step,) = out["steps"]
    assert step["lane"] == "chat_agent" and step["chat_scene"] == "reply" and out["replies"] == ["哼，知道就好"]
    (body,) = script.bodies["chat"]
    user = body["messages"][1]["content"]
    assert companion.SCENES["reply"] in user and "小幫手" not in user
    (task,) = runner.tasks
    assert task.origin == "chat" and task.last_narration == "哼，知道就好"
    assert runner.finish() == [] and task.kind == "empty" and len(script.bodies["chat"]) == 1  # 0 則旁白
    assert [a for a in memory.STORE.action_history() if a["origin"] == "task"] == []  # EMPTY 不寫記憶
    assert [t["chat_reply"] for t in memory.STORE.chat_turns()] == ["哼，知道就好"]  # reply 場景照舊寫進對話軌


def test_chat_agent_runs_the_plan_and_narrates_when_the_agent_finds_steps(cloud, blank, sh, runner):
    cloud.reply = script = Script(agent=[[tc("adjust_screen_brightness", {"direction": "down", "steps": 2})]], chat=["哼", "螢幕暗下來了"])
    r.process_voice_command("想弄一個適合讀書的環境")
    assert runner.finish() == ["螢幕暗下來了"] and runner.tasks[0].kind == "succeeded"
    assert sh and len(script.bodies["chat"]) == 2
