"""多段意圖與執行回報：失敗如實回報、LLM 保護（逾時／熔斷／補救）、多步依賴、計時結構、chat call"""
import base64
import io
import socket
import statistics
import subprocess
import time
import urllib.error
import urllib.request

import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router import slow_path
from mac_ai.router.exec import browser_tools, exec_context, screen_tools, system_tools
from mac_ai.router.llm import llm_client
from mac_ai.router.macos import proc
from mac_ai.router.text import lexicon
from support.expect import APP, CHROME, MUTE, SEARCH, VOL, VSCODE
from support.fakes.cloud_script import Script
from support.fakes.llm import FakeLLM, forbid_llm, llm_always, tc
from support.real import REAL_URLOPEN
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


# ---------- B5：LLM 保護 ----------
def test_llm_down_other_steps_still_run(sh):
    t = time.perf_counter()
    out = r.process_voice_command("開 Chrome，幫我整理一下桌面，把音量調到30")
    assert sh == [APP(CHROME), VOL(30)]
    assert [s["status"] for s in out["steps"]] == ["ok", "llm_unavailable", "ok"]
    assert any("這句沒有處理" in m and "幫我整理一下桌面" in m for m in out["replies"])
    assert (time.perf_counter() - t) * 1000 < 100


def test_llm_timeout_ends_within_budget(monkeypatch, sh):
    """連得上但不回應的 server：逾時設 0.5 s，該段必須在 0.7 s 內結束"""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        monkeypatch.setattr(llm_client, "MLX_VLM_URL", f"http://127.0.0.1:{srv.getsockname()[1]}")
        monkeypatch.setattr(slow_path, "PLAN_TIMEOUT_S", 0.5)
        monkeypatch.setattr(urllib.request, "urlopen", REAL_URLOPEN)
        out = r.process_voice_command("幫我整理一下桌面")
    finally:
        srv.close()
    step = out["steps"][0]
    assert step["status"] == "llm_unavailable"
    assert 400 <= step["ms"] < 700, step["ms"]


def test_circuit_breaker_skips_second_llm_segment(monkeypatch, sh):
    calls = []

    def down(*a, **kw):
        calls.append(1)
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(llm_client, "_chat", down)
    out = r.process_voice_command("幫我整理桌面，靜音，幫我整理資料夾")
    assert [s["kind"] for s in out["steps"]] == ["slow", "fast", "slow"]
    assert len(calls) == 1  # 第二個 S 段直接熔斷，不再等待
    assert [s["status"] for s in out["steps"]] == ["llm_unavailable", "ok", "llm_unavailable"]
    assert sh == [MUTE(True)]


def test_breaker_reopens_after_cooldown(monkeypatch):
    monkeypatch.setattr(llm_client, "_chat", lambda *a, **kw: (_ for _ in ()).throw(urllib.error.URLError("x")))
    with pytest.raises(r.LLMUnavailable):
        llm_client._llm([], timeout=1)
    llm_always(monkeypatch, {"content": "ok"})
    with pytest.raises(r.LLMUnavailable, match="熔斷"):
        llm_client._llm([], timeout=1)
    llm_client._llm_down_until = time.monotonic() - 1  # 冷卻結束
    assert llm_client._llm([], timeout=1) == {"content": "ok"}


@pytest.mark.parametrize("body", [b'{"nochoices": 1}', b"not json", b'{"choices": []}'])
def test_malformed_response_is_llm_error_and_does_not_trip_breaker(monkeypatch, sh, body):
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: calls.append(1) or io.BytesIO(body))
    out = r.process_voice_command("幫我整理桌面，靜音，幫我整理資料夾")
    assert [s["status"] for s in out["steps"]] == ["llm_error", "ok", "llm_error"]
    assert len(calls) == 2  # 格式錯誤不熔斷，第二段仍會嘗試
    assert sh == [MUTE(True)]


