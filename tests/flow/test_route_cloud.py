"""三層路由（雲端與本機 LLM 皆為假，ADR 0037）：沒金鑰＝只有本機、熱路徑不碰雲端、G1、本機先＋需要才升級、工具名稱封鎖、同一套驗證、
雲端失敗不改用本機聊天、金鑰不外洩、記錄欄位、記憶、對象守門、看畫面、開網站；升級後的前景開場＋背景 Agent（v1.0，計畫 v1_0_chat_agent §3）"""
import io
import json
import urllib.error

import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.assistant import command_record
from mac_ai.router import cloud_client, memory, slow_path
from mac_ai.router.exec_context import ExecContext
from mac_ai.stt import completeness
from support.clock import Clock
from support.cloud import KEY
from support.cloud_script import Script
from support.llm import FakeLLM, tc
from support.screen import Screen

BRIGHT = "螢幕太亮了眼睛好痛"  # Fast Path 未命中（route_corpus 驗證過），會交給 Slow Path
# 疑似產品 bug（2026-12-11，見回報）：Agent 的查與開只認原句明說要開（打開、開啟、點開、開來看、開起來）；「找／去／在這裡找」的搜尋沒有搜尋金鑰時被拒。
# 產品行為由使用者決定，這裡不改斷言，先標 xfail(strict=True)，修好後會 XPASS 提醒拿掉標記
AGENT_OPEN_GAP = pytest.mark.xfail(strict=True, reason="2026-12-11 疑似產品 bug：Agent 查與開只認明說要開的句子，「找／去／在這裡找」的搜尋被拒")
EXPLICIT_OPEN_GAP = pytest.mark.xfail(strict=True, reason="2026-12-11 疑似產品 bug：explicit_open 把 open_cue 單字（網頁、網站、顯示…）也算明說要開，糾正句會繞過搜尋意圖守門")
CLAIM = __import__("re").compile(r"已(?:經)?(?:為你|幫你)?(?:鎖定|睡眠|關閉|關掉|開啟|打開|調整|調到)")  # 完成宣稱（同 slow_path 的 claims_done 精神）


def http_error(code, body=b""):
    return urllib.error.HTTPError("https://cloud.test", code, "err", {}, io.BytesIO(body))


@pytest.fixture
def local(monkeypatch):
    """假本機 LLM：local.plan 是規劃請求（帶 tools）要回的 message（預設只有文字＝沒選工具，會升級到雲端）；chat 請求回「本機聊天」（不該發生）。
    local.calls 記錄每次的 messages"""
    return FakeLLM(plan={"content": "本機回覆"}, chat="本機聊天").install(monkeypatch)


# ---------- 沒有金鑰＝現狀 ----------
def test_without_key_slow_path_is_exactly_the_local_path(local, sh):
    local.plan = {"tool_calls": [tc("adjust_screen_brightness", {"direction": "down", "steps": 3})]}
    out = r.process_voice_command(BRIGHT)
    (step,) = out["steps"]
    assert step["route"] == "local" and "cloud" not in step
    messages, = local.calls
    assert messages[0] == {"role": "system", "content": slow_path.SYSTEM_PROMPT} and "最近對話" not in messages[1]["content"]
    assert any("osascript" == c[0] for c in sh)


# ---------- Fast Path／熱路徑不碰雲端 ----------
def test_fast_path_and_completeness_never_call_cloud(cloud, local, sh):
    out = r.process_voice_command("打開小算盤，音量調到 30")
    assert [s["kind"] for s in out["steps"]] == ["fast", "fast"]
    from support.typo_corpus import CASES
    for _, text, _, _ in CASES:
        completeness.classify(text)
    assert cloud.requests == [] and local.calls == []


# ---------- G1：本機 LLM 不送；有雲端只聊天，工具一律不執行（ADR 0037）----------
@pytest.mark.parametrize("text", ["不要鎖定螢幕", "我不想鎖定螢幕", "剛剛鎖定螢幕了", "別存擋", "不要關閉試窗"])
def test_negative_and_narrative_sentences_never_reach_the_local_model_or_run_tools(cloud, local, sh, native_calls, text):
    cloud.reply = {"tool_calls": [tc("system_power_action", {"action": "lock_screen"})]}
    out = r.process_voice_command(text)
    assert len(cloud.requests) == 1 and local.calls == [] and out["replies"] == [slow_path.NO_ACTION_REPLY]
    assert [c for c in sh if c[0] in ("open", "osascript")] == [] and native_calls == []


# ---------- 雲端規劃（背景 Agent）：同一套驗證 ----------
def test_cloud_plan_runs_same_commands_as_local_plan(cloud, local, sh, runner):
    call = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})
    cloud.reply = script = Script(agent=[[call]], chat=["哼，交給本座"])
    out = r.process_voice_command(BRIGHT)
    assert out["steps"][0]["route"] == "agent" and len(local.calls) == 1  # 本機沒選工具 → 升級 → 背景任務＋前景開場
    assert out["replies"] == ["哼，交給本座"] and sh == []  # 前景只開場，工具在背景執行
    runner.finish()
    cloud_cmds = list(sh)
    (task,) = runner.tasks
    assert task.kind == "succeeded" and [n for n, _, ok in task.calls if ok] == ["adjust_screen_brightness"]
    sh.clear()
    local.plan = {"tool_calls": [call]}  # 本機選了同一個呼叫：本機做完、不上雲端
    r.process_voice_command(BRIGHT)
    assert sh == cloud_cmds and cloud_cmds and len(script.bodies["agent"]) == 1


