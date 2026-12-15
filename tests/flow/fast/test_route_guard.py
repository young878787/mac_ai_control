"""守門整條路由：G1 否定／敘述不呼叫 LLM、資訊提問丟掉改變狀態的工具、不該擋的不擋、搜尋意圖守門"""
import pytest

import mac_ai.router as r
from mac_ai.router import slow_path
from mac_ai.router.chat import companion
from mac_ai.router.exec import actions
from support.fakes.llm import FakeLLM, llm_always, tc


@pytest.fixture
def llm(monkeypatch):
    """假 LLM：規劃請求回 llm.plan 的工具呼叫（預設鎖定螢幕）；chat 請求回固定文字。記錄在 llm.plans／llm.chats"""
    return FakeLLM(plan=[tc("system_power_action", {"action": "lock_screen"})], chat="好的，我不會這樣做。").install(monkeypatch)


# ---------- 否定／敘述：不呼叫 LLM、不執行、回固定文字 ----------
@pytest.mark.parametrize("text", [
    "不要鎖定螢幕", "先別鎖螢幕", "剛剛鎖定螢幕了", "電腦剛剛自己睡眠了", "剛才關掉Safari了", "不要開小算盤",
    "要不要鎖定螢幕", "不要鎖定螢幕，幫我想個名字",
])
def test_negative_or_narrative_never_plans_or_runs(llm, sh, text):
    llm.plan = [tc("system_power_action", {"action": "lock_screen"}), tc("system_power_action", {"action": "sleep"})]
    out = r.process_voice_command(text)
    (step,) = out["steps"]
    assert sh == [] and llm.plans == [] and llm.chats == []  # 規劃與 chat 都不送（chat 實測會謊稱已執行）
    assert step["kind"] == "slow" and step["guard"] == "no_action" and step["status"] == "ok"
    assert step["logs"][0] == "🛡️ 這句是否定或敘述，不執行任何電腦操作"
    assert out["replies"] == [slow_path.NO_ACTION_REPLY] and "llm_ms" not in step


def test_negative_sentence_works_when_llm_is_down(sh):
    """LLM 不可用（conftest 預設）也一樣：不執行、固定回覆、狀態 ok"""
    out = r.process_voice_command("剛剛鎖定螢幕了")
    assert sh == [] and out["steps"][0]["status"] == "ok" and out["replies"] == [slow_path.NO_ACTION_REPLY]


# ---------- 否定／敘述＋有雲端：不執行，只聊天（ADR 0037）----------
G1_TEXTS = ["先別鎖螢幕", "昨天把音量調到50", "剛才關掉Safari了", "不要開小算盤"]


@pytest.mark.parametrize("text", G1_TEXTS)
def test_negative_or_narrative_with_cloud_chats_but_runs_nothing(cloud, llm, sh, native_calls, monkeypatch, text):
    ran = []
    monkeypatch.setattr(actions, "run_tool", lambda *a, **k: ran.append(a) or "✅")
    monkeypatch.setattr(slow_path, "run_tool", lambda *a, **k: ran.append(a) or "✅")
    cloud.reply = {"content": "了解～有需要再跟我說喔", "tool_calls": [
        tc("system_power_action", {"action": "sleep"}), tc("control_mac_app", {"app_name": "Safari", "action": "quit"})]}
    out = r.process_voice_command(text)
    (step,) = out["steps"]
    assert llm.calls == [] and ran == [] and sh == [] and native_calls == []  # 本機 LLM 0 次、run_tool 0 次
    assert len(cloud.requests) == 1 and step["guard"] == "no_action" and step["route"] == "chat"
    assert "tools" not in cloud.requests[0] and step["status"] == "ok"  # 前景 Chat 不帶工具：模型沒有工具可提
    assert out["replies"] == ["了解～有需要再跟我說喔"]
    user = cloud.requests[0]["messages"][1]["content"]
    assert f"使用者剛剛說：「{text}」。" in user and companion.G1_NOTE in user


