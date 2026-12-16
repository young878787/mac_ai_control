"""背景 Agent 接到 slow_path 的實作（計畫 docs/plans/active/v1_0_chat_agent.md §3.2、§4.1；A3 的 Agent 部分）：
規劃請求、PREFLIGHT 的查與開、EMPTY 前的補救、執行時的名稱對應、旁白的 Chat；Agent 看不到 Chat 的回覆與旁白"""
import json

import pytest

from mac_ai import config
from mac_ai.router import slow_path
from mac_ai.router.background import agent
from mac_ai.router.chat import memory
from mac_ai.router.llm import cloud_client
from mac_ai.router.exec.exec_context import ExecContext
from mac_ai.router.intent.query_intent import explicit_open
from support.fakes.llm import tc

pytestmark = pytest.mark.flow


def info(utterance, **kw):
    return {"utterance": utterance, "origin": "agent", "web": True, "local_miss": None, "front": None, "done": None,
            "blocked": frozenset(), "targets": set(), "guard": None, **kw}


def preflight(utterance, *calls, **kw):
    return slow_path.agent_preflight(info(utterance, **kw), list(calls))


# ---------- 明說要開 ----------
@pytest.mark.parametrize("text", ["打開 YouTube 搜貓咪", "幫我開啟網頁查一下", "點開那個連結", "搜尋結果開來看", "把它開起來", "結果給我看", "顯示在螢幕上"])
def test_explicit_open_words(text):
    assert explicit_open(text)


@pytest.mark.parametrize("text", ["我今天好開心", "你開玩笑吧", "查一下台積電股價", "開始吧", "沒有我說的是這網頁", "用瀏覽器查天氣"])
def test_not_explicit_open(text):
    assert not explicit_open(text)


# ---------- PREFLIGHT：這個任務看不到的工具 ----------
def test_chat_origin_power_tool_is_rejected_at_preflight():
    """origin=chat 規劃時看不到電源工具；模型硬回 → PREFLIGHT 整份拒絕（不是等到執行時才被否決、變成 FAILED）"""
    sleep = ("system_power_action", {"action": "sleep"})
    check = preflight("累死了，整理一下就要去睡了", sleep, origin="chat")
    assert check.calls == [] and check.rejected == {0: "這個任務不能用 system_power_action"}
    assert preflight("讓電腦睡覺", sleep).rejected == {}  # origin=agent 看得到


# ---------- PREFLIGHT：查與開 ----------
def test_open_web_without_explicit_open_becomes_background_query():
    info_ = info("台積電現在股價多少")
    check = slow_path.agent_preflight(info_, [("web_search_or_open_url", {"query": "台積電 股價"})])
    assert check.calls == [("web_answer", {"query": "台積電 股價"})] and check.rejected == {}
    assert any(r.startswith("[Agent 導向] 沒說開，改背景查") for r in info_["reroutes"])


def test_without_search_key_open_web_falls_back_to_the_old_guard():
    rejected = preflight("螢幕太亮了眼睛好痛", ("site_search", {"query": "台積電"}), web=False)
    assert rejected.calls == [] and "沒有搜尋的意思" in rejected.rejected[0]
    searched = preflight("幫我找貓咪影片", ("web_search_or_open_url", {"query": "貓咪影片"}), web=False)
    assert searched.calls == [("web_search_or_open_url", {"query": "貓咪影片"})]
    site = preflight("去 YouTube 看影片", ("web_search_or_open_url", {"query": "https://www.youtube.com/watch?v=x"}), web=False)
    assert site.calls == [("web_search_or_open_url", {"query": "https://www.youtube.com"})]


def test_explicit_open_opens_search_page_without_search_word():
    check = preflight("幫我打開網頁看貓咪", ("web_search_or_open_url", {"query": "貓咪"}))
    assert check.calls == [("web_search_or_open_url", {"query": "貓咪"})] and check.rejected == {}


def test_explicit_open_url_only_literal_or_site_home():
    made_up = preflight("打開 YouTube 看貓咪", ("web_search_or_open_url", {"query": "https://www.youtube.com/watch?v=abc"}))
    assert made_up.calls == [("web_search_or_open_url", {"query": "https://www.youtube.com"})]  # 說到的網站 → 首頁，不開編的深層連結
    other = preflight("打開網頁看貓咪", ("web_search_or_open_url", {"query": "https://cats.example.com/x"}))
    assert other.calls == [] and "網址不是原句說的" in other.rejected[0]
    literal = preflight("打開 example.com/cats", ("web_search_or_open_url", {"query": "https://example.com/cats"}))
    assert literal.calls == [("web_search_or_open_url", {"query": "https://example.com/cats"})]