@pytest.mark.parametrize("calls", [
    [tc("rm_rf", {})],
    [tc("control_mac_app", {"app_name": "FooBarApp", "action": "open"})],
    [tc("set_system_volume", {"level": 30, "bogus": 1})],
    [tc("front_action", {"id": "rm_everything"})],      # 雲端可用，但 id 必須是詞庫常用功能
    [tc("front_action", {"id": "close_window", "fallback": [["control_mac_app", {"app_name": "Safari", "action": "quit"}]]})],  # fallback 只給 Fast Path
    [tc("front_action", {"id": "terminal_new_tab"})],   # 沒有說法的內部 id 不給雲端
    [tc("site_search", {"query": ""})],
    [tc("context_search", {"query": "x"})],             # 本機工具名稱：雲端看不到
    [tc("find_file", {"query": "x"})],
])
def test_cloud_tool_calls_pass_the_same_trust_boundary(cloud, sh, runner, calls):
    cloud.reply = Script(agent=[calls, calls], chat=["哼，交給本座"], )
    r.process_voice_command(BRIGHT)
    runner.finish()
    (task,) = runner.tasks
    assert [c for c in sh if c[0] in ("open", "osascript", "pkill")] == [] and task.calls == []  # 兩份計畫都被 PREFLIGHT 拒絕：0 步執行
    assert task.state == "failed" and task.extra["fail_reason"] == "rejected"


@EXPLICIT_OPEN_GAP
def test_cloud_search_page_on_correction_sentence_is_refused(cloud, sh, runner):
    call = [tc("web_search_or_open_url", {"query": "台北天氣"})]
    cloud.reply = Script(agent=[call, call])
    r.process_voice_command("沒有我說的是這網頁")
    runner.finish()
    (task,) = runner.tasks
    assert [c for c in sh if c[0] == "open"] == [] and task.calls == [] and task.extra["fail_reason"] == "rejected"


@pytest.mark.parametrize("text, call", [
    ("什麼是深色模式", tc("dark_mode", {"action": "dark_mode_on"})),  # 深色模式對應 system_power_action（CLOUD_TOOL_TARGETS），提問守門照樣丟掉
    ("要怎麼讓視窗變成全螢幕", tc("front_action", {"id": "fullscreen"})),
])
def test_information_question_never_runs_state_tools(cloud, sh, native_calls, front, runner, text, call):
    front("Safari")
    cloud.reply = Script(agent=[[call], [call]])
    r.process_voice_command(text)
    runner.finish()
    (task,) = runner.tasks
    assert [c for c in sh if c[0] == "osascript"] == [] and native_calls == [] and task.calls == [] and task.extra["fail_reason"] == "rejected"


def test_failed_tool_never_leaves_a_claim_in_replies(cloud, runner, monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "boom"))
    sentence = "幫我弄一個瀏覽器出來"
    cloud.reply = Script(agent=[[tc("control_mac_app", {"app_name": "Safari", "action": "open"})]], chat=["已經幫你打開 Safari 囉～"])
    out = r.process_voice_command(sentence)
    assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format(sentence)]  # 前景開場：Chat 的完成宣稱被 claims_done 擋下，改用固定句
    texts = runner.finish()
    assert not any(CLAIM.search(x) for x in out["replies"] + texts)  # 背景失敗：旁白也不能宣稱完成
    (task,) = runner.tasks
    assert task.kind == "failed" and task.calls == [("control_mac_app", {"app_name": "Safari", "action": "open"}, False)]


def test_cloud_request_shape(cloud, runner):
    script = cloud.reply = Script(chat=["好～"])
    r.process_voice_command("今天心情不錯")
    runner.finish()
    chat, (plan,) = script.bodies["chat"][0], script.bodies["agent"]  # 前景開場；之後的 empty 旁白也會叫 Chat，不算
    assert chat["messages"][0] == {"role": "system", "content": cloud_client.CHAT_SYSTEM_PROMPT} and "tools" not in chat  # 前景 Chat：不帶工具
    assert "今天心情不錯" in chat["messages"][1]["content"] and "默默記下" not in chat["messages"][1]["content"]  # 「我住 X」的 note 不附在別的句子上
    assert "<note>" not in json.dumps(chat, ensure_ascii=False)
    assert plan["model"] == "TEST-LLM" and plan["reasoning_effort"] == config.AGENT_REASONING_EFFORT
    assert plan["tools"] == cloud_client.agent_tools(False) and plan["max_tokens"] == config.AGENT_MAX_TOKENS
    assert plan["messages"][0] == {"role": "system", "content": cloud_client.AGENT_SYSTEM_PROMPT}
    assert plan["messages"][1]["content"].startswith(slow_path.build_user_message("今天心情不錯"))  # 背景規劃：原句在最前面、不改字


def test_cloud_tools_differ_from_local_schema_only_in_chat_reply_text_and_cloud_only_tools():
    n = len(r.TOOLS_SCHEMA)
    pairs = [(c, t) for c, t in zip(cloud_client.CLOUD_TOOLS[:n], r.TOOLS_SCHEMA) if c != t]
    assert [t["function"]["name"] for _, t in pairs] == ["chat_reply"]
    assert [t["function"]["name"] for t in cloud_client.CLOUD_TOOLS[n:]] == ["front_action", "site_search"]
    assert "front_action" not in {t["function"]["name"] for t in r.TOOLS_SCHEMA}  # 本機模型看不到
    assert r.TOOLS_SCHEMA[-1]["function"]["parameters"]["properties"] == {}  # 本機（prefix cache）的 schema 不動
    assert cloud_client.CLOUD_TOOLS[n - 1]["function"]["parameters"]["required"] == ["text"]


def test_cloud_system_prompt_is_xml_third_person_and_stable():
    p = cloud_client.CLOUD_SYSTEM_PROMPT
    assert p.startswith("<assistant>") and p.endswith("</assistant>")
    assert "<persona>" in p and "<tools>" in p and "可愛" in p and "熱情" in p and "簡潔" in p
    assert not any(w in p for w in ("你是", "你的", "你會", "我是"))  # 第三人稱：不用「你」「我」指助手


# ---------- 雲端失敗：不改用本機聊天，直接回錯誤（ADR 0037）----------
def test_cloud_failure_is_an_error_then_breaker_skips_cloud(cloud, local, sh, runner):
    cloud.reply = urllib.error.URLError("down")
    out = r.process_voice_command(BRIGHT)
    (step,) = out["steps"]
    assert step["route"] == "local" and step["cloud_fallback"] == "連線失敗" and step["cloud"]["status"] == "unavailable"
    assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format(BRIGHT)] and step["status"] == "exec_failed"
    assert len(local.plans) == 1 and local.chats == [] and sh == []
    r.process_voice_command(BRIGHT)
    assert len(cloud.requests) == 1 and len(local.plans) == 2 and local.chats == []  # 熔斷中：雲端不再被呼叫
    cloud_client._down_until = 0.0  # 冷卻結束
    cloud.reply = {"content": "好～"}
    assert r.process_voice_command("今天心情不錯")["steps"][0]["route"] == "agent"


