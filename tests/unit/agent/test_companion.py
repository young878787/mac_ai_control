"""前景 Chat 的 user 訊息（計畫 docs/plans/active/v1_0_chat_agent.md §6.3、§6.4；A1、A4、A6）：純敘事、兩條記憶軌道分開寫"""
import re

import pytest

from mac_ai import config
from mac_ai.router.chat import companion
from mac_ai.router.llm.cloud_client import agent_schemas

pytestmark = pytest.mark.unit

TOOL_NAMES = set(agent_schemas(True)) | {"chat_reply", "front_action", "site_search", "web_answer"}
NEUTRAL = config.COMPANION_MOOD


def _msg(scene="reply", **kw):
    kw.setdefault("mood", NEUTRAL)
    return companion.build_user_message(scene, **kw)


# ---------- 心情投影（A4）----------
def test_neutral_mood_is_the_spec_sentence():
    assert companion.mood_sentence(NEUTRAL) == "它現在心情不好不壞，有力氣鬥嘴，但沒打算沒完沒了。"


@pytest.mark.parametrize("mood, expect", [
    ({"pleased": 0.7}, "它現在開心到快藏不住，有力氣鬥嘴，但沒打算沒完沒了。"),
    ({"pleased": 0.7, "shy": 0.4}, "它現在開心到快藏不住，又明顯在害羞，有力氣鬥嘴，但沒打算沒完沒了。"),
    ({"pleased": 0.7, "shy": 0.2}, "它現在開心到快藏不住，有力氣鬥嘴，但沒打算沒完沒了。"),  # 輔助情緒不到主要的一半：不提
    ({"genuinely_angry": 0.2, "masking_positive_feeling": 0.8}, "它現在有點不爽，嘴比平常更硬，有力氣鬥嘴，但沒打算沒完沒了。"),
    ({"sad_or_hurt": 0.4, "masking_positive_feeling": 0.2, "wants_continue_interaction": 0.9},
     "它現在覺得受傷，難得想坦率撒嬌，很想繼續聊下去。"),
    ({"wants_continue_interaction": 0.1}, "它現在心情不好不壞，懶得多講。"),
])
def test_mood_projection_uses_mood_v1_levels_and_axes(mood, expect):
    assert companion.mood_sentence(mood) == expect


@pytest.mark.parametrize("va, expect", [
    ((2.6, 6.3), "又急又煩"), ((3.0, 3.2), "有點悶"), ((8.4, 6.8), "很興奮"), ((7.0, 4.0), "心情不錯"),
    ((5.0, 7.0), "有點激動"),
])
def test_va_becomes_one_plain_intuition_without_numbers(va, expect):
    s = companion.intuition_sentence(va)
    assert s == f"它直覺對方這句聽起來{expect}，這種事放在心裡就好。" and not re.search(r"\d", s)


@pytest.mark.parametrize("va", [None, (5.0, 3.7), (5.5, 6.0)])
def test_neutral_or_missing_va_says_nothing(va):
    assert companion.intuition_sentence(va) is None


# ---------- 開場別重複 ----------
@pytest.mark.parametrize("reply, lead", [("哼，誰叫你不好好休息。", "哼"), ("欸你又熬夜！", "欸你"), ("本座今天心情好就幫你", "本座"),
                                         ("……", None), ("", None)])
def test_opener_is_the_lead_before_punctuation_or_two_chars(reply, lead):
    assert companion.opener(reply) == lead


def test_opener_sentence_names_the_last_two_leads():
    assert companion.opener_sentence(["哼，好啦。", "欸你，又來了。"]) == "前兩次它用「哼」「欸你」開場，同一招再用就遜了。"
    assert companion.opener_sentence(["好啦好啦。"]) == "上一次它用「好啦」開場，同一招再用就遜了。"
    assert companion.opener_sentence([]) is None


# ---------- 兩條軌道分開寫（A4）----------
def test_message_follows_the_spec_order():
    turns = [{"user_text": "今天好累喔", "chat_reply": "哼，誰叫你不好好休息。"}]
    actions = [{"intent": "打開 Chrome", "calls": [], "fact_summary": "打開了 Google Chrome", "status": "ok", "origin": "task"}]
    board = [{"intent": "幫我整理巴哈熱門", "step": (2, 3), "elapsed_s": 6, "state": "running"}]
    msg = _msg(utterance="好無聊喔", chat_turns=turns, actions=actions, board=board, va=(3.0, 3.2))
    assert msg.splitlines() == [
        "稍早，使用者說「今天好累喔」，它回了「哼，誰叫你不好好休息。」。",
        "剛剛背景裡「打開 Chrome」那件事收工了，那時打開了 Google Chrome。",
        "現在背景裡，「幫我整理巴哈熱門」那件事正在做第 2 步（共 3 步），已經過了 6 秒。",
        "使用者剛剛說：「好無聊喔」。",
        companion.SCENES["reply"],
        "它現在心情不好不壞，有力氣鬥嘴，但沒打算沒完沒了。它直覺對方這句聽起來有點悶，這種事放在心裡就好。上一次它用「哼」開場，同一招再用就遜了。",
        companion.CLOSING,
    ]


