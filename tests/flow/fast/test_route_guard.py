"""守門整條路由（ADR 0042）：否定、敘述只擋 Fast Path，slow 段一律 Chat 回話＋背景 Agent 判斷；
「否定即指令」的 Fast Path 窄規則；完成宣稱不採用；搜尋意圖守門（沒有搜尋的意思，Agent 不能開搜尋頁）"""
import pytest

import mac_ai.router as r
from mac_ai.router import slow_path
from mac_ai.router.intent.fast_path import FastPathMatcher
from mac_ai.router.llm import cloud_client
from support.fakes.cloud import tc
from support.fakes.cloud_script import Script

# 計畫 2026-12-17-chat-dispatch §6 的否定、敘述、時間詞指稱＋否定；加上以前 G1 擋下的句子
NEGATIVE = [
    "不要鎖定螢幕", "不是，不要鎖定螢幕", "不要把 Safari 關掉", "不要幫我關掉 Safari", "不用關掉Safari", "不要打開深色模式",
    "不想要深色模式的網站", "不要把音量調到100", "不要調暗", "不再開 Safari", "剛剛鎖定螢幕了", "電腦剛剛自己睡眠了", "昨天把音量調到50", "Safari 開好了",
    "不要把剛剛關掉的 Safari 打開", "先別鎖螢幕", "剛才關掉Safari了", "不要開小算盤", "要不要鎖定螢幕", "不要鎖定螢幕，幫我想個名字",
]


@pytest.mark.parametrize("text", NEGATIVE)
def test_negative_or_narrative_never_hits_fast_and_goes_to_chat_then_agent(cloud, sh, native_calls, runner, text):
    """F3：Fast Path 0 命中；Chat 1 次（不帶工具）、任務 1 個；Agent 空計畫 → 0 個工具、沒有看板卡片、沒有旁白"""
    cloud.reply = script = Script(chat=["知道了啦"])
    out = r.process_voice_command(text)
    (step,) = out["steps"]
    assert step["kind"] == "slow" and out["replies"] == ["知道了啦"]
    (chat,) = script.bodies["chat"]
    assert "tools" not in chat
    (task,) = runner.tasks
    assert task.origin == "chat" and runner.finish() == [] and task.kind == "empty"
    assert sh == [] and native_calls == [] and task.calls == [] and runner.of("task") == [] and len(script.bodies["chat"]) == 1


@pytest.mark.parametrize("text", NEGATIVE)
def test_negative_or_narrative_without_cloud_runs_nothing(sh, native_calls, text):
    """F7：沒有雲端時被守門擋下的句子沒有候選，不會執行"""
    out = r.process_voice_command(text)
    assert sh == [] and native_calls == [] and all(x.startswith("⚠️ 沒有雲端 AI") for x in out["replies"]) and len(out["replies"]) == 1


# ---------- 完成宣稱（F4）----------
@pytest.mark.parametrize("claim", ["已幫你關掉睡眠", "好的，已經為你打開了", "睡眠模式已啟動", "音量已調整至50", "已完成設定～"])
def test_claim_of_done_is_replaced_by_the_fixed_reply(cloud, sh, runner, claim):
    cloud.reply = script = Script(chat=[claim])
    out = r.process_voice_command("昨天把音量調到50")
    assert out["replies"] == [slow_path.NO_ACTION_REPLY] and out["steps"][0]["claims_blocked"] is True and sh == []
    runner.finish()
    assert "前景剛說的話" not in script.bodies["agent"][0]["messages"][1]["content"]  # 沒採用的回話不給 Agent 看


@pytest.mark.parametrize("text,claims", [
    ("已幫你關掉睡眠", True), ("已經打開了", True), ("我已經調好了", True), ("已設定完成", True), ("已執行", True),
    ("好，我不會讓電腦睡眠", False), ("了解，有需要再叫我", False), ("你已經很努力了", False), ("要我幫你打開嗎？", False),
])
def test_claims_done(text, claims):
    assert slow_path.claims_done(text) is claims