def test_cloud_failure_after_a_local_action_reports_only_the_action(cloud, local, sh):
    local.plan = {"tool_calls": [tc("adjust_screen_brightness", {"direction": "down", "steps": 3}), tc("chat_reply")]}
    cloud.reply = OSError("down")
    out = r.process_voice_command(BRIGHT)
    assert any(c[0] == "osascript" for c in sh) and out["replies"] == [] and out["steps"][0]["status"] == "ok"


@pytest.mark.parametrize("err,status", [(http_error(429), "http_429"), (http_error(503), "http_503"), (OSError("refused"), "unavailable")])
def test_429_5xx_and_connection_errors_trip_breaker(cloud, local, runner, err, status):
    cloud.reply = err
    out = r.process_voice_command("今天心情不錒")
    assert out["steps"][0]["cloud"]["status"] == status and not cloud_client.available()


def test_timeout_does_not_trip_breaker_and_next_sentence_uses_the_cloud(cloud, local, runner):
    cloud.reply = OSError("timed out")
    out = r.process_voice_command("今天心情不錯")
    assert out["steps"][0]["cloud"] == {**out["steps"][0]["cloud"], "status": "timeout", "breaker": "skipped"} and cloud_client.available()
    cloud.reply = {"content": "好～"}
    out = r.process_voice_command("今天心情不錯")
    assert out["replies"] == ["好～"] and len(cloud.requests) == 2


def test_bad_response_falls_back_without_breaker(cloud, local, runner, monkeypatch):
    monkeypatch.setattr(cloud_client, "_post", lambda *a: {"oops": 1})
    out = r.process_voice_command("今天心情不錯")
    assert out["steps"][0]["cloud"]["status"] == "bad_response" and cloud_client.available() and len(local.calls) >= 1


def test_auth_error_disables_cloud_for_the_run_and_warns_once(cloud, local, runner, capsys):
    cloud.reply = http_error(401, f'{{"error":"invalid key {KEY}"}}'.encode())
    r.process_voice_command("今天心情不錯")
    r.process_voice_command("今天心情不錯")
    assert len(cloud.requests) == 1 and cloud_client.settings() is None
    out = capsys.readouterr().out
    assert out.count("金鑰錯誤或被拒") == 1 and KEY not in out


# ---------- 本機 0 筆轉交也走雲端（查詢路由 U4，§7.1 A11）----------
MISS = {"label": "python 教學", "scope": "家目錄", "query": "我的 python 教學"}


def test_local_miss_escalation_goes_to_the_cloud_with_the_local_result(cloud, local, sh, runner):
    script = cloud.reply = Script(chat=["哼，交給本座"])
    r.execute_slow_path_llm("找我的 python 教學", {}, ExecContext(runner=runner), local_miss=MISS)
    assert len(local.plans) == 1 and len(script.bodies["chat"]) == 1  # 本機先（沒選工具），再開背景任務＋前景開場
    texts = runner.finish()
    (plan,) = script.bodies["agent"]
    user = plan["messages"][1]["content"]
    assert user.startswith("找我的 python 教學\n\n") and "## 本機搜尋結果\n本機沒有名為「python 教學」的檔案。" in user
    assert any(t.startswith("⚠️ 找不到「python 教學」") and "AI 沒有選擇上網搜尋" in t for t in texts)  # 雲端沒選工具：保底的「找不到」由旁白直接送
    assert sh == []


@AGENT_OPEN_GAP
def test_local_miss_cloud_web_search_uses_the_original_words(cloud, local, sh, runner):
    call = [tc("web_search_or_open_url", '{"query":"Python tutorial 2025"}')]
    cloud.reply = Script(agent=[call, call])
    r.execute_slow_path_llm("找我的 python 教學", {}, ExecContext(runner=runner), local_miss=MISS)
    runner.finish()
    assert sh == [["open", "https://www.google.com/search?q=%E6%88%91%E7%9A%84%20python%20%E6%95%99%E5%AD%B8"]]  # 關鍵字用原話


def test_local_miss_with_search_key_offers_web_answer(cloud, local, sh, runner, monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "BSA-TEST-x")
    script = cloud.reply = Script(chat=["哼"])
    r.execute_slow_path_llm("找我的 python 教學", {}, ExecContext(runner=runner), local_miss=MISS)
    runner.finish()
    assert script.bodies["agent"][0]["tools"][-1]["function"]["name"] == "web_answer"


def test_local_miss_pipeline_without_browser_asks_the_cloud(cloud, local, find_env, runner):
    cloud.reply = {"content": "x"}
    out = r.process_voice_command("找我的 python 教學")
    (step,) = out["steps"]
    assert step["escalated"]["query"] == "我的 python 教學" and step["route"] == "agent" and len(local.plans) == 1


def test_local_miss_without_cloud_key_stays_local(local):
    local.plan = {"content": "x"}
    out = r.execute_slow_path_llm("找我的 python 教學", {}, ExecContext(), local_miss=MISS)
    assert len(local.plans) == 1 and local.chats == []  # 沒有雲端金鑰：只有本機規劃，沒選工具 → 保底的「找不到」
    assert out[-1].startswith("⚠️ 找不到「python 教學」") and "AI 沒有選擇上網搜尋" in out[-1]


# ---------- U12 安全網：本機只選 chat_reply 的會變事實改成查證（§4.5，§7.1 A15；v1.0：answer 線）----------
@pytest.mark.parametrize("text, query", [
    ("欸你知道台積電現在股價多少嗎", "台積電現在股價多少"),
    ("那個周杰倫到底是誰啊", "周杰倫到底是誰"),
    ("最近有什麼重大新聞啊", "最近有什麼重大新聞"),
])
def test_chat_only_changing_fact_is_replaced_by_web_answer(cloud, local, sh, text, query):
    local.plan = {"tool_calls": [tc("chat_reply")]}  # 本機想用記憶回話：answer 線直接查證，不請雲端憑記憶回答
    step: dict = {}
    out = r.execute_slow_path_llm(text, step, ExecContext())
    assert any(log.startswith("[Route 導向] 不憑記憶回答") for log in out)
    import urllib.parse
    assert sh == [["open", "https://www.google.com/search?q=" + urllib.parse.quote(query)]]  # 沒有搜尋金鑰：web_answer 照 U13 開搜尋頁
    assert cloud.requests == [] and any("⚠️ 沒辦法直接回答（沒有設定搜尋金鑰）" in log for log in out)