def test_web_answer_stays_even_when_sentence_wants_to_see():
    check = preflight("給我看今天的天氣", ("web_answer", {"query": "今天天氣"}))
    assert check.calls == [("web_answer", {"query": "今天天氣"})]


def test_preflight_rejects_one_step_keeps_others_and_skips_blocked():
    check = preflight("打開小算盤然後把音量調到 30",
                      ("control_mac_app", {"app_name": "Calculator", "action": "open"}),
                      ("set_system_volume", {"level": 30}),
                      ("control_mac_app", {"app_name": "NotARealApp", "action": "open"}),
                      blocked=frozenset({"set_system_volume"}))
    assert check.calls == [("control_mac_app", {"app_name": "Calculator", "action": "open"})]  # 音量被封鎖：略過，不算拒絕
    assert list(check.rejected) == [2]


def test_question_does_not_run_state_tools_including_dark_mode():
    check = preflight("現在是深色模式嗎？", ("dark_mode", {"action": "dark_mode_on"}), guard="info_question")
    assert check.calls == [] and "提問句" in check.rejected[0]


def test_preflight_keeps_agent_tool_names():
    check = preflight("切成深色模式", ("dark_mode", {"action": "dark_mode_on"}))
    assert check.calls == [("dark_mode", {"action": "dark_mode_on"})]


# ---------- PLANNING 的請求（A3 Agent 部分） ----------
def test_agent_plan_request_body(cloud):
    memory.STORE.add_chat_turn("好無聊喔", "哼，本座才不陪你玩")
    memory.STORE.add_action("打開小算盤", [("control_mac_app", {"app_name": "Calculator", "action": "open"}, True)],
                            fact_summary="打開了 Calculator", origin="task")
    cloud.reply = {"content": "我來規劃", "tool_calls": [tc("control_mac_app", {"app_name": "Safari", "action": "open"})]}
    plan = slow_path.agent_plan(info("幫我開 Safari", blocked=frozenset({"web_answer"})), None)
    (body,) = cloud.requests
    assert body["reasoning_effort"] == config.AGENT_REASONING_EFFORT == "high" and body["max_tokens"] == config.AGENT_MAX_TOKENS == 4096
    assert body["tools"] == cloud_client.agent_tools(True, "agent")
    assert not {"temperature", "min_p", "presence_penalty", "repetition_penalty"} & set(body)
    system, user = body["messages"][0]["content"], body["messages"][1]["content"]
    assert system == cloud_client.AGENT_SYSTEM_PROMPT
    assert "好無聊喔" in user and "打開小算盤" in user and "## 本機已用過的工具\nweb_answer" in user and "## 今天日期" in user
    assert "本座" not in user and "打開了 Calculator" not in user  # 不含 Chat 回覆、事實句
    assert plan.calls == [("control_mac_app", {"app_name": "Safari", "action": "open"})] and plan.completion_tokens == 20


def test_agent_plan_chat_origin_hides_power_and_no_web_drops_date(cloud):
    cloud.reply = {"content": ""}
    plan = slow_path.agent_plan(info("幫我開 Safari", origin="chat", web=False), None)
    (body,) = cloud.requests
    names = {t["function"]["name"] for t in body["tools"]}
    assert "system_power_action" not in names and "web_answer" not in names and "dark_mode" in names
    assert "## 今天日期" not in body["messages"][1]["content"] and plan.calls == []


def test_agent_replan_sends_original_calls_and_observations(cloud):
    cloud.reply = {"content": ""}
    calls = [("read_screen", {}), ("front_action", {"id": "close_tab"})]
    slow_path.agent_plan(info("看一下畫面然後關掉"), agent.Replan(calls, ["畫面上有三個分頁", "沒有執行"]))
    msgs = cloud.requests[0]["messages"]
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool", "tool"]
    assert [c["function"]["name"] for c in msgs[2]["tool_calls"]] == ["read_screen", "front_action"]
    assert json.loads(msgs[2]["tool_calls"][1]["function"]["arguments"]) == {"id": "close_tab"}
    assert [(m["tool_call_id"], m["content"]) for m in msgs[3:]] == [("call_0", "畫面上有三個分頁"), ("call_1", "沒有執行")]


