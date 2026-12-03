"""EndpointDetector 的 smart-turn：只對 unknown 的句子、停頓時問一次；講完就收，沒講完保底 2.0 秒，無法判斷退回 1.3 秒"""
import pytest

from support.endpoint import W, Sim
from test_endpoint import spoke


class Probe:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, start, now):
        self.calls.append((start, now))
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def run(cls, probe, lag=0.3):
    s = Sim(cls=cls, turn_probe=probe)
    spoke(s, seconds=1.5, lag=lag)
    return s, lag + s.silence_until_decision()  # 從說完算起


def test_complete_verdict_flushes_as_soon_as_partial_is_updated_and_stable():
    probe = Probe(0.95)
    s, t = run("unknown", probe)
    d = s.decisions[0]
    assert d.reason == "smart_turn" and d.turn_prob == 0.95 and d.cls == "unknown"
    assert t == pytest.approx(0.3 + 0.10, abs=3 * W)  # partial 更新（說完後 0.3 s）＋穩定 0.10 s，遠小於 1.3 s
    assert len(probe.calls) == 1


def test_incomplete_verdict_waits_for_the_longer_guard_time():
    probe = Probe(0.3)
    s, t = run("unknown", probe)
    d = s.decisions[0]
    assert d.reason == "default" and d.turn_prob == 0.3
    assert t == pytest.approx(2.0, abs=2 * W)
    assert len(probe.calls) == 1  # 同一個停頓只問一次


def test_probe_returns_none_falls_back_to_default_threshold():
    probe = Probe(None)
    s, t = run("unknown", probe)
    assert s.decisions[0].reason == "default" and s.decisions[0].turn_prob is None
    assert t == pytest.approx(1.3, abs=2 * W)
    assert len(probe.calls) == 1


@pytest.mark.parametrize("cls", ["complete", "incomplete"])
def test_text_verdict_decides_complete_and_incomplete_sentences(cls):
    probe = Probe(0.0)  # 就算 smart-turn 說沒講完，也不改變文字判斷的結果
    s, t = run(cls, probe, lag=0.1)
    assert probe.calls == []
    assert s.decisions[0].reason == cls and s.decisions[0].turn_prob is None


def test_does_not_ask_before_partial_updates_after_speech_end():
    probe = Probe(0.99)
    s = Sim(cls="unknown", turn_probe=probe)
    spoke(s, seconds=1.5)  # partial 在說完的當下就定稿：引擎還沒對最後那段語音反應
    t = s.silence_until_decision()
    assert probe.calls == [] and s.decisions[0].reason == "default"
    assert t == pytest.approx(1.3, abs=2 * W)


def test_speaking_again_clears_the_verdict_and_asks_again_at_the_next_pause():
    probe = Probe(0.2, 0.9)
    s = Sim(cls="unknown", turn_probe=probe)
    spoke(s, text="幫我想一下", seconds=1.0, lag=0.3)
    s.silence(0.6)
    assert len(probe.calls) == 1 and s.decisions == []  # 第一次判沒講完
    spoke(s, text="幫我想一下晚餐吃什麼", seconds=1.0, lag=0.3)
    s.silence_until_decision()
    assert len(probe.calls) == 2 and probe.calls[1][1] > probe.calls[0][1]
    assert s.decisions[0].reason == "smart_turn" and s.decisions[0].partial == "幫我想一下晚餐吃什麼"
    assert probe.calls[0][0] == probe.calls[1][0]  # 兩次都是從這一輪開口算起：整輪重跑


def test_new_partial_version_discards_old_verdict():
    probe = Probe(0.2, 0.9)
    s = Sim(cls="unknown", turn_probe=probe)
    spoke(s, seconds=1.0, lag=0.3)
    s.silence(0.5)
    assert len(probe.calls) == 1
    s.partial("打開小算盤的")  # 引擎又吐了字
    s.silence_until_decision()
    assert len(probe.calls) == 2 and s.decisions[0].reason == "smart_turn"


def test_without_probe_behaviour_is_unchanged():
    s = Sim(cls="unknown")
    spoke(s, seconds=1.5, lag=0.3)
    assert 0.3 + s.silence_until_decision() == pytest.approx(1.3, abs=2 * W)
    assert s.decisions[0].reason == "default" and s.decisions[0].turn_prob is None