# ---------- 金鑰不外洩 ----------
LEAK_CASES = [
    ("ok", {"content": "好～"}),
    ("401", http_error(401, f"bad key {KEY}".encode())),
    ("429", http_error(429, f"rate limit for {KEY}".encode())),
    ("500", http_error(500, f"echo {KEY}".encode())),
    ("timeout", OSError(f"timed out {KEY}")),
    ("badjson", ValueError(f"bad json {KEY}")),
]


@pytest.mark.parametrize("name,reply", LEAK_CASES, ids=[c[0] for c in LEAK_CASES])
def test_key_never_appears_in_output_results_or_logs(cloud, local, runner, capsys, name, reply):
    cloud.reply = reply
    out = r.process_voice_command("今天心情不錯")
    step = out["steps"][0]
    event = {"command": "x", "ok": True, "total_ms": 1.0, "replies": out["replies"]}
    blob = capsys.readouterr().out + json.dumps(out, ensure_ascii=False, default=str) + json.dumps(command_record(event, out), ensure_ascii=False)
    assert KEY not in blob and "Bearer" not in blob
    assert set(step.get("cloud", {})) <= {"model", "status", "total_ms", "prompt_tokens", "completion_tokens", "finish_reason", "breaker"}


# ---------- 記錄欄位 ----------
def test_command_log_records_route_and_cloud_meta_without_images(cloud, runner, sh):
    cloud.reply = {"content": "好～"}
    out = r.process_voice_command("今天心情不錯")
    rec = command_record({"command": "c", "ok": True, "total_ms": 1.0, "replies": out["replies"]}, out)
    (step,) = rec["steps"]
    assert step["route"] == "agent" and step["cloud"]["status"] == "ok" and step["cloud"]["prompt_tokens"] == 100
    assert "base64" not in json.dumps(rec)


# ---------- 記憶 ----------
def test_memory_render_is_xml_escaped_and_hides_paths_of_local_tools():
    m = memory.MemoryStore(clock=lambda: 10.0)
    m.add("找 <報告>", [("find_file", {"query": "報告", "path": "/Users/x/secret"}, True),
                       ("control_mac_app", {"app_name": "Safari", "action": "open"}, False)], ["找到了 & 顯示"])
    text = m.render([("set_system_volume", {"level": 30}, True)])
    assert "&lt;報告&gt;" in text and "secret" not in text and "find_file() ✅" in text
    assert "control_mac_app(app_name=Safari, action=open) ❌" in text and "&amp;" in text
    assert "<this_sentence_done>set_system_volume(level=30) ✅</this_sentence_done>" in text


def test_memory_reply_is_truncated():
    m = memory.MemoryStore(clock=lambda: 0.0)
    m.add("問", [], ["字" * 200])
    assert len(m.recent()[0]["reply"]) == memory.REPLY_MAX_CHARS + 1


def test_pipeline_records_every_sentence_including_fast_steps(sh):
    r.process_voice_command("打開 Safari")
    (turn,) = memory.STORE.recent()
    assert turn["user"] == "打開 Safari" and turn["calls"][0][0] == "control_mac_app" and turn["calls"][0][2] is True


def test_cloud_request_carries_recent_turns_but_local_request_does_not(cloud, local, sh, runner):
    r.process_voice_command("打開 Safari")
    script = cloud.reply = Script(chat=["好～"])
    r.process_voice_command("今天心情不錯")
    runner.finish()
    (plan,) = script.bodies["agent"]
    user = plan["messages"][1]["content"]
    assert "## 最近對話" in user and "control_mac_app(app_name=Safari, action=open) ✅" in user and "打開 Safari" in user
    assert local.calls and all("最近對話" not in m[1]["content"] for m in local.calls)  # 本機規劃不附記憶（前綴快取與 prefill 不變）


def test_cloud_request_includes_calls_already_done_in_the_same_sentence(cloud, sh, runner):
    script = cloud.reply = Script(chat=["好～"])
    r.process_voice_command("打開 Safari，今天心情不錯")
    runner.finish()
    (plan,) = script.bodies["agent"]
    assert "<this_sentence_done>control_mac_app(app_name=Safari, action=open) ✅</this_sentence_done>" in plan["messages"][1]["content"]


# ---------- 「它」的對象守門 ----------
def _after_opening_safari(sh):
    r.process_voice_command("打開 Safari")
    sh.clear()


def test_pronoun_resolved_from_memory_runs(cloud, sh, runner):
    _after_opening_safari(sh)
    cloud.reply = Script(agent=[[tc("control_mac_app", {"app_name": "Safari", "action": "quit"})]])
    r.process_voice_command("把它關掉")
    runner.finish()
    (task,) = runner.tasks
    assert task.kind == "succeeded" and [n for n, _, ok in task.calls if ok] == ["control_mac_app"] and any("Safari" in " ".join(c) for c in sh)


def test_pronoun_with_target_not_in_memory_is_refused(cloud, sh, runner):
    _after_opening_safari(sh)
    call = [tc("control_mac_app", {"app_name": "Spotify", "action": "quit"})]
    cloud.reply = Script(agent=[call, call])
    r.process_voice_command("把它關掉")
    runner.finish()
    (task,) = runner.tasks
    assert sh == [] and task.calls == [] and task.extra["fail_reason"] == "rejected" and "不確定" in task.extra["fail_detail"]


def test_pronoun_refused_when_the_remembered_open_failed(cloud, runner, monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "boom"))
    r.process_voice_command("打開 Safari")  # ❌：失敗的操作不算對象
    call = [tc("control_mac_app", {"app_name": "Safari", "action": "quit"})]
    cloud.reply = Script(agent=[call, call])
    r.process_voice_command("把它關掉")
    runner.finish()
    (task,) = runner.tasks
    assert task.calls == [] and task.extra["fail_reason"] == "rejected"


