"""防止睡眠整條路由（計畫 docs/plans/active/2026-12-11-v1-live-fixes.md §2.5）：否定守門之前的窄句型、時長、提前結束，
以及放寬守門前列出的誤觸發案例（紅線 4）。caffeinate 由 conftest 的 awake_spawns 換成假程序"""
import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router.intent.fast_path import FastPathMatcher
from support.fakes.cloud import forbid_cloud


def _match(text):
    return FastPathMatcher().match(r.normalize_utterance(text))


@pytest.mark.parametrize("text,minutes", [
    ("別讓電腦睡眠", 60), ("不要讓電腦睡眠", 60), ("先別讓電腦進入睡眠", 60), ("別讓螢幕休眠", 60), ("不要進入睡眠", 60),
    ("不要讓 Mac 睡眠兩小時", 120), ("幫我別讓電腦睡眠一個半小時", 90), ("不要讓電腦睡著兩個小時", 120),
    ("保持清醒30分鐘", 30), ("讓電腦保持清醒三個鐘頭", 180), ("防止電腦睡眠半小時", 30), ("防止睡眠", 60),
    ("讓電腦保持清醒十小時", 600),  # 上限由 keep_awake 處理
    ("電腦先不要睡喔", 60), ("電腦不要睡", 60), ("Mac 先別睡兩小時", 120),  # 只說『睡』要有主詞（計畫 2026-12-12-negation-scope Q2）
])
def test_keep_awake_sentences(text, minutes):
    m = _match(text)
    assert m is not None and m.actions == [("keep_awake", {"minutes": minutes})]


@pytest.mark.parametrize("text", ["我可以睡了", "電腦可以睡了", "Mac 可以睡覺了", "恢復睡眠", "恢復自動睡眠", "取消防止睡眠", "不用再保持清醒了"])
def test_allow_sleep_sentences(text):
    m = _match(text)
    assert m is not None and m.actions == [("keep_awake", {"minutes": 0})]


@pytest.mark.parametrize("text", [
    "昨天別讓電腦睡眠",            # 敘述
    "我沒有讓電腦睡眠",            # 『沒有』不在句型
    "不要讓電腦睡眠會很耗電嗎",    # 提問
    "別讓電腦睡眠模式打開",        # 整句錨定
    "不要讓我睡著",                # 主詞不是電腦
    "不要睡",                      # 太短，可能在跟人說話
    "不要睡覺",                    # 『睡覺』沒有主詞不收
    "不要讓電腦睡眠了",            # 『了』結尾可能是抱怨，交給守門
    "我可以睡了嗎",                # 提問
    "電腦不要睡了",                # 『了』結尾可能是抱怨
    "螢幕不要睡",                  # 只說『睡』的主詞只收電腦／mac
    "可以睡了",                    # 句首『可以』被 canonicalize 吃掉只剩『睡了』，太模糊
])
def test_misfire_cases_do_not_match(text):
    assert _match(text) is None


def test_true_sleep_sentence_is_unchanged():
    assert _match("讓電腦睡眠").actions == [("system_power_action", {"action": "sleep"})]


def test_whole_route_keeps_the_mac_awake_without_any_model(monkeypatch, awake_spawns):
    forbid_cloud(monkeypatch)
    out = r.process_voice_command("別讓電腦睡眠兩小時")
    (step,) = out["steps"]
    assert step["kind"] == "fast" and step["status"] == "ok" and [p.seconds for p in awake_spawns] == [7200]
    out = r.process_voice_command("電腦可以睡了")
    assert out["steps"][0]["status"] == "ok" and awake_spawns[0].terminated


def test_default_is_the_configured_hour():
    assert config.KEEP_AWAKE_DEFAULT_MINUTES == 60 and config.KEEP_AWAKE_MAX_MINUTES == 480