def test_fact_lines_show_the_latest_five_foreground_and_task_actions():
    actions = [{"intent": f"動作{i}", "calls": [], "fact_summary": f"做了事{i}", "status": "ok", "origin": "fast"} for i in range(4)] + [
        {"intent": "任務", "calls": [], "fact_summary": "事實", "status": "ok", "origin": "task"},
        {"intent": "打開小算盤", "calls": [], "fact_summary": "打開了 Calculator", "status": "ok", "origin": "fast"}]
    lines = companion.fact_lines(actions)
    assert lines == ["使用者說「動作1」時，它做了事1。", "使用者說「動作2」時，它做了事2。", "使用者說「動作3」時，它做了事3。",
                     "剛剛背景裡「任務」那件事收工了，那時事實。", "使用者說「打開小算盤」時，它打開了 Calculator。"]
    assert "使用者說「任務」" not in "".join(lines)  # 背景任務不套「使用者說」：同一句不寫兩次


@pytest.mark.parametrize("status, expect", [("ok", "使用者說「x」時，它動手做了。"), ("failed", "使用者說「x」時，它沒做成。")])
def test_foreground_action_without_fact_still_says_what_happened(status, expect):
    assert companion.fact_lines([{"intent": "x", "fact_summary": "", "status": status, "origin": "fast"}]) == [expect]


@pytest.mark.parametrize("status, expect", [("failed", "剛剛背景裡「x」那件事沒成，網路斷了。"),
                                            ("cancelled", "剛剛背景裡「x」那件事被喊停了，停手前做完的有：網路斷了。"),
                                            ("empty", "剛剛「x」那件事，小幫手看過，沒找到能動手的地方。")])  # L14
def test_fact_lines_say_how_the_task_ended(status, expect):
    assert companion.fact_lines([{"intent": "x", "fact_summary": "網路斷了", "status": status, "origin": "task"}]) == [expect]


@pytest.mark.parametrize("item, line", [
    ({"intent": "a", "step": None, "elapsed_s": 1.6, "state": "running"}, "現在背景裡，「a」那件事還在想要怎麼做，已經過了 1 秒。"),
    ({"intent": "a", "step": None, "elapsed_s": 0, "state": "queued"}, "現在背景裡，「a」那件事還在排隊，已經過了 0 秒。"),
    ({"intent": "a", "step": (1, 2), "elapsed_s": 3, "state": "running"}, "現在背景裡，「a」那件事正在做第 1 步（共 2 步），已經過了 3 秒。"),
    ({"intent": "a", "step": (0, 2), "elapsed_s": 3, "state": "awaiting"}, "現在背景裡，「a」那件事排好了，等使用者點頭。"),  # L14
    ({"intent": "a", "step": None, "elapsed_s": 2, "state": "created", "quiet": True}, "現在背景裡，「a」那件事還在看要不要動手，已經過了 2 秒。"),
])
def test_board_lines_match_the_board(item, line):
    assert companion.board_lines([item]) == [line]


def test_no_board_and_no_history_writes_nothing_extra():
    assert _msg(utterance="嗨").splitlines()[:2] == ["使用者剛剛說：「嗨」。", companion.SCENES["reply"]]


# ---------- 場景 ----------
def test_every_scene_formats_and_fills_the_optional_fact():
    for scene in companion.SCENES:
        s = companion.scene_sentence(scene, fact="打開了 Safari", n=8, utterance="原句", items="甲；乙")
        assert "{" not in s and "}" not in s
    assert companion.scene_sentence("failure") == "背景那件事沒成。它面子有點掛不住，但沒做到就是沒做到；要怪也只能怪電腦或網路。"
    assert companion.scene_sentence("slow", n=8).startswith("背景那件事弄了 8 秒還沒好。")


def test_narration_scenes_have_no_utterance_line_and_carry_the_last_narration():
    msg = _msg("result", fact="打開了 Safari", last_narration="哼，等一下就好")
    assert "使用者剛剛說" not in msg and "它記得上一次是這樣說的：「哼，等一下就好」" in msg
    assert "它直覺" not in _msg("result", fact="x", va=(2.0, 8.0))  # 直覺只在前景


def test_note_goes_before_the_scene():
    lines = _msg(utterance="別讓電腦睡眠", note=companion.G1_NOTE).splitlines()
    assert lines.index(companion.G1_NOTE) == lines.index(companion.SCENES["reply"]) - 1


# ---------- 不放的東西（A1、A6）----------
def test_message_has_no_markup_tool_names_numbers_urls_paths_or_status_marks():
    turns = [{"user_text": "打開 https://example.com/a?b=1 <b>", "chat_reply": "✅ 好啦 #1"}]
    actions = [{"intent": "找 ~/Documents/報告.pdf", "fact_summary": "❌ 在 /Users/owo/x.txt 找不到", "status": "failed", "origin": "task"}]
    msg = _msg("cancelled", utterance="幫我開 http://foo.test 跟 /Users/owo/a", fact="⚠️ 開了 https://bar.test",
               chat_turns=turns, actions=actions, va=(2.0, 8.0))
    for bad in ("<", ">", "#", "http", "/Users/", "~/", "✅", "❌", "⚠", "名稱對照", "目前視窗", "截圖", "畫面", "2.0", "8.0"):
        assert bad not in msg, bad
    assert not any(name in msg for name in TOOL_NAMES)
    assert "70 字" in msg and "某個網址" in msg and "某個路徑" in msg
