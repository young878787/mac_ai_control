"""前景 Chat＋背景 Agent 的兩個純比對（計畫 docs/plans/active/v1_0_chat_agent.md §2.1、§2.2、A9）：動作詞與任務控制"""
import pytest

from mac_ai.router.lexicon import QUERY_CUES
from mac_ai.router.query_intent import has_action_cue, task_intent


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
