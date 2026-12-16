# 計畫：端點偵測加入 smart-turn v3.2（CPU int8）

- 日期：2026-12-03
- 分支：`feat/smart-turn`
- 前置：[0003](../../decisions/0003-client-endpoint-detection.md)（本端端點偵測）、[0020](../../decisions/0020-stt-engine-xasr.md)（兩個辨識引擎共用 client 端點）

## 1. 目標與範圍

用 [pipecat-ai/smart-turn](https://github.com/pipecat-ai/smart-turn) v3.2（`smart-turn-v3.2-cpu.onnx`，8.68 MB，BSD-2）補強現有端點偵測：Silero VAD 偵測到停頓時，拿這一輪的整段音訊判斷「講完了沒」。模型支援中、日、英（官方 benchmark：日 96.2%、英 94.3%、中 85.8%；沒有臺灣華語數字）。

- 補強，不取代：文字完整度（`completeness.classify`）維持原樣。
- 只影響「文字判斷不確定」（`unknown`）的句子：原本靜音 1.3 秒才收。
- 不改 STT 語言（仍 `zh-TW`）；不新增語料。

## 2. 決定（使用者 2026-12-03 確認）

1. Fast Path 命中的句子（complete）**不讓 smart-turn 否決**，維持 0.35 秒。
2. smart-turn 判「沒講完」時，保底靜音改 2.0 秒（同 incomplete）。
3. 不改 STT 語言；中日英涵蓋由模型本身提供。
4. 不新增語料，用現有 `bench/human` 驗收。

## 3. 規則

| 文字判斷 | 靜音門檻 | 加上 smart-turn 後 |
|---|---|---|
| complete 且 partial 已更新 | 0.35 s | 不變 |
| unconfirmed | 0.6 s | 不變 |
| incomplete | 2.0 s | 不變 |
| unknown | 1.3 s | 靜音 ≥ 0.2 s、partial 已在說完後更新且穩定時跑一次；機率 ≥ 門檻→收句（reason=`smart_turn`）；否則門檻改 2.0 s；沒有模型或推論失敗→維持 1.3 s |

- 每段停頓每個 partial 版本只跑一次；重新開口後下一次停頓整段重跑；沒有 partial 文字、ASR 停滯時不跑。
- `EndpointDetector` 在 C4 熱路徑，只接收注入的 `turn_probe`，不 import onnx。
- 缺模型檔時停用，行為與沒有 smart-turn 逐字相同。

## 4. 實作步驟

1. `mac_ai/stt/smart_turn.py`：載入 ONNX、numpy 實作 Whisper log-mel（不引入 `transformers`）、`predict`。→ 驗證：與 `WhisperFeatureExtractor` 誤差 < 1e-4（有 `transformers` 才跑）。
2. `config.py` 加 `SMART_TURN_*`、`EP_SMART_TURN_*`。
3. `EndpointDetector` 加 `turn_probe`；`Decision` 加 `turn_prob`。→ 驗證：`test_endpoint.py` 假 probe 案例。
4. `SttClient` 保留最近音訊、提供 probe；`latency.jsonl` 加 `smart_turn_prob`、`smart_turn_ms`。`assistant.py` 組裝。
5. `scripts/stt_bench.py` 加 `--smart-turn` 開關。
6. 文件：README（下載與 sha256）、ARCHITECTURE、flows、testing.md、ADR 0035（修改 0003）、索引。

## 5. 驗收

| 項目 | 指令或步驟 | 通過標準 | 失敗時 |
|---|---|---|---|
| 單元測試 | `pytest tests/unit/test_smart_turn.py tests/unit/test_endpoint.py tests/unit/test_completeness.py` | 0 failed | 修到過 |
| 全部離線 | `pytest`、`cd desktop && node --test && npm run typecheck` | 0 failed | 修到過 |
| 規範 | `ruff check`、`ast-grep test && scan`、`lint-imports`、`check_file_lines.py`、`npm run lint` | 0 違規 | 不放寬規則 |
| 模型推論耗時 | 離線量每次 `predict` | p99 < 30 ms | 回報，不啟用 |
| 離線機率檢視 | 對 `bench/human` 每段在說完處與 B 類停頓處跑 `predict` | A／E／F 說完處多數 ≥ 門檻；B 類停頓處 < 門檻；列表回報 | 調門檻或回報，不硬過關 |
| 能啟動 | `python main.py` 啟動到收音迴圈、無例外；缺模型檔時同樣能啟動 | 不報錯 | 修到過 |
| 語音實機（不在本次） | `scripts/stt_bench.py run --corpus bench/human --mode client` 開關各一次比對 S1、Q1、Q3 | 需要先手動起 STT 伺服器；**本次不跑** | 日後由使用者執行 |

## 6. 風險

- 臺灣華語準確率未知；門檻只能依 `bench/human` 的離線機率檢視定，是否真的變準要靠日後實機 A/B。
- v3.2 沒有 changelog、官方 `inference.py` 仍寫 v3.1 檔名；輸入輸出以實際 `get_inputs()`／`get_outputs()` 為準。
- smart-turn 判講完時 partial 可能還沒吐完最後的字；因此要求 partial 在說完後更新且穩定才收句。

## 7. 實作結果（2026-12-03）

| 驗收項目 | 結果 |
|---|---|
| 單元測試、全部離線 | 通過：`pytest` 3440 passed、6 skipped；`node --test` 340 pass；`npm run typecheck`、`npm run lint` 無錯 |
| 規範 | 通過：`ruff`、`ast-grep test／scan`、`lint-imports`（5 kept）、`check_file_lines.py` |
| 推論耗時 p99 < 30 ms | 通過（調整後）：單執行緒 p99 55 ms 不過，改 4 條執行緒 p50 15 ms、p99 16 ms |
| 離線機率檢視 | **未通過**：B 類句中停頓處機率常 ≥ 0.9，與句尾分不開（詳見 [0035](../../decisions/0035-smart-turn.md)）。依「不硬過關」，功能做完但 `EP_SMART_TURN_ENABLED` 預設關 |
| 能啟動 | 通過：`tests/runtime/test_assistant.py::test_voice_loop_with_smart_turn_enabled_…` 用真的 Silero 與 smart-turn 模型跑完整收音迴圈；缺模型檔與預設關閉時行為不變 |
| 語音實機 A/B | 未執行（需手動起 STT 伺服器；不在本次範圍） |
