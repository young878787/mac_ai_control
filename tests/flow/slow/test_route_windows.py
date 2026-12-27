"""Windows 上的雲端路線（計畫 A6）：前景 Chat、背景 Agent 用 Windows 版提示詞與工具；沒有金鑰不連網；守門、驗證、封鎖與 macOS 相同。
系統操作在假的 osapi 入口記錄，不碰真的系統"""
import json
import urllib.request

import pytest

import mac_ai.router as r
from mac_ai.router.llm import cloud_client, windows_prompts as win
from mac_ai.router.osapi import apps, audio, capture
from mac_ai.router.slow_path import NO_CLOUD_REPLY
from support.fakes.cloud import tc
from support.fakes.cloud_script import Script

NOTE_TEXT = "幫我開一個可以寫筆記的 App"
READ_TEXT = "看一下畫面寫什麼"


@pytest.fixture
def pc(windows, monkeypatch):
    """假的系統入口：記下 (動作, 參數)；pc.fail＝開 App 的失敗原因"""
    class Log(list):
        fail = ""
    log = Log()
    monkeypatch.setattr(apps, "open_app", lambda name: (log.append(("open", name)), (not log.fail, log.fail))[1])
    monkeypatch.setattr(audio, "read_volume", lambda: (50, False, ""))
    monkeypatch.setattr(audio, "set_volume", lambda level, mute: (log.append(("volume", level)), (True, ""))[1])
    monkeypatch.setattr(capture, "pick", lambda scope, browser: (log.append(("pick", scope)), (None, "找不到 Google Chrome 的視窗"))[1])
    monkeypatch.setattr(capture, "take", lambda window, path: (log.append(("take", window)), (False, "x", None))[1])
    return log


def run(cloud, runner, text, **script):
    cloud.reply = s = Script(**script)
    out = r.process_voice_command(text)
    said = runner.finish()
    return s, out, said


@pytest.mark.parametrize("text", [NOTE_TEXT, READ_TEXT, "這頁在講什麼", "今天好累喔"])
def test_without_a_key_nothing_is_sent_or_done(pc, runner, monkeypatch, text):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: pytest.fail("沒有金鑰不該連網"))
    out = r.process_voice_command(text)
    assert out["replies"] == [NO_CLOUD_REPLY.format(text)] and runner.tasks == [] and pc == []


def test_chat_and_agent_use_the_windows_prompts_and_tools(pc, cloud, runner):
    s, out, said = run(cloud, runner, NOTE_TEXT, agent=[[tc("control_mac_app", {"app_name": "Notepad", "action": "open"})]], chat=["交給本座", "記事本開好了"])
    (plan,), chat = s.bodies["agent"], s.bodies["chat"]
    assert plan["messages"][0] == {"role": "system", "content": win.WINDOWS_AGENT_SYSTEM_PROMPT}
    assert {b["messages"][0]["content"] for b in chat} == {win.WINDOWS_CHAT_SYSTEM_PROMPT} and all("tools" not in b for b in chat)
    assert plan["tools"] == cloud_client.agent_tools(False, "chat") and "macOS" not in json.dumps(cloud.requests, ensure_ascii=False)
    assert pc == [("open", "Notes")] and out["replies"] == ["交給本座"] and said == ["記事本開好了"]
    assert runner.tasks[0].state == "succeeded"


@pytest.mark.parametrize("call", [
    tc("control_mac_app", {"app_name": r"C:\\Windows\\System32\\cmd.exe", "action": "open"}), tc("run_powershell", {"command": "dir"}),
    tc("control_mac_app", {"app_name": "Notepad", "action": "delete"}), tc("system_power_action", {"action": "sleep"}),
])
def test_rejected_calls_do_nothing(pc, cloud, runner, call):
    """編出來的名稱、不存在的工具、不合法的參數、聊天句的電源工具：重新規劃後還是不行就失敗"""
    s, _, _ = run(cloud, runner, NOTE_TEXT, agent=[[call], [call]])
    assert pc == [] and runner.tasks[0].state != "succeeded" and len(s.bodies["agent"]) <= 2


def test_timeout_is_reported_and_does_nothing(pc, cloud, runner):
    s, out, said = run(cloud, runner, NOTE_TEXT, agent=[OSError("timed out")], chat=["交給本座"])
    assert pc == [] and runner.tasks[0].state == "failed" and out["replies"] == ["交給本座"]
    assert not any("開好" in t for t in said) and cloud_client.available()  # 逾時不熔斷


def test_agent_cannot_repeat_a_tool_the_fast_path_used(pc, cloud, runner):
    s, _, _ = run(cloud, runner, "打開小算盤，再幫我開一個可以寫筆記的 App", agent=[[tc("control_mac_app", {"app_name": "Notepad", "action": "open"})]])
    assert pc == [("open", "Calculator")]
    assert "control_mac_app" in s.bodies["agent"][0]["messages"][1]["content"].split("## 本機已用過的工具")[1]


def test_reply_follows_the_real_result(pc, cloud, runner):
    """開不起來：任務失敗，Chat 說「開好了」也不會送出去"""
    pc.fail = "這台電腦沒有安裝"
    call = tc("control_mac_app", {"app_name": "Notepad", "action": "open"})
    _, _, said = run(cloud, runner, NOTE_TEXT, agent=[[call], []], chat=["交給本座", "已經幫你打開了", "已經幫你打開了"])
    assert pc and runner.tasks[0].state == "failed" and "已經幫你打開了" not in said


def test_failed_window_capture_sends_no_image(pc, cloud, runner):
    run(cloud, runner, "這頁在講什麼", agent=[[tc("read_screen")], []])
    assert set(pc) == {("pick", "page")} and "image_url" not in json.dumps(cloud.requests)
    assert runner.tasks[0].state == "failed"


def test_screen_question_asks_for_the_whole_screen(pc, cloud, runner):
    run(cloud, runner, READ_TEXT, agent=[[tc("read_screen")], []])
    assert ("take", None) in pc and not any(k == "pick" for k, _ in pc)
