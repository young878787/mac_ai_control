"""多段意圖與執行回報：失敗如實回報、沒有雲端的候選補救、多步依賴、計時結構、看畫面"""
import base64
import statistics
import subprocess
import time
import urllib.error

import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router.exec import browser_tools, exec_context, screen_tools, system_tools
from mac_ai.router.macos.base import proc
from mac_ai.router.slow_path import NO_CLOUD_REPLY
from mac_ai.router.text import lexicon
from support.expect import APP, CHROME, MUTE, SEARCH, VOL, VSCODE
from support.fakes.cloud import forbid_cloud, tc
from support.fakes.cloud_script import Script
from support.fakes.screen import Screen


# ---------- S1：執行結果如實回報 ----------
def test_executors_report_failure_with_stderr(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(
        cmd, 1, "", "Unable to find application named 'NoSuchApp'"))
    res = r.control_mac_app("NoSuchApp", "open")
    assert res.startswith("❌") and "Unable to find application" in res
    assert r.control_mac_app("Notes", "quit").startswith("❌")
    assert r.set_system_volume(level=30).startswith("❌")
    assert r.set_system_volume(mute=True).startswith("❌")
    assert r.adjust_screen_brightness("up", 2).startswith("❌")
    assert r.web_search_or_open_url("天氣").startswith("❌")
    assert r.system_power_action("lock_screen").startswith("❌")
    assert r.system_power_action("dark_mode_on").startswith("❌")
    assert r.control_mac_app("Notes", "delete").startswith("⚠️")


def test_successful_executors_still_report_ok(sh):
    assert r.control_mac_app("Notes").startswith("✅")
    assert r.system_power_action("dark_mode_off") == "✅ 已關閉深色模式（淺色）"


def test_pipeline_marks_failed_step(sh):
    sh.fail(["open", "-a", "Spotify"])
    out = r.process_voice_command("開 Spotify，把音量調到30")
    assert [s["status"] for s in out["steps"]] == ["exec_failed", "ok"]
    assert out["steps"][0]["logs"][0].startswith("❌")
    assert sh[-1] == VOL(30)  # 失敗不影響後面不相依的步驟


# ---------- B5：沒有雲端 ----------
def test_no_cloud_other_steps_still_run(sh):
    t = time.perf_counter()
    out = r.process_voice_command("開 Chrome，幫我整理一下桌面，把音量調到30")
    assert sh == [APP(CHROME), VOL(30)]
    assert [s["status"] for s in out["steps"]] == ["ok", "exec_failed", "ok"]
    assert out["replies"] == [NO_CLOUD_REPLY.format("幫我整理一下桌面")]
    assert (time.perf_counter() - t) * 1000 < 100


def test_circuit_breaker_skips_second_slow_segment(cloud, sh, runner):
    cloud.reply = urllib.error.URLError("refused")
    out = r.process_voice_command("幫我整理桌面，靜音，幫我整理資料夾")
    assert [s["kind"] for s in out["steps"]] == ["slow", "fast", "slow"]
    assert len(cloud.requests) == 1  # 第二個 slow 段直接熔斷，不再等待
    assert [s["status"] for s in out["steps"]] == ["exec_failed", "ok", "exec_failed"]
    assert sh == [MUTE(True)] and runner.tasks == []


@pytest.fixture
def ambiguous_apps(monkeypatch):
    monkeypatch.setitem(r.MAC_APP_ALIASES, "slackapp1", "Slack One")
    monkeypatch.setitem(r.MAC_APP_ALIASES, "slackapp2", "Slack Two")


def test_fallback_runs_fast_candidate_without_cloud(sh, ambiguous_apps):
    out = r.process_voice_command("開 slackapp，把音量調到30")
    assert sh == [APP("Slack One"), VOL(30)]
    assert out["steps"][0]["status"] == "fallback"
    assert "slackapp→Slack One" in out["steps"][0]["logs"][0]


def test_fallback_keeps_the_unmatched_clause_in_one_reply(sh, ambiguous_apps):
    """同一段裡有候選的執行候選，其餘合成一則固定句"""
    out = r.process_voice_command("開 slackapp，今天好累喔，陪我聊聊")
    assert sh == [APP("Slack One")] and out["replies"] == [NO_CLOUD_REPLY.format("今天好累喔，陪我聊聊")]
    assert out["steps"][0]["status"] == "fallback"


def test_fallback_never_runs_guarded_sentence(sh, ambiguous_apps):
    out = r.process_voice_command("不要開 slackapp")
    assert sh == [] and out["steps"][0]["status"] == "exec_failed"
    assert out["replies"] == [NO_CLOUD_REPLY.format("不要開 slackapp")]