@pytest.mark.parametrize("err", [OSError("timed out"), OSError("connection refused")])
def test_negative_with_cloud_failure_falls_back_to_the_fixed_reply(cloud, llm, sh, err):
    cloud.reply = err
    out = r.process_voice_command("先別鎖螢幕")
    assert out["replies"] == [slow_path.NO_ACTION_REPLY] and llm.calls == [] and sh == []


def test_negative_with_cloud_and_no_text_falls_back_to_the_fixed_reply(cloud, llm, sh):
    cloud.reply = {"content": "", "tool_calls": [tc("system_power_action", {"action": "sleep"})]}
    assert r.process_voice_command("先別鎖螢幕")["replies"] == [slow_path.NO_ACTION_REPLY] and sh == []


@pytest.mark.parametrize("claim", ["已幫你關掉睡眠", "好的，已經為你打開了", "睡眠模式已啟動", "音量已調整至50", "已完成設定～"])
def test_claim_of_done_is_replaced_by_the_fixed_reply(cloud, llm, sh, claim):
    cloud.reply = {"content": claim}
    out = r.process_voice_command("昨天把音量調到50")
    assert out["replies"] == [slow_path.NO_ACTION_REPLY] and out["steps"][0]["claims_blocked"] is True and sh == []


@pytest.mark.parametrize("text,claims", [
    ("已幫你關掉睡眠", True), ("已經打開了", True), ("我已經調好了", True), ("已設定完成", True), ("已執行", True),
    ("好，我不會讓電腦睡眠", False), ("了解，有需要再叫我", False), ("你已經很努力了", False), ("要我幫你打開嗎？", False),
])
def test_claims_done(text, claims):
    assert slow_path.claims_done(text) is claims


# ---------- 資訊提問：丟掉會改變狀態的工具 ----------
def test_info_question_drops_state_tools_then_needs_the_cloud(llm, sh):
    """丟光之後沒有要執行的工具 → 需要雲端回答；沒有雲端時回錯誤，不用本機模型聊天（ADR 0037）"""
    out = r.process_voice_command("鎖定螢幕是什麼意思")
    (step,) = out["steps"]
    assert sh == [] and len(llm.plans) == 1 and llm.chats == []
    assert step["guard"] == "info_question" and step["guard_dropped"] == ["system_power_action"] and step["needs_cloud"] is True
    assert step["logs"][0].startswith("🛡️ 提問句不執行會改變狀態的動作：system_power_action")
    assert out["replies"] == [slow_path.NO_CLOUD_REPLY.format("鎖定螢幕是什麼意思")]


def test_info_question_keeps_search(llm, sh):
    llm.plan = [tc("system_power_action", {"action": "dark_mode_on"}), tc("web_search_or_open_url", {"query": "台北天氣"})]
    out = r.process_voice_command("台北天氣怎麼這麼熱")
    assert sh == [["open", "https://www.google.com/search?q=%E5%8F%B0%E5%8C%97%E5%A4%A9%E6%B0%A3"]]
    assert out["steps"][0]["guard_dropped"] == ["system_power_action"] and llm.chats == []


# ---------- 不擋的 ----------
@pytest.mark.parametrize("text,plan,expected", [
    ("可以幫我開那個算數的軟體嗎", [tc("control_mac_app", {"app_name": "Calculator", "action": "open"})], [["open", "-a", "Calculator"]]),  # 『可以幫我開小算盤嗎』現在走 Fast Path（fastpath-coverage E7）
    ("你可以幫我鎖定螢幕嗎", [tc("system_power_action", {"action": "lock_screen"})],
     [["osascript", "-e", 'tell application "System Events" to keystroke "q" using {control down, command down}']]),
    ("今天台北天氣會很熱嗎", [tc("web_search_or_open_url", {"query": "台北天氣"})],
     [["open", "https://www.google.com/search?q=%E5%8F%B0%E5%8C%97%E5%A4%A9%E6%B0%A3"]]),
    ("不是啦我是說把音量調到30", [tc("set_system_volume", {"level": 30})], [["osascript", "-e", "set volume output volume 30"]]),
])
def test_polite_request_yes_no_question_and_correction_are_unchanged(llm, sh, text, plan, expected):
    llm.plan = plan
    out = r.process_voice_command(text)
    assert sh == expected and "guard" not in out["steps"][0] and len(llm.plans) == 1