def test_pronoun_refused_when_the_target_is_older_than_60_seconds(cloud, sh, runner, monkeypatch):
    now = Clock(0.0)
    monkeypatch.setattr(memory.STORE, "clock", now)  # 可控時鐘（測試結束自動還原）
    r.process_voice_command("打開 Safari")
    call = [tc("control_mac_app", {"app_name": "Safari", "action": "quit"})]
    script = cloud.reply = Script(agent=[call, call])
    now.now += 61
    sh.clear()
    r.process_voice_command("把它關掉")
    runner.finish()
    (task,) = runner.tasks
    assert task.extra["fail_reason"] == "rejected" and sh == []
    assert "打開 Safari" in script.bodies["agent"][0]["messages"][1]["content"]  # 記憶還在（規劃看得到），只是不能當「它」的對象


def test_pronoun_with_explicit_target_is_not_affected():
    call = ("control_mac_app", {"app_name": "Spotify", "action": "quit"})
    assert slow_path.target_error(*call, "把它關掉，還有 Spotify 也關掉", set()) is None
    assert slow_path.target_error(*call, "把它關掉", set()) is not None
    assert slow_path.target_error(*call, "把它關掉", {"Spotify"}) is None
    assert slow_path.target_error(*call, "把 Spotify 關掉", set()) is None  # 沒有代名詞：不受守門影響
    assert slow_path.target_error("set_system_volume", {"level": 3}, "把它調小", set()) is None


def test_pronoun_resolved_from_a_step_earlier_in_the_same_sentence(cloud, sh, runner):
    # 「它」指到前一步的 Safari，對象守門放行；同一句前面 fastpath 用過 control_mac_app，所以雲端的這一步被封鎖（不是被對象守門拒絕）
    cloud.reply = Script(agent=[[tc("control_mac_app", {"app_name": "Safari", "action": "quit"})]])
    out = r.process_voice_command("打開 Safari，然後把它關掉")
    runner.finish()
    (task,) = runner.tasks
    assert [s["status"] for s in out["steps"]] == ["ok", "ok"] and task.extra["cloud_blocked"] == ["control_mac_app"] and "fail_reason" not in task.extra


def test_local_plan_gets_the_same_pronoun_guard(local, sh):
    _after_opening_safari(sh)
    local.plan = {"tool_calls": [tc("control_mac_app", {"app_name": "Spotify", "action": "quit"})]}
    out = r.process_voice_command("把它關掉")
    assert sh == [] and out["steps"][0]["status"] == "rejected"


# ---------- 雲端看畫面 ----------
SCREEN_TEXT = "把畫面上的英文翻成中文"


def test_cloud_planned_read_screen_sends_one_jpeg_to_cloud(cloud, runner, monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path)
    script = cloud.reply = Script(agent=[[tc("read_screen")]], answer=["畫面上是一個 TypeError 錯誤～"])
    r.process_voice_command(SCREEN_TEXT)
    texts = runner.finish()
    assert "畫面上是一個 TypeError 錯誤～" in texts and s.vision_calls == []  # 讀到的結果由旁白直接送
    plan, vision = script.bodies["agent"][0], script.bodies["answer"][0]
    assert "tools" in plan and "tools" not in vision
    parts = vision["messages"][1]["content"]
    assert parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,") and parts[1]["text"] == SCREEN_TEXT
    assert vision["messages"][0]["content"] == cloud_client.CLOUD_VISION_SYSTEM_PROMPT
    (task,) = runner.tasks
    step = task.extra["ctx"].step
    assert step["image"]["quality"] == 80 and "vision_cloud" in step and not list(tmp_path.glob("macvoice_*"))  # 暫存檔已刪


