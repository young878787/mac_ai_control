"""smart-turn：numpy 特徵與官方 WhisperFeatureExtractor 一致、模型輸出在 0~1、TurnProbe 取對這一輪的音訊"""
import numpy as np
import pytest

from mac_ai import config
from mac_ai.stt import smart_turn as st

needs_model = pytest.mark.skipif(not config.SMART_TURN_MODEL_PATH.exists(), reason="缺 AI_models/smart-turn-v3.2-cpu.onnx（下載方式見 README）")


def _pcm(seconds, seed=0, amp=3000):
    return np.random.default_rng(seed).normal(0, amp, int(seconds * 16000)).astype(np.int16).tobytes()


def test_features_shape_and_short_audio_is_padded_at_the_front():
    f = st.features(_pcm(1.0))
    assert f.shape == (1, 80, 800) and f.dtype == np.float32 and np.isfinite(f).all()
    long = st.features(_pcm(12.0))
    assert long.shape == (1, 80, 800)


def test_features_only_look_at_the_last_eight_seconds():
    tail = _pcm(8.0, seed=1)
    assert np.allclose(st.features(_pcm(3.0, seed=2) + tail), st.features(tail), atol=1e-6)


@pytest.mark.parametrize("seconds", [0.8, 3.0, 8.0])
def test_features_match_whisper_feature_extractor(seconds):
    transformers = pytest.importorskip("transformers")
    fe = transformers.WhisperFeatureExtractor(chunk_length=8)
    pcm = _pcm(seconds)
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    audio = np.pad(audio, (max(0, st.MAX_SAMPLES - len(audio)), 0))
    ref = fe(audio, sampling_rate=16000, return_tensors="np", padding="max_length", max_length=st.MAX_SAMPLES,
             truncation=True, do_normalize=True).input_features
    assert np.abs(ref - st.features(pcm)).max() < 1e-4


@needs_model
def test_model_returns_probability_and_records_latency():
    m = st.SmartTurn()
    p = m.predict(_pcm(2.0))
    assert 0.0 <= p <= 1.0 and len(m.infer_ms) == 1


class FakeModel:
    def __init__(self, result=0.8):
        self.result, self.got, self.infer_ms = result, [], [3.5]

    def predict(self, pcm):
        self.got.append(pcm)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _feed_seconds(probe, seconds, t0=0.0):
    """每 32 ms 一個 chunk，樣本值＝它是第幾個 chunk（之後可以認出切到哪一段）"""
    n = round(seconds / 0.032)
    for i in range(n):
        probe.feed(np.full(512, i + 1, dtype=np.int16).tobytes(), t0 + (i + 1) * 0.032)
    return t0 + n * 0.032


def test_probe_slices_from_speech_start_minus_pre_roll_to_now():
    model = FakeModel()
    probe = st.TurnProbe(model, pre_roll_s=0.2)
    end = _feed_seconds(probe, 3.0)
    assert probe(start=1.0, now=end) == 0.8
    pcm = np.frombuffer(model.got[0], dtype=np.int16)
    assert len(pcm) == pytest.approx((end - 1.0 + 0.2) * 16000, abs=512)
    assert pcm[0] == pytest.approx(round((1.0 - 0.2) / 0.032) + 1, abs=2) and pcm[-1] == 94  # 3.0 s ＝ 94 個 chunk（每個 32 ms）；最後一個是現在


def test_probe_excludes_audio_after_now():
    model = FakeModel()
    probe = st.TurnProbe(model, pre_roll_s=0.0)
    _feed_seconds(probe, 3.0)
    probe(start=0.5, now=2.0)  # now 比最後一個 chunk 早 1 秒：後面的音訊不算
    assert np.frombuffer(model.got[0], dtype=np.int16)[-1] == pytest.approx(2.0 / 0.032, abs=1)  # 差一個 chunk 以內


def test_probe_keeps_only_the_recent_audio():
    probe = st.TurnProbe(FakeModel())
    _feed_seconds(probe, 20.0)
    assert len(probe._buf) <= int(probe.KEEP_S * 16000) * 2


def test_probe_returns_none_on_model_error_or_too_little_audio():
    probe = st.TurnProbe(FakeModel(RuntimeError("boom")))
    end = _feed_seconds(probe, 2.0)
    assert probe(start=0.0, now=end) is None
    assert st.TurnProbe(FakeModel())(start=0.0, now=1.0) is None  # 還沒餵過音訊
    short = st.TurnProbe(FakeModel())
    end = _feed_seconds(short, 0.3)
    assert short(start=0.1, now=end) is None  # 不到 0.5 秒


def test_probe_reset_forgets_audio_and_records_last_latency():
    probe = st.TurnProbe(FakeModel())
    end = _feed_seconds(probe, 2.0)
    probe(start=0.0, now=end)
    assert probe.last_ms == 3.5
    probe.reset()
    assert probe(start=0.0, now=end) is None
