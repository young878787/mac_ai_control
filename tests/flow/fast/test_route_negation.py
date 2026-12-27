"""否定守門看範圍（計畫 2026-12-12-negation-scope）：每句的路線（Fast 動作或 slow 段）。守門只擋 Fast Path，
slow 段由前景 Chat 與背景 Agent 判斷（ADR 0042；整條路由見 test_route_guard.py）。
句子：A 純阻止、B 反向指令、C 敘述、D 含否定或敘述詞的真指令（2026-12-12 實驗的 31 句），加上探測句。純比對，不跑模型"""
import pytest

import mac_ai.router as r
from mac_ai.router.intent.fast_path import FastPathMatcher, canonicalize_clause, negation_blocked
from mac_ai.router.slow_path import NO_CLOUD_REPLY
from support.fakes.cloud import tc
from support.fakes.cloud_script import Script

SLOW = ("slow", None)


def _route(text):
    """照 pipeline 的分段：Fast 命中的子句各自一段，相鄰沒命中的子句合成一個 slow 段"""
    t = r.normalize_utterance(text)
    m = FastPathMatcher()
    out, slow = [], []
    for clause in m.split_clauses(t):
        hit = m.match(clause, whole=t)
        if hit is None:
            slow.append(clause)
            continue
        if slow:
            out.append(SLOW)
            slow = []
        out.append(("fast", hit.actions))
    if slow:
        out.append(SLOW)
    return out


A = ["不要鎖定螢幕", "先不要鎖螢幕", "我不想鎖定螢幕", "不要打開深色模式", "不用關掉Safari", "不要關閉視窗", "不要把音量調到100",
     "別把螢幕調暗", "不要開小算盤", "不要關閉試窗", "不要金音", "先別鎖螢幕"]
C = ["剛剛鎖定螢幕了", "我已經打開小算盤了", "昨天把音量調到50", "剛才關掉Safari了", "我之前開過深色模式", "電腦剛剛自己睡眠了",
     "我剛剛叫你開什麼", "剛剛所定螢幕了"]
B = {
    "不要讓電腦睡眠": [("fast", [("keep_awake", {"minutes": 60})])],
    "不要靜音了": [("fast", [("set_system_volume", {"mute": False})])],
    "螢幕不要那麼亮": [("fast", [("adjust_screen_brightness", {"direction": "down", "steps": 3})])],
    "不想用深色模式": [("fast", [("system_power_action", {"action": "dark_mode_off"})])],
    "電腦先不要睡喔": [("fast", [("keep_awake", {"minutes": 60})])],
    "電腦不要睡": [("fast", [("keep_awake", {"minutes": 60})])],
    "聲音不要那麼大": [("fast", [("volume_step", {"direction": "down"})])],
    "音量不要這麼小": [("fast", [("volume_step", {"direction": "up"})])],
    "聲音不要那麼吵": [("fast", [("volume_step", {"direction": "down"})])],
    "不要那麼大": [SLOW],  # 沒有主詞：不收
}
D = {
    "已經很晚了幫我調暗螢幕": [SLOW],
    "我不想再看了把 Safari 關掉": [SLOW, ("fast", [("control_mac_app", {"app_name": "Safari", "action": "quit"})])],
    "剛剛那個音量太小了調到五十": [SLOW],
    "不想聽了把音樂暫停": [SLOW],
}
# 只有『不／沒』接動作動詞、『甭』、整句『免了』：以前不算否定、會送本機模型（2026-12-12 探測）
GAP = ["不鎖螢幕", "不開", "免了", "甭開了", "沒開小算盤", "不再開 Safari", "電腦不鎖"]
# 假觸發詞：含否定字但不是否定（以前整句擋下）
PSEUDO = {
    "打開別的視窗": [SLOW],
    "特別幫我開 Safari": [SLOW],
    "沒關係幫我開 Safari": [SLOW],
    "有沒有新的郵件": [SLOW],
    "打開區別表.pdf": [("fast", [("find_file", {"name": "區別表", "kinds": ["pdf"], "filename": "區別表.pdf", "local_only": True,
                                                "action": "open"})])],
    "打開小算盤，別忘了存檔": [("fast", [("control_mac_app", {"app_name": "Calculator", "action": "open"})]), SLOW],  # 『別忘』照舊擋
}
# 照舊擋：假觸發詞之外還有真否定、問法、轉述別人、提醒
STILL_BLOCKED = ["不要開別的視窗", "特別不想開 Safari", "要不要鎖定螢幕", "別人說要開 Safari", "別忘了關 Safari"]
# 範圍切分（『了＋請求詞』）：切開後 Fast 命中的才執行；沒命中的和前半句合成一段，照舊走 slow 段
SCOPE = {
    "不要鎖螢幕了幫我開 Safari": [SLOW, ("fast", [("control_mac_app", {"app_name": "Safari", "action": "open"})])],
    "我不想上班了幫我開 Chrome": [SLOW, ("fast", [("control_mac_app", {"app_name": "Google Chrome", "action": "open"})])],
    "不要把 Safari 關掉": [SLOW],            # 沒有『了』：否定管到請求
    "不要幫我關掉 Safari": [SLOW],
    "我不想要你把 Safari 關掉": [SLOW],
    "把剛剛關掉的 Safari 打開": [SLOW],  # 沒有『了』不切；用時間詞指稱對象（改動 5）
    "我好累了把 Safari 關掉": [SLOW],  # 前半句沒被擋：不切，整句照一般流程
}
# 『不』沒有接動作動詞：不算否定
NOT_NEGATION = ["今天心情不錯", "不過今天好冷"]