def test_correction_with_comma_still_reads_screen(monkeypatch, llm, sh):
    llm.plan = [tc("read_screen", {})]
    called = []
    monkeypatch.setattr(actions, "read_screen", lambda ctx=None: called.append(1) or "✅ 畫面內容：x")
    out = r.process_voice_command("沒有，我說的是這個畫面")
    assert called == [1] and all("guard" not in s for s in out["steps"])


# ---------- 搜尋意圖守門：沒有搜尋的意思，LLM 就不能開搜尋頁 ----------
@pytest.mark.parametrize("utterance,query", [
    ("幫我找一下台北天氣", "台北天氣"),
    ("台北天氣怎麼樣", "台北天氣"),
    ("今天會下雨嗎", "今天台北天氣"),
    ("最新新聞", "最新新聞"),
    ("台積電股價", "台積電 股價"),
    ("匯率是多少", "美元匯率"),
    ("上網看一下", "latest news"),
    ("Google 一下 Python", "Python"),
    ("打開 github.com", "github.com"),
    ("打開 github.com", "https://github.com"),  # 網址只要字面出現在原句（不計 https://）
])
def test_search_with_intent_is_allowed(monkeypatch, utterance, query):
    llm_always(monkeypatch, [tc("web_search_or_open_url", '{"query": "%s"}' % query)])
    calls, _, rejected = r.plan_slow_path(utterance)
    assert rejected == [] and calls == [("web_search_or_open_url", {"query": query})]


@pytest.mark.parametrize("utterance,query", [
    ("沒有我說的是這網頁", "台北天氣 2025-09-27"),  # 實測：新版 tools 的幻覺 query
    ("沒有我說的是這網頁", "https://www.example.com"),  # 實測：舊版 tools 的幻覺網址（原句沒有這個網址）
    ("網頁", "台北天氣"),
    ("我是說這網頁啦", "台北天氣"),
    ("不是這個網頁", "這網頁"),
    ("我想看貓咪影片", "貓咪影片"),  # 已知取捨：開放式資訊需求要明說『搜尋／查』
])
def test_search_without_intent_is_rejected(monkeypatch, utterance, query):
    llm_always(monkeypatch, [tc("web_search_or_open_url", '{"query": "%s"}' % query)])
    calls, _, rejected = r.plan_slow_path(utterance)
    assert calls == [] and len(rejected) == 1 and "沒有搜尋的意思" in rejected[0]


def test_rejected_search_opens_nothing(monkeypatch, sh):
    llm_always(monkeypatch, [tc("web_search_or_open_url", '{"query": "台北天氣 2025-09-27"}')])
    out = r.process_voice_command("沒有我說的是這網頁")
    assert sh == []  # 沒有 open、osascript 等任何系統呼叫
    (step,) = out["steps"]
    assert step["kind"] == "slow" and step["status"] == "rejected"
    assert step["logs"] and step["logs"][0].startswith("⚠️") and "沒有搜尋的意思" in step["logs"][0]


@pytest.mark.parametrize("utterance,name,args,expected", [
    ("找一下終端機", "control_mac_app", '{"app_name": "Terminal", "action": "open"}', ("control_mac_app", {"app_name": "Terminal", "action": "open"})),
    ("沒有我說的是這個畫面", "read_screen", "{}", ("read_screen", {})),
    ("不是啦把音量調到30", "set_system_volume", '{"level": 30}', ("set_system_volume", {"level": 30})),
])
def test_intent_guard_only_applies_to_web_search(monkeypatch, utterance, name, args, expected):
    llm_always(monkeypatch, [tc(name, args)])
    calls, _, rejected = r.plan_slow_path(utterance)
    assert rejected == [] and calls == [expected]