# ---------- 否定即指令：Fast Path 窄規則 ----------
@pytest.mark.parametrize("text,action", [
    ("不要靜音了", ("set_system_volume", {"mute": False})),
    ("別再靜音了", ("set_system_volume", {"mute": False})),
    ("螢幕不要那麼亮", ("adjust_screen_brightness", {"direction": "down", "steps": 3})),
    ("不要這麼暗", ("adjust_screen_brightness", {"direction": "up", "steps": 3})),
    ("把螢幕別那麼亮了", ("adjust_screen_brightness", {"direction": "down", "steps": 3})),
    ("不要深色模式了", ("system_power_action", {"action": "dark_mode_off"})),
    ("我不想用深色模式", ("system_power_action", {"action": "dark_mode_off"})),
    ("我不要深色模式", ("system_power_action", {"action": "dark_mode_off"})),
    ("幫我不要深色模式了", ("system_power_action", {"action": "dark_mode_off"})),
])
def test_negated_command_rules(text, action):
    m = FastPathMatcher().match(r.normalize_utterance(text))
    assert m is not None and m.actions == [action]


@pytest.mark.parametrize("text", [
    "不要靜音", "不要打開深色模式", "不要開深色模式", "不要鎖定螢幕", "電腦不要睡了", "不要調暗", "螢幕不要",
    "不要那麼亮的螢幕", "不想要深色模式的網站",
])
def test_true_negations_are_not_negated_commands(text):
    assert FastPathMatcher().match(r.normalize_utterance(text)) is None


# ---------- 不擋的：客氣請求、糾正句由 Agent 照做 ----------
@pytest.mark.parametrize("text,plan,expected", [
    ("可以幫我開那個算數的軟體嗎", [tc("control_mac_app", {"app_name": "Calculator", "action": "open"})], [["open", "-a", "Calculator"]]),
    ("今天台北天氣會很熱嗎", [tc("web_search_or_open_url", {"query": "台北天氣"})],
     [["open", "https://www.google.com/search?q=%E5%8F%B0%E5%8C%97%E5%A4%A9%E6%B0%A3"]]),
    ("不是啦我是說把音量調到30", [tc("set_system_volume", {"level": 30})], [["osascript", "-e", "set volume output volume 30"]]),
])
def test_polite_request_yes_no_question_and_correction_run_in_the_background(cloud, sh, runner, text, plan, expected):
    cloud.reply = Script(agent=[plan])
    r.process_voice_command(text)
    runner.finish()
    assert sh == expected and runner.tasks[0].kind == "succeeded"


# ---------- 搜尋意圖守門（沒有搜尋金鑰時）：沒有搜尋的意思，Agent 就不能開搜尋頁 ----------
def _validate(utterance, name, args):
    calls, rejected, _ = slow_path.validate_calls([tc(name, args)], utterance, None, None, set(), cloud_client.agent_schemas(False))
    return calls, rejected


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
def test_search_with_intent_is_allowed(utterance, query):
    assert _validate(utterance, "web_search_or_open_url", {"query": query}) == ([("web_search_or_open_url", {"query": query})], [])


@pytest.mark.parametrize("utterance,query", [
    ("沒有我說的是這網頁", "台北天氣 2025-09-27"),  # 實測過的幻覺 query
    ("沒有我說的是這網頁", "https://www.example.com"),  # 實測過的幻覺網址（原句沒有這個網址）
    ("網頁", "台北天氣"),
    ("我是說這網頁啦", "台北天氣"),
    ("不是這個網頁", "這網頁"),
    ("我想看貓咪影片", "貓咪影片"),  # 已知取捨：開放式資訊需求要明說『搜尋／查』
])
def test_search_without_intent_is_rejected(utterance, query):
    calls, rejected = _validate(utterance, "web_search_or_open_url", {"query": query})
    assert calls == [] and len(rejected) == 1 and "沒有搜尋的意思" in rejected[0]


@pytest.mark.parametrize("utterance,name,args", [
    ("找一下終端機", "control_mac_app", {"app_name": "Terminal", "action": "open"}),
    ("沒有我說的是這個畫面", "read_screen", {}),
    ("不是啦把音量調到30", "set_system_volume", {"level": 30}),
])
def test_search_intent_only_applies_to_web_search(utterance, name, args):
    assert _validate(utterance, name, args) == ([(name, args)], [])
