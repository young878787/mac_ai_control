"""smart-turn v3.2（pipecat-ai/smart-turn，CPU int8 ONNX）：拿一輪的音訊判斷「講完了沒」。

輸入 16 kHz mono int16 PCM（整輪，超過 8 秒只取最後 8 秒，不足則在前面補零），輸出「這一輪已經講完」的機率。
特徵是 Whisper 的 log-mel（80 bins、8 秒＝800 幀），用 numpy 實作，不需要 transformers；與
`WhisperFeatureExtractor(chunk_length=8)` 的對照測試在 tests/unit/stt/test_smart_turn.py。"""
import time
from collections import deque
from functools import lru_cache
from typing import Optional

import numpy as np
import onnxruntime as ort

from mac_ai import config

SAMPLE_RATE = 16000
MAX_SECONDS = 8
MAX_SAMPLES = MAX_SECONDS * SAMPLE_RATE
N_FFT, HOP, N_MELS = 400, 160, 80


def _hz_to_mel(f: np.ndarray) -> np.ndarray:
    """Slaney 刻度（librosa 預設、Whisper 用的）：1 kHz 以下線性，以上取對數"""
    f = np.asarray(f, dtype=np.float64)
    mel = f / (200.0 / 3)
    log = f >= 1000.0
    mel[log] = 15.0 + np.log(f[log] / 1000.0) / (np.log(6.4) / 27.0)
    return mel


def _mel_to_hz(m: np.ndarray) -> np.ndarray:
    m = np.asarray(m, dtype=np.float64)
    f = m * (200.0 / 3)
    log = m >= 15.0
    f[log] = 1000.0 * np.exp((np.log(6.4) / 27.0) * (m[log] - 15.0))
    return f


@lru_cache(maxsize=1)
def _mel_filters() -> np.ndarray:
    """(N_MELS, N_FFT//2+1)，slaney 正規化"""
    freqs = np.linspace(0, SAMPLE_RATE / 2, 1 + N_FFT // 2)
    mel_f = _mel_to_hz(np.linspace(_hz_to_mel(np.array([0.0]))[0], _hz_to_mel(np.array([SAMPLE_RATE / 2.0]))[0], N_MELS + 2))
    ramps = np.subtract.outer(mel_f, freqs)
    fdiff = np.diff(mel_f)
    lower = -ramps[:-2] / fdiff[:-1, None]
    upper = ramps[2:] / fdiff[1:, None]
    weights = np.maximum(0.0, np.minimum(lower, upper))
    return (weights * (2.0 / (mel_f[2:N_MELS + 2] - mel_f[:N_MELS]))[:, None]).astype(np.float32)


def log_mel(audio: np.ndarray) -> np.ndarray:
    """audio：float32、剛好 MAX_SAMPLES 個樣本、已正規化到零均值單位變異。回傳 (N_MELS, 800) float32"""
    padded = np.pad(audio, N_FFT // 2, mode="reflect")
    n_frames = 1 + (len(padded) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n_frames)[:, None]
    window = np.hanning(N_FFT + 1)[:-1].astype(np.float32)  # periodic Hann
    power = np.abs(np.fft.rfft(padded[idx] * window, axis=1)) ** 2
    spec = _mel_filters() @ power.T[:, :-1]  # 丟掉最後一幀，剛好 800 幀
    spec = np.log10(np.maximum(spec, 1e-10))
    spec = np.maximum(spec, spec.max() - 8.0)
    return ((spec + 4.0) / 4.0).astype(np.float32)


def features(pcm: bytes) -> np.ndarray:
    """int16 PCM → (1, N_MELS, 800)。與官方 inference.py 相同的順序：先取最後 8 秒並在前面補零，再做零均值單位變異正規化"""
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if len(audio) > MAX_SAMPLES:
        audio = audio[-MAX_SAMPLES:]
    elif len(audio) < MAX_SAMPLES:
        audio = np.pad(audio, (MAX_SAMPLES - len(audio), 0))
    audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
    return log_mel(audio)[None, :, :]


class SmartTurn:
    """predict() 回傳 0~1：越高越像這一輪已經講完。沒有跨次狀態（只記耗時 infer_ms），但不保證多執行緒同時呼叫；一個麥克風串流用一個實例"""

    def __init__(self, model_path=config.SMART_TURN_MODEL_PATH):
        opts = ort.SessionOptions()
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = config.SMART_TURN_THREADS
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._session = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self.infer_ms: "deque[float]" = deque(maxlen=4096)  # 含特徵計算；供效能驗收

    def predict(self, pcm: bytes) -> float:
        t = time.perf_counter()
        out = self._session.run(None, {"input_features": features(pcm)})[0]
        self.infer_ms.append((time.perf_counter() - t) * 1000)
        return float(np.asarray(out).reshape(-1)[0])


class TurnProbe:
    """接在 SttClient 與 EndpointDetector 之間：client 每個 chunk 呼叫 feed() 留住最近的音訊，
    偵測器停頓時呼叫 probe(speech_start, now) 取出「開口前一點到現在」這一輪整段交給模型。
    時間是單調時鐘秒數（與 EndpointDetector 同一個時鐘）；模型出錯回傳 None，由偵測器退回原本的靜音門檻"""

    KEEP_S = MAX_SECONDS + 1.0  # 模型只看最後 8 秒，多留 1 秒避免對齊誤差

    def __init__(self, model: SmartTurn, pre_roll_s: float = config.EP_SMART_TURN_PRE_ROLL_S):
        self.model = model
        self._pre_roll_s = pre_roll_s
        self.last_ms: Optional[float] = None
        self.reset()

    def reset(self) -> None:
        self._buf = bytearray()
        self._end_t = 0.0

    def feed(self, chunk: bytes, end_t: float) -> None:
        """chunk 最後一個樣本的時間是 end_t"""
        self._buf += chunk
        keep = int(self.KEEP_S * SAMPLE_RATE) * 2
        if len(self._buf) > keep:
            del self._buf[:len(self._buf) - keep]
        self._end_t = end_t

    def __call__(self, start: float, now: float) -> Optional[float]:
        end = len(self._buf) - round((self._end_t - now) * SAMPLE_RATE) * 2
        begin = end - round((now - start + self._pre_roll_s) * SAMPLE_RATE) * 2
        end = min(max(end, 0), len(self._buf))
        begin = max(begin, 0)
        if end - begin < SAMPLE_RATE // 2 * 2:  # 不到 0.5 秒：官方說不適合極短音訊
            return None
        try:
            p = self.model.predict(bytes(self._buf[begin:end]))
        except Exception:  # noqa: BLE001  # 模型或 onnxruntime 任何錯誤都不能讓收音停下，退回原本的門檻
            return None
        self.last_ms = self.model.infer_ms[-1]
        return p
