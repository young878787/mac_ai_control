# 0035 端點偵測可接 smart-turn（預設關）

- 狀態：採用（修改 [0003](0003-client-endpoint-detection.md) 第 2 條）
- 日期：2026-12-03
- 來源：[smart-turn 計畫](../plans/completed/2026-12-03-smart-turn.md)；使用者 2026-12-03 決定

## 背景

[0003](0003-client-endpoint-detection.md) 的端點偵測只看文字：句子是否被 Fast Path 命中。文字判斷不出來（交給 LLM 的長尾句、英文、日文）時要靜音 1.3 秒才收句。[pipecat-ai/smart-turn](https://github.com/pipecat-ai/smart-turn) v3.2 是聽整輪音訊判斷「講完了沒」的小模型（CPU int8 ONNX，8.68 MB，BSD-2，23 種語言含中日英）。

## 決定

1. 新增 `stt/smart_turn.py`：`SmartTurn`（onnxruntime，特徵用 numpy 實作 Whisper log-mel，與 `WhisperFeatureExtractor` 誤差 < 1e-4，不引入 `transformers`）與 `TurnProbe`（client 留住最近 9 秒音訊，偵測器停頓時取出整輪）。
2. 只補強、不取代：`EndpointDetector` 只對文字判斷為 unknown 的句子，在靜音 ≥ 0.2 秒、說完後 partial 已更新且穩定時問一次；機率 ≥ `EP_SMART_TURN_PROB` 就收句（reason=`smart_turn`），否則保底靜音改 2.0 秒；模型出錯或缺檔退回 1.3 秒。Fast Path 命中（complete）與 incomplete 不受影響，**smart-turn 不能否決 Fast Path**。
3. 不改 STT 語言（仍 `zh-TW`），不新增語料。
4. **預設關**（`EP_SMART_TURN_ENABLED = False`）。理由是實測（下節）。

## 實測（2026-12-03，本機，`bench/human` 40 段，離線，說完後 0.2 秒處取機率）

- 推論（含特徵）單執行緒 p50 45 ms、p99 55 ms；4 條 intra-op 執行緒 p50 15 ms，所以 `SMART_TURN_THREADS = 4`。
- 說完處（A、C、E、F）機率多數 0.8～0.99，但「鎖定螢幕」0.04～0.11、「靜音」0.21～0.4、E04 結尾 0.01：完整的短指令會被判沒講完（這些句子 Fast Path 命中，不受影響）。
- 句中停頓處（B 類，停 0.6～1.0 秒）機率也常 ≥ 0.9（例如「音量調到｜五十」0.94～0.98、「打開｜小算盤」0.81）：**停頓與句尾分不開**，任何門檻都會同時誤切句中停頓。
- 官方 benchmark 中文 85.8%（日 96.2%、英 94.3%）；README 也說不適合很短的音訊，這份語料幾乎都是 1～3 秒的短指令，與 smart-turn 設計的場景不同。
- 沒有長尾句與英文、日文的語料，無法量出對 unknown 句子的實際效果。

## 後果

- 預設行為與沒有 smart-turn 時逐字相同；要開時改 `config.EP_SMART_TURN_ENABLED`，用 `scripts/stt_bench.py run --smart-turn` 與不加的那次 A/B 比對 S1、Q1、Q3 後再決定。
- 還沒有證據證明開了更準；開之前要有 unknown 類句子的語料。
- `endpoint.py` 仍在 C4 熱路徑：只收注入的 `turn_probe`，不 import onnxruntime。