def test_http_500_is_llm_error(monkeypatch, sh):
    def boom(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 500, "err", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    out = r.process_voice_command("幫我整理桌面")
    assert out["steps"][0]["status"] == "llm_error"
    assert any("HTTP 500" in m for m in out["replies"])


@pytest.fixture
def ambiguous_apps(monkeypatch):
    monkeypatch.setitem(r.MAC_APP_ALIASES, "slackapp1", "Slack One")
    monkeypatch.setitem(r.MAC_APP_ALIASES, "slackapp2", "Slack Two")


def test_fallback_runs_fast_candidate_when_llm_down(sh, ambiguous_apps):
    out = r.process_voice_command("開 slackapp，把音量調到30")
    assert sh == [APP("Slack One"), VOL(30)]
    assert out["steps"][0]["status"] == "fallback"
    assert "slackapp→Slack One" in out["steps"][0]["logs"][0]


def test_fallback_never_runs_guarded_sentence(sh, ambiguous_apps):
    out = r.process_voice_command("不要開 slackapp")
    assert sh == []
    assert out["steps"][0]["status"] == "ok"  # 否定句（G1）根本不呼叫 LLM，所以 LLM 不可用也沒有影響
    assert out["steps"][0]["logs"][0] == "🛡️ 這句是否定或敘述，不執行任何電腦操作"
    assert out["replies"] == ["好，我沒有執行任何動作。"]


def test_candidate_not_used_when_llm_is_up(monkeypatch, sh, ambiguous_apps):
    """LLM 可用時，歧義句交給 LLM 判斷，不走 Fast 候選"""
    monkeypatch.setattr(llm_client, "_chat", lambda messages, **kw: {"tool_calls": [
        tc("control_mac_app", '{"app_name":"Slack Two","action":"open"}')]})
    out = r.process_voice_command("開 slackapp")
    assert sh == [APP("Slack Two")] and out["steps"][0]["kind"] == "slow"


def test_warmup_failure_does_not_raise(capsys):
    assert r.warmup_llm() is None
    assert "暖機失敗" in capsys.readouterr().out


def test_warmup_success_returns_seconds(monkeypatch):
    llm_always(monkeypatch, {"content": "hi"})
    assert r.warmup_llm() >= 0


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


@pytest.mark.parametrize("text", [
    "開google，搜尋台北天氣，辨識這頁",
    "開 google 搜尋台北天氣 然後辨識這頁",
])
def test_browse_search_then_read_screen(monkeypatch, tmp_path, text):
    s = Screen(monkeypatch, tmp_path, loading_seq=("true", "true", "false"))
    out = r.process_voice_command(text)
    assert s.calls[:2] == [APP(CHROME), SEARCH("台北天氣", CHROME)]
    # 輪詢 3 次後才截圖；說「這頁」會先查前景瀏覽器視窗（這裡沒有視窗，退回整個螢幕）
    assert s.names == ["open", "open", "osascript", "osascript", "osascript", "osascript", "screencapture", "sips"]
    assert s.calls[5][:3] == ["osascript", "-l", "JavaScript"]
    assert s.calls[6][:3] == ["screencapture", "-x", "-m"]
    assert s.calls[7][:3] == ["sips", "-Z", "1280"]
    # VL 請求：不帶 tools、max_tokens 256、含縮圖的 data URI
    (messages, kw), = s.vl_messages
    assert kw["tools"] is False and kw["max_tokens"] == 256 and kw["timeout"] == config.VISION_TIMEOUT_S
    image = messages[-1]["content"][0]["image_url"]["url"]
    assert image == "data:image/png;base64," + base64.b64encode(b"SMALL").decode()
    assert out["replies"] == ["天氣：晴，氣溫 25 度"]
    assert all(st["status"] == "ok" for st in out["steps"])
    assert list(tmp_path.glob("macvoice_*")) == []  # 暫存檔已刪除
    last = out["steps"][-1]
    assert {"wait_ms", "capture_ms", "resize_ms", "vl_ms"} <= set(last)


def test_read_screen_waits_fixed_time_for_non_chrome(monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path)
    r.process_voice_command("開 Safari，搜尋台北天氣，辨識這頁")
    assert not any("loading of active tab" in " ".join(c) for c in s.calls)  # Safari 無法查載入狀態
    assert sum(s.sleeps) >= screen_tools.PAGE_FIXED_WAIT_S - 0.5


def test_read_screen_without_page_does_not_wait(monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path)
    out = r.process_voice_command("辨識這頁")
    assert s.names == ["osascript", "screencapture", "sips"] and s.sleeps == []  # osascript＝查瀏覽器視窗
    assert out["replies"] == ["天氣：晴，氣溫 25 度"]


def test_read_screen_cleans_tmp_when_vl_fails(monkeypatch, tmp_path):
    Screen(monkeypatch, tmp_path, vl_reply=urllib.error.URLError("down"))
    out = r.process_voice_command("辨識這頁")
    assert out["steps"][0]["status"] == "llm_unavailable"
    assert out["replies"] == []
    assert list(tmp_path.glob("macvoice_*")) == []


def test_read_screen_reports_capture_failure(monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1 if cmd[0] == "screencapture" else 0, "", "no permission"))
    out = r.process_voice_command("辨識這頁")
    assert out["steps"][0]["status"] == "exec_failed"
    assert "螢幕錄製" in out["steps"][0]["logs"][0] and s.vl_messages == []
    assert list(tmp_path.glob("macvoice_*")) == []


