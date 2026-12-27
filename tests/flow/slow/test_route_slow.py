"""Slow Path 的單一路線（ADR 0042，雲端為假）：Fast Path 沒命中 → 前景 Chat 回話一次（不帶工具）→ 原句＋回話交給背景 Agent；
沒有雲端 → 候選補救或固定句；依說話順序執行與計時"""
import json

import pytest

import mac_ai.router as r
from mac_ai.router import slow_path
from mac_ai.router.exec.exec_context import ExecContext
from mac_ai.router.llm import cloud_client
from mac_ai.router.llm.cloud_client import CloudError
from support.corpus.route_corpus import CORPUS
from support.fakes.cloud import tc
from support.fakes.cloud_script import Script

DIM = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})


def _user(body):
    return body["messages"][1]["content"]


# ---------- 一般 slow 段（F1、F2、U1）----------
def test_chat_speaks_once_without_tools_then_one_quiet_task(cloud, sh, runner):
    cloud.reply = script = Script(chat=["哼，亂成這樣還好意思說"])
    out = r.process_voice_command("幫我整理一下桌面")
    (step,) = out["steps"]
    (chat,) = script.bodies["chat"]
    assert "tools" not in chat and out["replies"] == ["哼，亂成這樣還好意思說"] and sh == []
    assert step["kind"] == "slow" and step["route"] == "agent" and step["chat_scene"] == "reply" and step["status"] == "ok"
    (task,) = runner.tasks
    assert task.origin == "chat" and task.intent == "幫我整理一下桌面" and step["task_id"] == task.id
    assert script.bodies["agent"] == []  # 前景這一句不等 Agent


def test_agent_gets_the_original_words_and_what_chat_just_said(cloud, sh, runner):
    """U1：Agent 第一次規劃的 user 訊息＝原句開頭、最後是前景這次採用的回話"""
    cloud.reply = script = Script(chat=["哼，知道了"], agent=[[DIM]])
    r.process_voice_command("螢幕太亮了")
    runner.finish()
    user = _user(script.bodies["agent"][0])
    assert user.startswith("螢幕太亮了") and user.endswith("\n\n## 前景剛說的話\n哼，知道了")
    assert runner.tasks[0].kind == "succeeded"


def test_tool_calls_from_chat_are_ignored(cloud, sh, native_calls, runner):
    """F2：前景 Chat 就算回了 tool_calls 也不執行、不當成回話；任務照樣啟動"""
    cloud.reply = script = Script(chat=[{"content": "", "tool_calls": [tc("system_power_action", {"action": "sleep"})]}])
    out = r.process_voice_command("幫我整理一下桌面")
    assert sh == [] and native_calls == [] and out["replies"] == [slow_path.NO_CLOUD_REPLY.format("幫我整理一下桌面")]
    assert len(runner.tasks) == 1 and runner.finish() == []
    assert "前景剛說的話" not in _user(script.bodies["agent"][0]) and sh == []


def test_hint_goes_to_the_agent_user_message(cloud, runner):
    """詞庫提示放在 Agent 的使用者訊息；前景 Chat 不放（人設訊息不列名稱對照）"""
    cloud.reply = script = Script()
    r.process_voice_command("小算盤好用嗎")
    runner.finish()
    assert _user(script.bodies["agent"][0]).startswith("小算盤好用嗎\n\n## 名稱對照\n- 小算盤→Calculator")
    assert "名稱對照" not in _user(script.bodies["chat"][0])


def test_prefixes_are_byte_identical_across_sentences(cloud, sh, runner):
    """U3：連續 3 句不同的 slow 段，Chat 與 Agent 各自的 system 與 tools 逐位元組相同（前綴快取）"""
    cloud.reply = script = Script(chat=["一", "二", "三"])
    for text in ("幫我整理一下桌面", "不要鎖定螢幕", "打開 Safari，今天心情不錯"):
        r.process_voice_command(text)
        runner.finish()
    for kind in ("chat", "agent"):
        bodies = script.bodies[kind]
        prefixes = {json.dumps([b["messages"][0], b.get("tools")], ensure_ascii=False).encode() for b in bodies}
        assert len(bodies) == 3 and len(prefixes) == 1, kind