def test_vision_flag_off_uses_local_vl_and_sends_no_image(cloud, runner, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CLOUD_VISION_ENABLED", False)
    s = Screen(monkeypatch, tmp_path)
    cloud.reply = Script(agent=[[tc("read_screen")]])
    r.process_voice_command(SCREEN_TEXT)
    assert "天氣：晴，氣溫 25 度" in runner.finish() and len(s.vision_calls) == 1
    assert "image_url" not in json.dumps(cloud.requests)


def test_oversized_image_falls_back_to_local_vl(cloud, runner, monkeypatch, tmp_path):
    monkeypatch.setattr("mac_ai.router.screen_tools.CLOUD_IMAGE_MAX_BYTES", 3)
    s = Screen(monkeypatch, tmp_path)
    cloud.reply = Script(agent=[[tc("read_screen")]])
    r.process_voice_command(SCREEN_TEXT)
    runner.finish()
    (task,) = runner.tasks
    assert len(s.vision_calls) == 1 and task.extra["ctx"].step["image"]["quality"] == 60 and "image_url" not in json.dumps(cloud.requests)
    assert not list(tmp_path.glob("macvoice_*")) and task.kind == "succeeded"


def test_cloud_vision_failure_falls_back_to_local_vl(cloud, runner, monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path)
    cloud.reply = Script(agent=[[tc("read_screen")]], answer=[OSError("down")])
    r.process_voice_command(SCREEN_TEXT)
    runner.finish()
    (task,) = runner.tasks
    assert len(s.vision_calls) == 1 and task.extra["ctx"].step["vision_cloud"]["status"] == "unavailable"


def test_fast_path_read_screen_stays_local(cloud, monkeypatch, tmp_path):
    s = Screen(monkeypatch, tmp_path)
    out = r.process_voice_command("截圖看一下")
    assert out["steps"][0]["kind"] == "fast" and len(s.vl_messages) == 1 and cloud.requests == []


# ---------- 開網站：守門認得詞庫裡的網站名稱（site_open_home）----------
def _validate(utterance, query):
    calls, rejected, _ = slow_path.validate_calls([tc("web_search_or_open_url", {"query": query})], utterance, None, None, set())
    return calls, rejected


YT_DEEP = "https://www.youtube.com/watch?v=亂碼abc"
SITE_OPEN_CASES = [
    ("打開 YouTube", YT_DEEP, "https://www.youtube.com"), ("開 Facebook", "https://www.facebook.com/", "https://www.facebook.com"),
    ("去 GitHub", "https://github.com/anything/deep", "https://github.com"), ("上 YouTube", "youtube.com", "https://www.youtube.com"),
    ("幫我開瀏覽器看 YouTube", "https://www.youtube.com", "https://www.youtube.com"),
    ("幫我開瀏覽氣看 YouTube", "https://m.youtube.com/x", "https://www.youtube.com"),   # 子網域、錯字
    ("去 YouTube 看影片", YT_DEEP, "https://www.youtube.com"), ("開油管", "https://www.youtube.com", "https://www.youtube.com"),
    ("打開臉書", "https://www.facebook.com", "https://www.facebook.com"), ("幫我開 FB", "https://www.facebook.com", "https://www.facebook.com"),
    ("可以幫我打開 YouTube 嗎", "https://www.youtube.com", "https://www.youtube.com"), ("開估狗", "https://www.google.com.tw/", "https://www.google.com"),
]


@pytest.mark.parametrize("utterance,query,home", SITE_OPEN_CASES, ids=[c[0] for c in SITE_OPEN_CASES])
def test_site_open_is_allowed_and_rewritten_to_the_home_page(utterance, query, home):
    calls, rejected = _validate(utterance, query)
    assert rejected == [] and calls == [("web_search_or_open_url", {"query": home})]  # 模型編的深層網址不會被打開


@pytest.mark.parametrize("utterance,query", [
    ("沒有我說的是這網頁", "https://www.youtube.com"),          # 糾正句，沒有網站名稱
    ("打開那個影片網站", "youtube.com"),                          # 句子沒說是哪個網站
    ("打開 evil", "https://evil.com"),                           # 網域不在詞庫
    ("打開 YouTube", "https://github.com"),                      # 模型給的是別的網站
    ("打開 YouTube", "https://youtube.com.evil.com/login"),      # 網域後綴偽裝
    ("YouTube 是什麼", "https://www.youtube.com"),               # 資訊提問
    ("YouTube 好用嗎", "https://www.youtube.com"),               # 沒有開啟動詞
    ("我說的是 YouTube", "https://www.youtube.com"),             # 沒有開啟動詞（糾正句）
    ("打開 YouTube Music", "https://music.youtube.com"),         # 不是 YouTube
    ("開 YouTube 跟 Facebook", "https://www.youtube.com"),       # 兩個網站：對象不明
    ("打開 YouTube", "找貓咪"),                                   # query 不是網址
])
def test_site_open_still_refuses_what_it_should(utterance, query):
    calls, rejected = _validate(utterance, query)
    assert calls == [] and len(rejected) == 1 and "沒有搜尋的意思" in rejected[0]


def test_site_open_never_changes_what_was_already_allowed():
    assert _validate("上 YouTube 找 lofi", "https://www.youtube.com/results?search_query=lofi")[0][0][1]["query"].endswith("lofi")  # 有搜尋字詞：保留模型的搜尋網址
    assert _validate("打開 github.com/ml-explore", "github.com/ml-explore")[0] == [("web_search_or_open_url", {"query": "github.com/ml-explore"})]  # 字面網址：原樣
    assert _validate("幫我找一下台北天氣", "台北天氣")[0] == [("web_search_or_open_url", {"query": "台北天氣"})]


@AGENT_OPEN_GAP
def test_site_open_end_to_end_cloud_and_local_run_the_same_command(cloud, local, sh, runner):
    call = tc("web_search_or_open_url", {"query": YT_DEEP})
    cloud.reply = Script(agent=[[call]])
    r.process_voice_command("去 YouTube 看影片")
    runner.finish()
    cloud_cmds = [c for c in sh if c[0] == "open"]
    assert cloud_cmds == [["open", "https://www.youtube.com"]]
    sh.clear()
    local.plan = {"tool_calls": [call]}  # 本機選了同一個呼叫：同一套驗證，開同一個首頁
    r.process_voice_command("去 YouTube 看影片")
    assert [c for c in sh if c[0] == "open"] == cloud_cmds and len(cloud.requests) == 2  # 本機完成，沒有再上雲端


def test_negated_site_sentence_never_opens_anything(cloud, local, sh):
    cloud.reply = {"tool_calls": [tc("web_search_or_open_url", {"query": "https://www.youtube.com"})]}
    for text in ("不要開 YouTube", "剛剛開了 YouTube"):
        out = r.process_voice_command(text)
        assert out["replies"] == [slow_path.NO_ACTION_REPLY]
    assert len(cloud.requests) == 2 and local.calls == [] and [c for c in sh if c[0] == "open"] == []


def test_context_site_name_matching():
    from mac_ai.router import context
    names = {t: (context.site_in(t) or {}).get("name") for t in ["打開 YouTube", "開油管", "去 FB", "幫我開 yt", "打開 YouTube Music", "myyoutube", "開 Facebook 跟 YouTube"]}
    assert names == {"打開 YouTube": "YouTube", "開油管": "YouTube", "去 FB": "Facebook", "幫我開 yt": "YouTube",
                     "打開 YouTube Music": None, "myyoutube": None, "開 Facebook 跟 YouTube": None}
    assert context.site_exact(" youtube ")["name"] == "YouTube" and context.site_exact("YouTube Music") is None


# ---------- 雲端的目前視窗工具（front_action、site_search）----------
def test_cloud_front_action_runs_on_the_front_window(cloud, sh, native_calls, front, runner):
    front("Safari")
    cloud.reply = Script(agent=[[tc("front_action", {"id": "scroll_down"})]], chat=["好喔～"])
    out = r.process_voice_command("再往下滑到底")
    runner.finish()
    (task,) = runner.tasks
    assert task.kind == "succeeded" and native_calls == ["key 121"] and task.calls == [("front_action", {"id": "scroll_down"}, True)]
    assert out["replies"] == ["好喔～"]


def test_cloud_front_action_out_of_scope_does_nothing(cloud, sh, native_calls, front, runner):
    front("Finder")
    call = [tc("front_action", {"id": "scroll_down"})]
    cloud.reply = Script(agent=[call, call])
    r.process_voice_command("再往下滑到底")
    runner.finish()
    (task,) = runner.tasks
    assert native_calls == [] and task.kind == "failed" and [ok for _, _, ok in task.calls] == [False, False]  # 兩份計畫各失敗一次


def test_memory_tells_cloud_which_front_action_ran_last(cloud, sh, native_calls, front, runner):
    front("Safari")
    r.process_voice_command("往下滑")
    script = cloud.reply = Script(chat=["好～"])
    r.process_voice_command("再往下滑到底")
    runner.finish()
    (plan,) = script.bodies["agent"]
    assert "front_action(id=scroll_down) ✅" in plan["messages"][1]["content"]


def test_local_model_cannot_call_cloud_only_tools(local, sh, native_calls, front):
    front("Safari")
    local.plan = {"tool_calls": [tc("front_action", {"id": "scroll_down"}), tc("site_search", {"query": "貓"})]}
    out = r.process_voice_command("再往下滑到底")
    assert native_calls == [] and sh == [] and out["steps"][0]["status"] == "rejected"


@AGENT_OPEN_GAP
def test_cloud_site_search_uses_the_site_in_front(cloud, sh, front, runner):
    front("Safari", host="www.youtube.com")
    cloud.reply = Script(agent=[[tc("site_search", {"query": "貓咪影片"})]])
    r.process_voice_command("在這裡幫我找貓咪影片好不好")
    runner.finish()
    assert sh[-1] == ["open", "-a", "Safari", "https://www.youtube.com/results?search_query=%E8%B2%93%E5%92%AA%E5%BD%B1%E7%89%87"]


@AGENT_OPEN_GAP
def test_cloud_site_search_without_site_falls_back_to_web_search(cloud, sh, front, runner):
    front("Finder")
    cloud.reply = Script(agent=[[tc("site_search", {"query": "貓咪影片"})]])
    r.process_voice_command("在這裡幫我找貓咪影片好不好")
    runner.finish()
    assert sh[-1][0] == "open" and "google.com/search" in sh[-1][-1]


@EXPLICIT_OPEN_GAP
def test_cloud_site_search_needs_search_intent(cloud, sh, front, runner):
    front("Safari", host="www.youtube.com")
    call = [tc("site_search", {"query": "貓咪"})]
    cloud.reply = Script(agent=[call, call])
    r.process_voice_command("沒有我說的是這網頁")
    runner.finish()
    (task,) = runner.tasks
    assert [c for c in sh if c[0] == "open"] == [] and task.calls == [] and "site_search 被略過" in task.extra["fail_detail"]


@pytest.mark.parametrize("text", ["把它關掉", "它關掉", "幫我把它關閉", "把它關起來", "把它退出", "把它關"])
def test_close_words_never_become_minimize(cloud, sh, native_calls, front, runner, text):
    front("Safari")
    call = [tc("front_action", {"id": "minimize"})]
    cloud.reply = Script(agent=[call, call])
    r.process_voice_command(text)
    runner.finish()
    (task,) = runner.tasks
    assert native_calls == [] and task.calls == [] and "不是最小化" in task.extra["fail_detail"]


def test_put_away_may_minimize(cloud, sh, native_calls, front, runner):
    front("Safari")
    cloud.reply = Script(agent=[[tc("front_action", {"id": "minimize"})]])
    r.process_voice_command("把它收起來")
    runner.finish()
    (task,) = runner.tasks
    assert task.kind == "succeeded" and native_calls == ["window minimize"]


# ---------- 「我住 X」的 note（計畫 2026-11-24-weather-city-and-answer-timeout.md §3.3；A8）----------
def test_home_note_is_only_at_the_end_of_the_user_message(cloud, local, sh, music_db):
    cloud.reply = {"content": "好喔～"}
    r.process_voice_command("我住台北")
    (body,) = cloud.requests
    system, user = body["messages"]
    assert system == {"role": "system", "content": cloud_client.CHAT_SYSTEM_PROMPT} and "tools" not in body  # 前景 Chat（計畫 v1_0_chat_agent §6）
    assert "使用者剛剛說：「我住台北」。" in user["content"] and user["content"].count("它已經默默記下使用者住在臺北市。") == 1
    assert "<" not in user["content"] and "remember_home" not in user["content"]  # 敘事句，不列工具（0009 第 6 條）


# ---------- 三層：本機先、需要才升級（ADR 0037）----------
DIM = tc("adjust_screen_brightness", {"direction": "down", "steps": 3})


def test_local_done_never_calls_the_cloud(cloud, local, sh):
    local.plan = {"tool_calls": [DIM]}
    out = r.process_voice_command(BRIGHT)
    (step,) = out["steps"]
    assert cloud.requests == [] and len(local.plans) == 1 and step["route"] == "local" and "needs_cloud" not in step
    assert any(c[0] == "osascript" for c in sh) and step["status"] == "ok"


def test_local_action_runs_before_the_cloud_and_there_is_one_result(cloud, local, sh, runner):
    from mac_ai import assistant
    local.plan = {"tool_calls": [tc("control_mac_app", {"app_name": "Safari", "action": "open"}), tc("chat_reply")]}
    seen_at_cloud = []
    script = cloud.reply = Script(chat=[lambda body: seen_at_cloud.append(list(sh)) or "早安～今天也加油喔"])
    out = r.process_voice_command("弄個瀏覽器出來然後跟我說聲早安")
    (step,) = out["steps"]
    assert seen_at_cloud == [[["open", "-a", "Safari"]]] and len(script.bodies["chat"]) == 1  # 前景 Chat 呼叫時 Safari 已經開了
    assert step["route"] == "agent" and step["needs_cloud"] is True and out["replies"] == ["早安～今天也加油喔"]
    event = assistant.result_event("x", out)
    assert event["type"] == "result" and event["replies"] == ["早安～今天也加油喔"] and event["ok"] is True
    runner.finish()
    (plan,) = script.bodies["agent"]
    assert "## 本機已用過的工具\ncontrol_mac_app" in plan["messages"][1]["content"]  # 同一句本機已用過的工具，背景不再用


def test_local_llm_unavailable_escalates_and_tools_are_not_blocked(cloud, sh, monkeypatch, runner):
    FakeLLM(error=True).install(monkeypatch)
    cloud.reply = Script(agent=[[DIM, tc("control_mac_app", {"app_name": "Safari", "action": "open"})]])
    out = r.process_voice_command(BRIGHT)
    (step,) = out["steps"]
    assert step["local_error"] and step["route"] == "agent"
    runner.finish()
    (task,) = runner.tasks
    assert ["open", "-a", "Safari"] in sh and any(c[0] == "osascript" for c in sh) and task.kind == "succeeded"
    assert not task.extra.get("cloud_blocked")


def test_local_llm_unavailable_and_no_cloud_keeps_the_old_recovery(sh, monkeypatch):
    FakeLLM(error=True).install(monkeypatch)
    out = r.process_voice_command(BRIGHT)
    assert out["steps"][0]["status"] == "llm_unavailable" and out["replies"][0].startswith("⚠️ AI 服務無法使用")


def test_step_records_local_and_cloud_time(cloud, local, runner):
    cloud.reply = {"content": "好～"}
    (step,) = r.process_voice_command("今天心情不錯")["steps"]
    assert step["llm_ms"] == pytest.approx(step["local_ms"] + step["cloud_ms"]) and step["local_ms"] >= 0 and step["cloud_ms"] >= 0


# ---------- 工具名稱封鎖：同一句 fastpath 用過的工具雲端不能再用（ADR 0037）----------
def test_fast_path_tool_is_blocked_for_the_cloud_but_others_run(cloud, local, sh, runner):
    cloud.reply = Script(agent=[[tc("control_mac_app", {"app_name": "Google Chrome", "action": "open"}), DIM]], chat=["好喔～"])
    out = r.process_voice_command("開 Chrome，螢幕太亮了")
    runner.finish()
    (task,) = runner.tasks
    assert [c for c in sh if c[:2] == ["open", "-a"]] == [["open", "-a", "Google Chrome"]]  # Chrome 只開一次（Fast）
    assert any(c[0] == "osascript" for c in sh) and task.extra["cloud_blocked"] == ["control_mac_app"]
    assert out["replies"] == ["好喔～"] and task.kind == "succeeded"


def test_local_llm_tool_is_blocked_for_the_cloud(cloud, local, sh, runner):
    local.plan = {"tool_calls": [DIM, tc("chat_reply")]}
    cloud.reply = Script(agent=[[DIM]], chat=["眼睛要休息喔"])
    out = r.process_voice_command(BRIGHT)
    assert len([c for c in sh if c[0] == "osascript"]) == 1 and out["replies"] == ["眼睛要休息喔"]
    runner.finish()
    (task,) = runner.tasks
    assert task.extra["cloud_blocked"] == ["adjust_screen_brightness"] and len([c for c in sh if c[0] == "osascript"]) == 1


def test_failed_fast_path_tool_is_blocked_too(cloud, local, sh, runner):
    sh.fail(["open", "-a", "Google Chrome"])
    cloud.reply = Script(agent=[[tc("control_mac_app", {"app_name": "Google Chrome", "action": "open"})]], chat=["幫你打開囉"])
    r.process_voice_command("開 Chrome，螢幕太亮了")
    runner.finish()
    (task,) = runner.tasks
    assert sh.count(["open", "-a", "Google Chrome"]) == 1 and task.extra["cloud_blocked"] == ["control_mac_app"]


def test_search_page_already_opened_blocks_web_answer(cloud, local, sh, monkeypatch, runner):
    monkeypatch.setenv("BRAVE_API_KEY", "BSA-TEST-x")
    local.plan = {"tool_calls": [tc("web_search_or_open_url", {"query": "周杰倫"}), tc("chat_reply")]}
    script = cloud.reply = Script(agent=[[tc("web_answer", {"query": "周杰倫"})]], chat=["他是歌手～"])
    r.execute_slow_path_llm("幫我搜尋周杰倫，順便聊聊他", {}, ExecContext(runner=runner))
    runner.finish()
    (task,) = runner.tasks
    assert [c[0] for c in sh] == ["open"] and task.extra["cloud_blocked"] == ["web_answer"] and len(script.bodies["chat"]) == 1


def test_text_only_changing_fact_is_not_rerouted_to_web_answer_after_a_search(cloud, local, sh):
    local.plan = {"tool_calls": [tc("web_search_or_open_url", {"query": "台積電股價"}), tc("chat_reply")]}
    cloud.reply = {"content": "已經幫你開好搜尋頁囉～"}
    out = r.execute_slow_path_llm("幫我查台積電現在股價多少", {}, ExecContext())
    assert [c[0] for c in sh] == ["open"] and not any("不憑記憶" in l for l in out)  # U12 不再開第二次


def test_blocking_does_not_cross_sentences(cloud, local, sh, native_calls, front, runner):
    front("Safari")
    r.process_voice_command("往下滑")
    native_calls.clear()
    cloud.reply = Script(agent=[[tc("front_action", {"id": "scroll_down"})]])
    r.process_voice_command("再往下滑到底")
    runner.finish()
    (task,) = runner.tasks
    assert native_calls == ["key 121"] and not task.extra.get("cloud_blocked")  # 「再…」是有意重複上一句


def test_cloud_tool_list_stays_fixed_when_tools_are_blocked(cloud, local, sh, runner):
    script = cloud.reply = Script(chat=["好～"])
    r.process_voice_command("開 Chrome，今天心情不錯")
    runner.finish()
    assert script.bodies["agent"][-1]["tools"] == cloud_client.agent_tools(False)  # 前綴快取：工具清單不每句縮減


def test_validate_calls_blocks_by_kind_and_records_it():
    meta: dict = {}
    calls, rejected, _ = slow_path.validate_calls(
        [tc("site_search", {"query": "貓"}), tc("set_system_volume", {"level": 30}), tc("control_mac_app", {"app_name": "Safari", "action": "open"})],
        "搜尋貓", None, meta, set(), cloud_client.cloud_schemas(False), blocked={"web_search_or_open_url", "control_mac_app"})
    assert calls == [("set_system_volume", {"level": 30})] and rejected == [] and meta["cloud_blocked"] == ["site_search", "control_mac_app"]
