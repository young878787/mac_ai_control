"""前景 Chat＋背景 Agent 的兩個純比對（v1.0 計畫 §2.2、§6.6）：任務控制與回話裡的承諾"""
import pytest

from mac_ai.router.text.lexicon import QUERY_CUES
from mac_ai.router.intent.query_intent import task_intent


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