def test_read_screen_traditionalizes_reply(monkeypatch, tmp_path):
    Screen(monkeypatch, tmp_path, vl_reply="这个网页在显示天气")
    assert r.process_voice_command("辨識這頁")["replies"] == ["這個網頁在顯示天氣"]


def test_failed_browser_skips_dependent_steps(monkeypatch, sh):
    sh.fail(APP(CHROME))
    forbid_llm(monkeypatch)
    out = r.process_voice_command("開google，搜尋台北天氣，辨識這頁")
    assert [s["status"] for s in out["steps"]] == ["exec_failed", "skipped", "skipped"]
    assert sh == [APP(CHROME)]  # 搜尋、截圖都沒有執行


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


def test_llm_search_uses_browser_opened_earlier(monkeypatch, sh):
    monkeypatch.setattr(llm_client, "_chat", lambda messages, **kw: {"tool_calls": [
        tc("web_search_or_open_url", '{"query":"台北天氣"}')]})
    r.process_voice_command("開 Safari，今天台北天氣會很熱嗎")
    assert sh == [APP("Safari"), SEARCH("台北天氣", "Safari")]


def test_llm_cannot_pass_browser_argument():
    assert r.validate_tool_call("web_search_or_open_url", {"query": "x", "browser": "Safari"})[1]


# ---------- B7：計時結構 ----------
def test_timing_structure(monkeypatch, sh):
    def fake(messages, **kw):
        kw["meta"].update(prefill_ms=100.0, decode_ms=50.0, prompt_n=600, cache_n=500, predicted_n=20)
        return {"tool_calls": [tc("adjust_screen_brightness", '{"direction":"down","steps":3}'),
                               tc("web_search_or_open_url", '{"query":"台北天氣"}')]}

    monkeypatch.setattr(llm_client, "_chat", fake)
    out = r.process_voice_command("開 Chrome，螢幕太亮了，還有今天台北天氣會很熱嗎，靜音")
    assert set(out) == {"stages", "steps", "replies", "total_ms", "expand"}
    assert out["expand"] == "complex"  # 4 個動作
    assert set(out["stages"]) == {"normalize_ms", "split_ms", "match_ms"}
    assert all(v >= 0 for v in out["stages"].values())
    assert [s["kind"] for s in out["steps"]] == ["fast", "slow", "fast"]
    assert all(s["status"] == "ok" and s["ms"] >= 0 for s in out["steps"])
    fast, slow, _ = out["steps"]
    assert fast["match"] == {"confidence": "exact", "note": ""} and len(fast["exec_ms"]) == 1
    assert "llm" not in fast and "llm_ms" not in fast
    assert slow["llm"]["prefill_ms"] == 100.0 and slow["llm"]["cache_n"] == 500
    assert slow["llm"]["overhead_ms"] == pytest.approx(max(0.0, slow["llm_ms"] - 150.0))  # llm_ms − prefill − decode，不為負
    assert slow["validate_ms"] >= 0 and len(slow["exec_ms"]) == 2
    assert 0 <= slow["llm_ms"] <= slow["ms"]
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


# ---------- B8：聊天交給雲端，本機不聊天（ADR 0037）----------
def test_chat_reply_escalates_to_the_cloud_without_a_local_chat_call(monkeypatch, sh, cloud):
    llm = FakeLLM(plan=[tc("chat_reply", "{}")], chat="不該出現").install(monkeypatch)
    cloud.reply = {"content": "Python 是一種程式語言"}
    out = r.process_voice_command("Python 是什麼")
    (plan_kw,) = llm.kws
    assert plan_kw.get("tools", True) is True and plan_kw["max_tokens"] == 192 and llm.chats == []
    assert "使用者剛剛說：「Python 是什麼」。" in cloud.requests[0]["messages"][1]["content"]  # 原句送前景 Chat
    assert out["replies"] == ["Python 是一種程式語言"] and out["steps"][0]["status"] == "ok" and sh == []


def test_content_only_also_escalates(monkeypatch, sh, cloud, runner):
    llm = FakeLLM(plan="（規劃呼叫的文字，不採用）", chat="不該出現").install(monkeypatch)
    cloud.reply = {"content": "你好呀"}
    out = r.process_voice_command("今天心情不錯")
    assert llm.chats == [] and out["replies"] == ["你好呀"] and "規劃呼叫的文字" not in " ".join(out["replies"])