@pytest.mark.parametrize("text", A + C)
def test_prohibitions_and_narratives_do_nothing(text):
    assert _route(text) == [SLOW]


@pytest.mark.parametrize("text, expected", [*B.items(), *D.items()])
def test_reverse_and_mixed_commands(text, expected):
    assert _route(text) == expected


@pytest.mark.parametrize("text", GAP)
def test_bare_negation_before_an_action_verb_is_blocked(text):
    assert _route(text) == [SLOW]


@pytest.mark.parametrize("text, expected", PSEUDO.items())
def test_pseudo_triggers_are_not_negation(text, expected):
    assert _route(text) == expected


@pytest.mark.parametrize("text", STILL_BLOCKED)
def test_real_negation_next_to_a_pseudo_trigger_is_still_blocked(text):
    assert _route(text) == [SLOW]


@pytest.mark.parametrize("text, expected", SCOPE.items())
def test_scope_ends_at_le_before_a_request(text, expected):
    assert _route(text) == expected


@pytest.mark.parametrize("text", NOT_NEGATION)
def test_bu_without_an_action_verb_is_not_negation(text):
    assert not negation_blocked(canonicalize_clause(r.normalize_utterance(text)))


@pytest.mark.parametrize("text", GAP + STILL_BLOCKED)
def test_real_negation_is_blocked_by_the_guard(text):
    assert negation_blocked(canonicalize_clause(r.normalize_utterance(text)))


def test_scope_split_runs_the_request_and_leaves_the_negated_part_to_chat_and_agent(cloud, sh, runner):
    cloud.reply = script = Script(chat=["好啦不看了"])
    out = r.process_voice_command("我不想再看了把 Safari 關掉")
    assert [s["kind"] for s in out["steps"]] == ["slow", "fast"] and out["steps"][1]["status"] == "ok"
    ran = list(sh)
    assert ran and runner.finish() == [] and sh == ran  # 請求已由 Fast Path 做完；前半句的 Agent 空計畫、不動手
    assert len(script.bodies["chat"]) == len(script.bodies["agent"]) == 1


# ---------- 用時間詞指稱對象：Fast Path 照舊擋（『剛剛』是敘述詞），由 Agent 判斷 ----------
REFERENCE = ["把剛剛關掉的 Safari 打開", "幫我把剛剛關掉的 Safari 打開", "打開剛剛關掉的那個", "關掉昨天開的小算盤"]


@pytest.mark.parametrize("text", REFERENCE)
def test_time_reference_is_not_fast(text):
    assert _route(text) == [SLOW]


def test_time_reference_is_done_by_the_agent(cloud, sh, runner):
    cloud.reply = Script(agent=[[tc("control_mac_app", {"app_name": "Safari", "action": "open"})]], chat=["好啦", "Safari 開好了"])
    r.process_voice_command("把剛剛關掉的 Safari 打開")
    (task,) = runner.tasks
    assert runner.finish() == ["Safari 開好了"] and task.kind == "succeeded" and sh


def test_time_reference_without_cloud_does_nothing(sh):
    text = "把剛剛關掉的 Safari 打開"
    assert r.process_voice_command(text)["replies"] == [NO_CLOUD_REPLY.format(text)] and sh == []
