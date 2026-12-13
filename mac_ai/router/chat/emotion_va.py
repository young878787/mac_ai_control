"""使用者句子的情緒（valence／arousal，1～9）：BERT 的 ONNX INT8 模型，CPU 推論（計畫 docs/plans/active/v1_0_chat_agent.md §6.1）。
推論部分移植自 cmu_chat 的 backend/app/emotion.py（OnnxScorer）：只看當句、不做跨輪的平滑。結果只給 Chat 的 user 訊息轉成一句白話的直覺，
數值不送雲端、不進路由。模型檔缺少或推論失敗時回 None、只警告一次，Chat 照常。不在熱路徑（C4 禁止 Fast Path 引用）。"""
from functools import lru_cache
from pathlib import Path
from typing import Optional, Tuple

from mac_ai import config

ONNX_FILE = "emotion_va_int8.onnx"
TOKENIZER_FILE = "tokenizer.json"
VA_MIN, VA_MAX = 1.0, 9.0
MAX_LENGTH = 256
INTRA_OP_THREADS = 2  # cmu_chat 用 4；這裡與語音辨識、VAD 共用 CPU，先用 2

_warned = False


class _Scorer:
    def __init__(self, model_dir: Path):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        onnx_path, tok_path = model_dir / ONNX_FILE, model_dir / TOKENIZER_FILE
        if not onnx_path.is_file() or not tok_path.is_file():
            raise FileNotFoundError(f"缺少情緒模型檔（{model_dir.name}/{ONNX_FILE}、{TOKENIZER_FILE}）")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = INTRA_OP_THREADS
        self.np = np
        self.session = ort.InferenceSession(str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(tok_path))
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(max_length=MAX_LENGTH, strategy="longest_first")

    def __call__(self, text: str) -> Tuple[float, float]:
        enc = self.tokenizer.encode("", text)  # 第一段固定空字串，與訓練格式一致（cmu_chat ADR 0006）
        feeds = {k: self.np.array([v], dtype=self.np.int64)
                 for k, v in (("input_ids", enc.ids), ("token_type_ids", enc.type_ids), ("attention_mask", enc.attention_mask))}
        (va,) = self.session.run(["va_logits"], feeds)
        return (float(min(VA_MAX, max(VA_MIN, va[0][0]))), float(min(VA_MAX, max(VA_MIN, va[0][1]))))


@lru_cache(maxsize=1)
def _scorer() -> Optional[_Scorer]:
    try:
        return _Scorer(config.EMOTION_MODEL_DIR)
    except Exception as e:  # 缺檔、缺套件、模型壞掉：都當作沒有情緒模型
        _warn(f"⚠️ 情緒模型無法使用（{type(e).__name__}: {e}），Chat 照常、不帶情緒直覺")
        return None


def _warn(msg: str) -> None:
    global _warned
    if not _warned:
        _warned = True
        print(msg)


@lru_cache(maxsize=256)
def score(text: str) -> Optional[Tuple[float, float]]:
    """(V, A)；同一句只推論一次（Chat 與旁白可能對同一句開口好幾次）。沒有模型或失敗回 None"""
    s = _scorer()
    if s is None:
        return None
    try:
        return s(text)
    except Exception as e:
        _warn(f"⚠️ 情緒模型推論失敗（{type(e).__name__}），Chat 照常、不帶情緒直覺")
        return None


def warmup() -> bool:
    """啟動時先載入模型、跑一句（首次載入約數百毫秒，不讓第一句 Chat 付）；回傳模型能不能用"""
    return score("你好") is not None


def reset() -> None:
    """測試用：清掉快取與警告狀態"""
    global _warned
    _warned = False
    _scorer.cache_clear()
    score.cache_clear()