def test_without_a_runner_it_only_chats(cloud, sh):
    cloud.reply = script = Script(chat=["好啦"])
    out = r.process_voice_command("幫我整理一下桌面")
    assert out["replies"] == ["好啦"] and out["steps"][0]["route"] == "chat" and "task_id" not in out["steps"][0]
    assert script.bodies["agent"] == [] and sh == []


# ---------- 承諾沒兌現（F5）----------
def test_promise_without_any_step_is_taken_back(cloud, sh, runner):
    cloud.reply = script = Script(chat=["好啦，我這就幫你打開", "好吧，本座收回剛剛那句"])
    out = r.process_voice_command("幫我弄一下那個")
    assert out["replies"] == ["好啦，我這就幫你打開"] and out["steps"][0]["promised"]
    assert runner.finish() == ["好吧，本座收回剛剛那句"] and sh == []
    assert [e["scene"] for e in runner.of("narration")] == ["unmet"] and len(script.bodies["chat"]) == 2


# ---------- Fast＋slow 混合（F6）----------
def test_fast_part_runs_first_and_its_tool_is_blocked_for_the_agent(cloud, sh, runner):
    seen = []
    cloud.reply = Script(chat=[lambda body: seen.append(list(sh)) or "知道啦"],
                         agent=[[tc("control_mac_app", {"app_name": "Finder", "action": "open"}), DIM]])
    out = r.process_voice_command("打開 Safari，然後幫我整理桌面")
    assert [s["kind"] for s in out["steps"]] == ["fast", "slow"] and seen == [[["open", "-a", "Safari"]]]  # Chat 開口時 Safari 已經開了
    (task,) = runner.tasks
    assert task.extra["blocked"] == {"control_mac_app"}
    runner.finish()
    assert [c for c in sh if c[0] == "open"] == [["open", "-a", "Safari"]] and task.extra["cloud_blocked"] == ["control_mac_app"]
    assert [n for n, _, _ in task.calls] == ["adjust_screen_brightness"]


# ---------- 沒有雲端（F7）----------
def test_corpus_without_cloud_sends_nothing_and_starts_nothing(sh, native_calls, runner, monkeypatch):
    sent = []
    monkeypatch.setattr(cloud_client, "_post", lambda *a: sent.append(a))
    for text, *_ in CORPUS:
        out = r.process_voice_command(text)
        (step,) = out["steps"]
        assert step["route"] == "local" and "cloud" not in step and "chat_scene" not in step, text
        if step["status"] == "fallback":  # 有候選（歧義而被擋下的第 1 名）
            continue
        assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format(step["text"])] and step["status"] == "exec_failed", text
    assert sent == [] and runner.tasks == [] and native_calls == []


def test_no_cloud_segment_with_several_clauses_gets_one_reply(sh):
    out = r.process_voice_command("今天好累喔，陪我聊聊")
    assert out["replies"] == ["⚠️ 沒有雲端 AI，這句沒有處理：「今天好累喔，陪我聊聊」"] and sh == []


# ---------- Chat 失敗（F8）----------
@pytest.mark.parametrize("failure", ["timeout", "length", "empty", "bad_response"])
def test_chat_failure_shows_the_fixed_reply_and_the_agent_still_runs(cloud, sh, runner, monkeypatch, failure):
    script = Script(agent=[[DIM]], chat=[{"timeout": OSError("timed out"), "bad_response": ValueError("bad json")}.get(failure, "  "), "暗下來了"])
    cloud.reply = script
    if failure == "length":
        def post(url, key, body, timeout):
            text = "哼，這種事情本座當然知道，不過你要先"
            if Script.kind(body) == "chat" and not script.bodies["chat"]:
                script.bodies["chat"].append(body)
                return {"choices": [{"message": {"content": text}, "finish_reason": "length"}], "usage": {}}
            return {"choices": [{"message": script(body)}], "usage": {}}
        script.queues["chat"].pop(0)
        monkeypatch.setattr(cloud_client, "_post", post)
    out = r.process_voice_command("螢幕太亮了")
    (step,) = out["steps"]
    assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format("螢幕太亮了")] and step["status"] == "exec_failed" and step["chat_dropped"]
    assert step["route"] == "agent" and runner.finish() == ["暗下來了"] and sh
    assert "前景剛說的話" not in _user(script.bodies["agent"][0])