def test_agent_plan_bad_json_arguments_go_to_preflight(cloud):
    cloud.reply = {"content": "", "tool_calls": [{"id": "x", "type": "function", "function": {"name": "set_system_volume", "arguments": "{bad"}}]}
    plan = slow_path.agent_plan(info("音量調大"), None)
    check = slow_path.agent_preflight(info("音量調大"), plan.calls)
    assert check.calls == [] and "不是合法 JSON" in check.rejected[0]


# ---------- EMPTY 前的補救 ----------
def test_fallback_look_at_screen_reads_screen_for_both_origins():
    assert slow_path.agent_fallback(info("看一下畫面")) == [("read_screen", {})]
    assert slow_path.agent_fallback(info("看一下畫面", origin="chat")) == [("read_screen", {})]


def test_fallback_changing_fact_queries_in_background():
    assert slow_path.agent_fallback(info("台積電現在股價多少")) == [("web_answer", {"query": "台積電現在股價多少"})]
    assert slow_path.agent_fallback(info("台積電現在股價多少", web=False)) == []
    assert slow_path.agent_fallback(info("台積電現在股價多少", blocked=frozenset({"web_search_or_open_url"}))) == []
    assert slow_path.agent_fallback(info("台積電現在股價多少", origin="chat")) == []  # 已經回過話：安靜結束


def test_fallback_local_miss_sets_the_reply():
    i = info("找一下報稅的檔案", local_miss={"label": "報稅", "scope": "file", "query": "報稅"})
    assert slow_path.agent_fallback(i) == [] and "報稅" in i["local_miss_reply"]


# ---------- EXECUTING：名稱對應 ----------
def test_agent_execute_maps_names_and_returns_reply(monkeypatch):
    seen = []

    def fake(name, args, ctx):
        seen.append((name, args))
        if name == "read_screen":
            ctx.replies.append("畫面上是 Safari")
        return "✅ 好了" if name != "context_search" else "❌ 沒找到"
    monkeypatch.setattr(slow_path, "run_tool", fake)
    ctx = ExecContext()
    assert slow_path.agent_execute(ctx, "dark_mode", {"action": "dark_mode_on"}) == (True, "✅ 好了")
    assert slow_path.agent_execute(ctx, "site_search", {"query": "x"}) == (False, "❌ 沒找到")
    assert slow_path.agent_execute(ctx, "read_screen", {}) == (True, "畫面上是 Safari")
    assert [n for n, _ in seen] == ["system_power_action", "context_search", "read_screen"]


# ---------- 旁白的 Chat ----------
def _task(calls=()):
    t = agent.Task(id=1, intent="幫我開 Safari", origin="agent", created_t=0.0)
    t.calls = list(calls)
    return t


def test_narration_rejects_claims_in_progress_and_unbacked_promises(cloud):
    cloud.reply = {"content": "已經幫你打開了喔"}
    assert slow_path.narration_text("progress", [_task()], fact="卡了一下") is None
    cloud.reply = {"content": "我這就幫你關掉它"}
    assert slow_path.narration_text("result", [_task([("control_mac_app", {}, False)])], fact="沒能打開 Safari") is None
    cloud.reply = {"content": "哼，Safari 本座開好了"}
    ok = _task([("control_mac_app", {"app_name": "Safari", "action": "open"}, True)])
    assert slow_path.narration_text("result", [ok], fact="打開了 Safari") == "哼，Safari 本座開好了"
    assert memory.STORE.chat_turns() == []  # 旁白不寫進任何軌道


def test_narration_without_cloud_is_none():
    assert slow_path.narration_text("result", [_task()], fact="打開了 Safari") is None


# ---------- 重啟的對象檢查（計畫 2026-12-15-chat-agent-handoff §3.6；R0 2026-12-16：「行事曆」只在已安裝 App 的顯示名稱裡） ----------
def test_named_in_accepts_the_installed_display_name(installed_apps):
    installed_apps({"行事曆": "Calendar", "Calendar": "Calendar"})
    assert slow_path.named_in("control_mac_app", "Calendar", "幫我開行事曆然後看今天行程")
    assert slow_path.named_in("control_mac_app", "Notes", "我幫你打開備忘錄")  # 詞庫別名照舊
    assert not slow_path.named_in("control_mac_app", "Safari", "幫我開行事曆然後看今天行程")
    assert not slow_path._mentioned("control_mac_app", "Calendar", "幫我開行事曆")  # 「它」的對象守門不變（只看詞庫）


def test_named_in_only_widens_apps(installed_apps):
    installed_apps({"行事曆": "Calendar"})
    assert not slow_path.named_in("open_project", "Calendar", "幫我開行事曆")