def test_cloud_reply_is_traditionalized(monkeypatch, sh, cloud, runner):
    FakeLLM(plan={}).install(monkeypatch)
    cloud.reply = {"content": "这是浏览器，请打开设置"}
    assert r.process_voice_command("今天心情不錯")["replies"] == ["這是瀏覽器，請打開設定"]


def test_mixed_action_and_question(monkeypatch, sh, cloud):
    llm = FakeLLM(plan=[tc("chat_reply", "{}")]).install(monkeypatch)
    cloud.reply = {"content": "Python 是程式語言"}
    out = r.process_voice_command("開 Chrome，順便告訴我 Python 是什麼")
    assert sh == [APP(CHROME)]  # Chrome 只開一次（後段沒有動作詞，走不帶工具的前景 Chat）
    assert [s["kind"] for s in out["steps"]] == ["fast", "slow"] and "tools" not in cloud.requests[0]
    assert llm.texts == ["告訴我 Python 是什麼"]
    assert out["replies"] == ["Python 是程式語言"]


def test_duplicate_chat_reply_calls_the_cloud_once(monkeypatch, sh, cloud):
    FakeLLM(plan=[tc("chat_reply", "{}"), tc("chat_reply", "{}")]).install(monkeypatch)
    cloud.reply = {"content": "這是回覆"}
    out = r.process_voice_command("Python 是什麼")
    assert len(cloud.requests) == 1 and out["replies"] == ["這是回覆"]


def test_tools_and_chat_run_in_listed_order_without_cloud(monkeypatch, sh, installed_apps):
    installed_apps({"slack": "Slack"})
    FakeLLM(plan=[tc("control_mac_app", '{"app_name":"Slack","action":"open"}'), tc("chat_reply", "{}")]).install(monkeypatch)
    r.process_voice_command("我想用 Slack 聊天並且跟我說聲嗨")
    assert sh == [APP("Slack")]


def test_tools_with_chat_reply_go_to_the_agent_with_cloud(monkeypatch, sh, installed_apps, cloud, runner):
    installed_apps({"slack": "Slack"})
    FakeLLM(plan=[tc("control_mac_app", '{"app_name":"Slack","action":"open"}'), tc("chat_reply", "{}")]).install(monkeypatch)
    cloud.reply = Script(agent=[[tc("control_mac_app", {"app_name": "Slack", "action": "open"})]], chat=["嗨～", "Slack 開了"])
    out = r.process_voice_command("我想用 Slack 聊天並且跟我說聲嗨")
    assert sh == [] and out["replies"] == ["嗨～"]  # 本機選了 chat_reply：整份不執行（計畫 2026-12-15 §3.1）
    runner.finish()
    assert sh == [APP("Slack")]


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
        assert kw["timeout"] == exec_context.EXTERNAL_TIMEOUT_S
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    assert call().startswith("❌")


def test_page_poll_timeout_does_not_block_read_screen(monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path)
    real_run = s.run

    def run(cmd, **kw):
        if cmd[0] == "osascript":
            assert kw["timeout"] == exec_context.POLL_TIMEOUT_S
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return real_run(cmd, **kw)

    monkeypatch.setattr(subprocess, "run", run)
    out = r.process_voice_command("開google，搜尋台北天氣，辨識這頁")
    assert [st["status"] for st in out["steps"]] == ["ok", "ok", "ok"]  # 輪詢失敗就直接截圖
    assert out["replies"]


# ---------- LLM 回傳畸形內容時不得崩潰 ----------
@pytest.mark.parametrize("tool_calls", [
    [None],
    ["not a dict"],
    [{"type": "function"}],
    [{"function": "x"}],
    [{"function": {"arguments": "{}"}}],            # 缺 name
    [{"function": {"name": "rm_rf", "arguments": "{}"}}],
])
def test_malformed_tool_calls_are_rejected_not_crashed(monkeypatch, sh, tool_calls):
    llm_always(monkeypatch, {"tool_calls": tool_calls})
    out = r.process_voice_command("幫我整理一下桌面")
    assert sh == []
    assert out["steps"][0]["status"] == "rejected"
    assert out["steps"][0]["logs"][0].startswith("⚠️ 已拒絕")


def test_missing_command_is_reported_not_raised(monkeypatch):
    def boom(cmd, **kw):
        raise FileNotFoundError(2, "No such file or directory", cmd[0])

    monkeypatch.setattr(subprocess, "run", boom)
    assert r.control_mac_app("Notes").startswith("❌")
    out = r.process_voice_command("開 Safari，把音量調到30")
    assert [s["status"] for s in out["steps"]] == ["exec_failed", "exec_failed"]
