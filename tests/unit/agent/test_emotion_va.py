"""使用者句子的 V／A（計畫 docs/plans/active/v1_0_chat_agent.md §6.1、A5）：缺檔回 None、只警告一次；同一句只推論一次"""
import pytest

from mac_ai import config
from mac_ai.router.chat import emotion_va

pytestmark = pytest.mark.unit


def test_missing_model_returns_none_and_warns_once(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "EMOTION_MODEL_DIR", tmp_path / "nothing")
    emotion_va.reset()
    assert emotion_va.score("今天好累喔") is None and emotion_va.score("考試一百分") is None and emotion_va.warmup() is False
    assert capsys.readouterr().out.count("情緒模型無法使用") == 1


def test_same_sentence_is_inferred_once(monkeypatch):
    runs = []

    class Fake:
        def __call__(self, text):
            runs.append(text)
            return (5.0, 3.0)

    emotion_va.reset()
    monkeypatch.setattr(emotion_va, "_scorer", lambda: Fake())
    assert [emotion_va.score("好無聊喔") for _ in range(3)] == [(5.0, 3.0)] * 3 and runs == ["好無聊喔"]
    emotion_va.score("另一句")
    assert runs == ["好無聊喔", "另一句"]


def test_inference_error_returns_none_and_warns_once(monkeypatch, capsys):
    def boom(text):
        raise RuntimeError("x")

    emotion_va.reset()
    monkeypatch.setattr(emotion_va, "_scorer", lambda: boom)
    assert emotion_va.score("一") is None and emotion_va.score("二") is None
    assert capsys.readouterr().out.count("情緒模型推論失敗") == 1


@pytest.mark.skipif(not (config.ROOT / "AI_models" / "cmu_emo_bert" / "onnx" / emotion_va.ONNX_FILE).is_file(), reason="沒有情緒模型檔")
def test_real_model_ranks_obvious_sentences(monkeypatch):
    """這台電腦有模型檔時：明顯的句子方向要對（R1 實測：被主管罵 V 2.6、考一百分 V 8.4）"""
    monkeypatch.setattr(config, "EMOTION_MODEL_DIR", config.ROOT / "AI_models" / "cmu_emo_bert" / "onnx")
    emotion_va.reset()
    sad, happy = emotion_va.score("今天被主管罵到想哭"), emotion_va.score("考試考一百分超開心")
    assert sad[0] < 4 < 6.5 < happy[0] and all(1 <= x <= 9 for x in sad + happy)
    emotion_va.reset()