def test_no_task_when_the_cloud_just_went_down(cloud, sh, runner):
    """雲端在這一句變成不能用（熔斷）：Agent 也連不上，不啟動，免得再回一則「背景沒完成」"""
    cloud.reply = OSError("refused")
    out = r.process_voice_command("螢幕太亮了")
    assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format("螢幕太亮了")] and runner.tasks == [] and sh == []
    assert out["steps"][0]["route"] == "local" and out["steps"][0]["status"] == "exec_failed" and len(cloud.requests) == 1


def test_cloud_error_type_is_caught(cloud, monkeypatch):
    def boom(*a, **k):
        raise CloudError("雲端暫時無法使用（熔斷中）")
    monkeypatch.setattr(cloud_client, "chat", boom)
    assert r.process_voice_command("好無聊喔")["replies"] == [slow_path.NO_CLOUD_REPLY.format("好無聊喔")]


# ---------- Agent 的 tool_calls：解析與拒絕 ----------
def test_agent_arguments_may_be_a_json_string_or_a_dict(cloud, sh, runner):
    cloud.reply = Script(agent=[[tc("control_mac_app", '{"action": "open", "app_name": "Cursor"}'),
                                 {"type": "function", "function": {"name": "adjust_screen_brightness", "arguments": {"direction": "down", "steps": 3}}}]])
    r.process_voice_command("幫我準備一下寫程式的環境")
    runner.finish()
    assert [(n, a) for n, a, _ in runner.tasks[0].calls] == [("control_mac_app", {"action": "open", "app_name": "Cursor"}),
                                                             ("adjust_screen_brightness", {"direction": "down", "steps": 3})]


def test_validate_calls_rejects_bad_calls():
    calls, rejected, _ = slow_path.validate_calls(
        [tc("rm_rf", "{}"), tc("set_system_volume", "{not json"), tc("set_system_volume", '{"level": 30}')],
        "x", None, None, set(), cloud_client.agent_schemas(False))
    assert calls == [("set_system_volume", {"level": 30})] and len(rejected) == 2


# ---------- 依說話順序執行與計時 ----------
def test_match_does_not_execute(sh):
    run = r.FastPathMatcher().match("開 Chrome")
    assert sh == []
    r.pipeline._run_match(run, ExecContext())
    assert sh == [["open", "-a", "Google Chrome"]]


def test_adjacent_unmatched_clauses_share_one_chat_and_one_task(cloud, sh, runner):
    cloud.reply = script = Script()
    out = r.process_voice_command("我想用 Slack，用 Notion，把音量調到20")
    assert [(s["kind"], s["text"]) for s in out["steps"]] == [("slow", "我想用 Slack，用 Notion"), ("fast", "把音量調到20")]
    assert sh == [["osascript", "-e", "set volume output volume 20"]]
    assert len(script.bodies["chat"]) == 1 and [t.intent for t in runner.tasks] == ["我想用 Slack，用 Notion"]


def test_slow_fast_slow_splits_into_two_tasks_in_spoken_order(cloud, sh, runner):
    cloud.reply = script = Script()
    out = r.process_voice_command("螢幕太亮了，靜音，今天台北天氣會很熱嗎")
    assert [s["kind"] for s in out["steps"]] == ["slow", "fast", "slow"] and sh == [["osascript", "-e", "set volume output muted true"]]
    assert [t.intent for t in runner.tasks] == ["螢幕太亮了", "今天台北天氣會很熱嗎"] and len(script.bodies["chat"]) == 2


def test_pipeline_returns_timing(cloud, sh, runner):
    out = r.process_voice_command("開 Chrome，螢幕太亮了")
    fast, slow = out["steps"]
    assert (fast["kind"], slow["kind"]) == ("fast", "slow")
    assert "llm_ms" not in fast and 0 <= slow["llm_ms"] <= slow["ms"] and slow["llm_ms"] == slow["cloud_ms"]
    assert out["total_ms"] >= fast["ms"] + slow["ms"]
