"""前景 Chat＋背景 Agent 的兩個純比對（計畫 docs/plans/active/v1_0_chat_agent.md §2.1、§2.2、A9）：動作詞與任務控制"""
import pytest

from mac_ai.router.text.lexicon import QUERY_CUES
from mac_ai.router.intent.query_intent import has_action_cue, task_intent


@pytest.mark.parametrize("word", QUERY_CUES["action_cue"])
def test_every_action_cue_word_counts(word):
    assert has_action_cue(f"好累喔，{word}一下好了")


@pytest.mark.parametrize("text", ["我今天好開心", "沒關係啦", "你開玩笑吧", "好無聊喔", "今天好累喔", "謝謝你喔，你好棒"])
def test_chat_without_action_words_is_not_an_action(text):
    assert not has_action_cue(text)


@pytest.mark.parametrize("word, intent", [(w, "status") for w in QUERY_CUES["task_status"]]
                         + [(w, "cancel") for w in QUERY_CUES["task_cancel"]])
def test_whole_sentence_task_words(word, intent):
    assert task_intent(word) == intent
    assert task_intent(f"{word}啦！") == intent  # 句尾語氣詞與標點不影響


@pytest.mark.parametrize("text", ["算了吧我自己來開 Chrome", "不用了解這個", "取消訂閱 YouTube", "好了沒問題", "你好了嗎我們走", "打開小算盤", ""])
def test_partial_or_longer_sentences_are_not_task_control(text):
    assert task_intent(text) is None


# ---------- 承諾要對得上計畫（§6.6、A10）----------
from mac_ai.router.slow_path import promised_tools  # noqa: E402

OPEN = {"control_mac_app", "open_project", "web_search_or_open_url", "site_search"}
QUERY = {"web_answer", "web_search_or_open_url", "site_search", "read_screen"}


@pytest.mark.parametrize("text, tools", [
    ("我去幫你開 Chrome", OPEN), ("幫你查一下喔", QUERY), ("哼，這就幫你關掉", {"control_mac_app", "front_action"}),
    ("馬上幫你調小聲", {"set_system_volume", "adjust_screen_brightness"}), ("我去放首歌給你聽", {"front_action", "control_mac_app", "web_search_or_open_url"}),
    ("幫你開 Chrome，順便幫你查天氣", OPEN | QUERY),
])
def test_concrete_promises_name_the_tools_that_fulfil_them(text, tools):
    assert promised_tools(text) == tools


@pytest.mark.parametrize("text", ["我看看", "好開心喔", "你查過了嗎", "我想想", "弄一下就好", "我才不幫你開", "看你開心我就放心了",
                                  "馬上就開心了", "這就放心了吧", "沒關係，幫你關心一下而已"])
def test_no_concrete_promise_is_an_empty_set(text):
    assert promised_tools(text) == frozenset()


# ---------- Chat 的提議（計畫 2026-12-15-chat-agent-handoff §3.3）：只是第二關的前置篩選 ----------
from mac_ai.router.intent.query_intent import proposal_cue  # noqa: E402


@pytest.mark.parametrize("text", ["我想打開你備忘錄偷看", "要不要我幫你放首歌", "本座來幫你調暗一點", "讓我看看你在忙什麼",
                                  "我去幫你查一下", "哼，本座這就幫你打開音樂調劑一下。"])
def test_lead_word_then_an_action_is_a_proposal(text):
    assert proposal_cue(text)


@pytest.mark.parametrize("text", ["好無聊喔", "我想想", "我才不幫你開", "別幫你關", "我想你了", "要不要休息一下", "你自己打開啦",
                                  "我來了，然後你去開窗", "已經好了啦"])
def test_no_lead_word_or_no_action_within_the_clause_is_not_a_proposal(text):
    assert not proposal_cue(text)


# ---------- L15：沒有追問詞表（要不要重做由 Agent 看「上次沒做成」判斷，計畫 2026-12-15-chat-agent-handoff §3.6） ----------
def test_no_retry_word_list_and_task_intent_is_only_status_or_cancel():
    assert not any("retry" in k for k in QUERY_CUES)
    words = [w for k in QUERY_CUES for w in QUERY_CUES[k]] + ["再試一次", "快點啦", "怎麼還沒開", "重新來一遍"]
    assert {task_intent(w) for w in words} <= {"status", "cancel", None}
    assert all(task_intent(w) is None for w in ["再試一次", "快點啦", "重新來一遍"])