def test_candidate_not_used_when_the_cloud_is_up(cloud, sh, runner, ambiguous_apps):
    """有雲端時，歧義句交給 Agent 判斷，不走 Fast 候選"""
    cloud.reply = Script(agent=[[tc("control_mac_app", '{"app_name":"Slack Two","action":"open"}')]])
    out = r.process_voice_command("開 slackapp")
    assert sh == [] and out["steps"][0]["kind"] == "slow"
    runner.finish()
    assert sh == [APP("Slack Two")]


# ---------- B6：多段意圖 ----------
def test_open_editor_then_project(sh, projects):
    r.process_voice_command("開vscode，開mac_ai_control專案")
    assert sh == [APP(VSCODE), ["open", "-a", VSCODE, str(projects / "mac_ai_control")]]


def test_project_uses_the_editor_opened_earlier(sh, projects):
    r.process_voice_command("開 cursor，開 mac_ai_control 專案")
    assert sh == [APP("Cursor"), ["open", "-a", "Cursor", str(projects / "mac_ai_control")]]


def test_unknown_project_is_reported_not_guessed(sh, projects):
    out = r.process_voice_command("開 nosuchproj 專案")
    assert sh == []
    assert out["steps"][0]["status"] == "exec_failed"
    assert "找不到專案" in out["steps"][0]["logs"][0] and "mac_ai_control" in out["steps"][0]["logs"][0]


def test_open_project_missing_path(sh, monkeypatch, tmp_path):
    monkeypatch.setitem(r.LEXICON, "projects", [{"name": "ghost", "aliases": [], "path": str(tmp_path / "ghost")}])
    monkeypatch.setattr(lexicon, "PROJECT_ROOTS", [])
    assert r.open_project("ghost").startswith("❌ 專案路徑不存在")
    assert sh == []


# 看畫面由背景 Agent 執行：等頁面載入只看任務自己開的頁面（任務有自己的 ExecContext，不沿用這一句剛開的瀏覽器）
OPEN_AND_LOOK = [tc("web_search_or_open_url", '{"query":"台北天氣"}'), tc("read_screen")]


def _open_and_look(cloud, runner):
    cloud.reply = script = Script(agent=[OPEN_AND_LOOK], answer=["天氣：晴，氣溫 25 度"])
    r.process_voice_command("想知道網頁上的台北天氣長怎樣")
    runner.finish()
    (task,) = runner.tasks
    return script, task


def test_browse_search_then_read_screen(cloud, monkeypatch, tmp_path, runner):
    s = Screen(monkeypatch, tmp_path, loading_seq=("true", "true", "false"))
    script, task = _open_and_look(cloud, runner)
    assert s.calls[0] == SEARCH("台北天氣")
    # 查一次預設瀏覽器視窗；沒有視窗，退回整個螢幕
    assert s.names[-4:] == ["osascript", "screencapture", "sips", "sips"]
    assert s.calls[-4][:3] == ["osascript", "-l", "JavaScript"]
    assert s.calls[-3][:3] == ["screencapture", "-x", "-m"]
    assert s.calls[-2][:3] == ["sips", "-Z", "1280"]
    (vision,) = script.bodies["answer"]
    assert "tools" not in vision
    assert vision["messages"][-1]["content"][0]["image_url"]["url"] == "data:image/jpeg;base64," + base64.b64encode(b"SMALL").decode()
    assert task.state == "succeeded" and task.extra["reply"] == "天氣：晴，氣溫 25 度"
    assert list(tmp_path.glob("macvoice_*")) == []  # 暫存檔已刪除
    assert {"wait_ms", "capture_ms", "resize_ms", "vision_cloud"} <= set(task.extra["ctx"].step)


@pytest.mark.parametrize("browser, waits", [("Google Chrome", 0.3 * 2), ("Safari", screen_tools.PAGE_FIXED_WAIT_S - 0.5)])
def test_read_screen_waits_for_the_page_it_just_opened(cloud, monkeypatch, tmp_path, browser, waits):
    """Chrome 輪詢 loading 到載完；其他瀏覽器查不到載入狀態，固定等待"""
    s = Screen(monkeypatch, tmp_path, loading_seq=("true", "true", "false"))
    ctx = exec_context.ExecContext(utterance="看畫面", last_browser=browser, page_pending={"t": time.monotonic()})
    cloud.reply = Script(answer=["晴"])
    assert r.read_screen(ctx).startswith("✅") and sum(s.sleeps) >= waits and ctx.page_pending is None
    assert sum("loading of active tab" in " ".join(c) for c in s.calls) == (3 if browser == "Google Chrome" else 0)


def test_read_screen_without_page_does_not_wait(cloud, monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path)
    cloud.reply = Script(answer=["晴"])
    assert r.read_screen(exec_context.ExecContext(utterance="辨識這頁")).startswith("✅")
    assert s.names == ["osascript", "screencapture", "sips", "sips"] and s.sleeps == []  # osascript＝查瀏覽器視窗


def test_read_screen_reports_capture_failure(cloud, monkeypatch, tmp_path):
    Screen(monkeypatch, tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1 if cmd[0] == "screencapture" else 0, "", "no permission"))
    result = r.read_screen(exec_context.ExecContext(utterance="辨識這頁"))
    assert result.startswith("❌ 截圖失敗") and "螢幕錄製" in result and cloud.requests == []
    assert list(tmp_path.glob("macvoice_*")) == []


def test_read_screen_traditionalizes_reply(cloud, monkeypatch, tmp_path):
    Screen(monkeypatch, tmp_path)
    cloud.reply = Script(answer=["这个网页在显示天气"])
    assert r.read_screen().endswith("：這個網頁在顯示天氣")


def test_failed_browser_skips_dependent_steps(monkeypatch, sh):
    sh.fail(APP(CHROME))
    forbid_cloud(monkeypatch)
    out = r.process_voice_command("開google，搜尋台北天氣")
    assert [s["status"] for s in out["steps"]] == ["exec_failed", "skipped"]
    assert sh == [APP(CHROME)]  # 搜尋沒有執行


def test_failed_browser_does_not_block_unrelated_steps(sh):
    sh.fail(APP(CHROME))
    out = r.process_voice_command("開 Chrome，把音量調到30，靜音")
    assert [s["status"] for s in out["steps"]] == ["exec_failed", "ok", "ok"]
    assert sh[1:] == [VOL(30), MUTE(True)]


def test_failed_editor_skips_project(sh, projects):
    sh.fail(APP(VSCODE))
    out = r.process_voice_command("開vscode，開mac_ai_control專案")
    assert [s["status"] for s in out["steps"]] == ["exec_failed", "skipped"]
    assert sh == [APP(VSCODE)]


def test_agent_search_uses_the_default_browser(cloud, sh, runner):
    """Agent 的任務有自己的 ExecContext：不沿用這一句剛開的瀏覽器"""
    cloud.reply = Script(agent=[[tc("web_search_or_open_url", '{"query":"台北天氣"}')]])
    r.process_voice_command("開 Safari，今天台北天氣會很熱嗎")
    runner.finish()
    assert sh == [APP("Safari"), SEARCH("台北天氣")]


def test_llm_cannot_pass_browser_argument():
    assert r.validate_tool_call("web_search_or_open_url", {"query": "x", "browser": "Safari"})[1]


# ---------- B7：計時結構 ----------
def test_timing_structure(cloud, sh, runner):
    out = r.process_voice_command("開 Chrome，螢幕太亮了，還有今天台北天氣會很熱嗎，靜音")
    assert set(out) == {"stages", "steps", "replies", "total_ms", "expand"}
    assert set(out["stages"]) == {"normalize_ms", "split_ms", "match_ms"}
    assert all(v >= 0 for v in out["stages"].values())
    assert [s["kind"] for s in out["steps"]] == ["fast", "slow", "fast"]
    assert all(s["status"] == "ok" and s["ms"] >= 0 for s in out["steps"])
    fast, slow, _ = out["steps"]
    assert fast["match"] == {"confidence": "exact", "note": ""} and len(fast["exec_ms"]) == 1
    assert "cloud" not in fast and "llm_ms" not in fast
    assert slow["cloud"]["status"] == "ok" and 0 <= slow["llm_ms"] <= slow["ms"] and "exec_ms" not in slow  # 前景只聊天，沒有執行工具
    assert out["total_ms"] >= sum(s["ms"] for s in out["steps"])


def test_compound_match_records_one_exec_time_per_action(sh):
    out = r.process_voice_command("開 google 搜尋台北天氣")
    assert len(out["steps"]) == 1 and len(out["steps"][0]["exec_ms"]) == 2


PERF_CORPUS = [
    "開 Chrome", "打開chrome吧", "請幫我把 Chrome 打開", "音量調到 五十", "把螢幕調暗一點", "開 chorme",
    "開 google 搜尋台北天氣", "開vscode，開mac_ai_control專案", "我昨天打開 Chrome", "今天心情不錯",
    "幫我打开谷哥浏览器，然后把声音调到五十", "辨識這頁",
]


def test_front_stages_are_fast():
    """normalize＋split＋match（Fast Path 的決策時間）：12 句 × 20 次 = 240 個樣本，p95 < 5 ms"""
    matcher = r.FastPathMatcher()
    samples = []
    for _ in range(20):
        for text in PERF_CORPUS:
            t = time.perf_counter()
            for clause in matcher.split_clauses(r.normalize_utterance(text)):
                matcher.match(clause)
            samples.append((time.perf_counter() - t) * 1000)
    samples.sort()
    p50, p95 = statistics.median(samples), samples[int(len(samples) * 0.95) - 1]
    print(f"\nnormalize+split+match: p50={p50:.3f}ms p95={p95:.3f}ms max={samples[-1]:.3f}ms (n={len(samples)})")
    assert len(samples) >= 200 and p95 < 5.0


# ---------- B8：聊天 ----------
def test_cloud_reply_is_traditionalized(cloud, sh, runner):
    cloud.reply = Script(chat=["这是浏览器，请打开设置"])
    assert r.process_voice_command("今天心情不錯")["replies"] == ["這是瀏覽器，請打開設定"]


def test_mixed_action_and_question(cloud, sh, runner):
    cloud.reply = script = Script(chat=["Python 是程式語言"])
    out = r.process_voice_command("開 Chrome，順便告訴我 Python 是什麼")
    assert sh == [APP(CHROME)] and [s["kind"] for s in out["steps"]] == ["fast", "slow"]
    assert out["replies"] == ["Python 是程式語言"] and [t.intent for t in runner.tasks] == ["告訴我 Python 是什麼"]
    assert len(script.bodies["chat"]) == 1


def test_hanging_command_times_out_instead_of_blocking(monkeypatch):
    """osascript 卡在授權對話框時，_run 逾時回報失敗，不讓整條流程卡住"""
    def hang(cmd, **kw):
        assert kw["timeout"] == 0.1
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    ok, msg = proc._run(["osascript", "-e", "x"], timeout=0.1)
    assert ok is False and "逾時" in msg


@pytest.mark.parametrize("call", [
    lambda: system_tools.control_mac_app("Safari"),
    lambda: system_tools.control_mac_app("Safari", "quit"),
    lambda: system_tools.set_system_volume(level=30),
    lambda: system_tools.set_system_volume(mute=True),
    lambda: system_tools.adjust_screen_brightness("up"),
    lambda: browser_tools.web_search_or_open_url("天氣"),
    lambda: system_tools.system_power_action("toggle_dark_mode"),
    lambda: system_tools.system_power_action("dark_mode_on"),
    lambda: system_tools.system_power_action("sleep"),
    lambda: system_tools.system_power_action("lock_screen"),
])
def test_plain_actions_have_timeout_and_report_failure(monkeypatch, call):
    """2026-11-26：一般動作的 open／osascript／pmset 也有上限（EXTERNAL_TIMEOUT_S），卡住回 ❌ 而不是一直擋住 command_worker"""
    def hang(cmd, **kw):
        assert kw["timeout"] == config.EXTERNAL_TIMEOUT_S
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    assert call().startswith("❌")


def test_page_poll_timeout_does_not_block_read_screen(cloud, monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path)
    real_run = s.run

    def run(cmd, **kw):
        if cmd[0] == "osascript":
            assert kw["timeout"] == config.POLL_TIMEOUT_S
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return real_run(cmd, **kw)

    monkeypatch.setattr(subprocess, "run", run)
    cloud.reply = Script(answer=["晴"])
    ctx = exec_context.ExecContext(utterance="辨識這頁", last_browser="Google Chrome", page_pending={"t": time.monotonic()})
    assert r.read_screen(ctx) == "✅ 畫面內容（整個螢幕）：晴"  # 輪詢失敗就直接截圖


# ---------- Agent 回傳畸形內容時不得崩潰 ----------
@pytest.mark.parametrize("tool_calls", [
    [None],
    ["not a dict"],
    [{"type": "function"}],
    [{"function": "x"}],
    [{"function": {"arguments": "{}"}}],            # 缺 name
    [{"function": {"name": "rm_rf", "arguments": "{}"}}],
])
def test_malformed_tool_calls_are_rejected_not_crashed(cloud, sh, runner, tool_calls):
    plan = {"tool_calls": tool_calls}
    cloud.reply = Script(agent=[plan, plan])
    r.process_voice_command("幫我整理一下桌面")
    runner.finish()
    (task,) = runner.tasks
    assert sh == [] and task.calls == [] and task.state == "failed" and task.extra["fail_reason"] == "rejected"


def test_missing_command_is_reported_not_raised(monkeypatch):
    def boom(cmd, **kw):
        raise FileNotFoundError(2, "No such file or directory", cmd[0])

    monkeypatch.setattr(subprocess, "run", boom)
    assert r.control_mac_app("Notes").startswith("❌")
    out = r.process_voice_command("開 Safari，把音量調到30")
    assert [s["status"] for s in out["steps"]] == ["exec_failed", "exec_failed"]
