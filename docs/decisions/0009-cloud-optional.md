# 0009 雲端是選用的加分：Slow Path 先問雲端，失敗退回本機

- 狀態：採用（改變原本「沒有雲端 API」的北極星；第 1 條的熔斷範圍被 [0024](0024-home-city-and-answer-timeout.md) 修改；第 1 條的雲端優先與退回本機、第 6 條的記憶被 [0037](0037-three-tier-routing.md) 修改；第 4、5 條被 [0039](0039-chat-agent-dual-track.md) 修改：雲端工具與提示詞分成 Chat、Agent 兩組；第 1 條被 [0042](0042-single-route-chat-agent.md) 修改：沒有本機 LLM，沒有雲端時只剩 Fast Path 與候選補救）
- 日期：2026-11-15（K5）、2026-11-16（K11 依 P0 實測）
- 來源：[端雲協同](../plans/completed/2026-11-15-cloud-hybrid.md) §3 K1～K13、§13.1

## 背景

本機 4bit 模型在聊天、知識問答、看畫面上能力有限。原提案是先用本機模型做 1-Token 分流再決定送不送雲端，但 P0 實測分流準確率只有 86/130（66%）、p50 593 ms，兩項都沒過；雲端直接規劃 p50 0.87 s，比「本機分流＋規劃」更快也更準。

## 決定

1. 不做分流。Slow 步驟在有金鑰時先問雲端（`_execute_cloud`），失敗（連線、逾時、429、5xx 熔斷 30 秒；401／403 本次執行停用）就在同一步退回本機。（**被 [0024](0024-home-city-and-answer-timeout.md) 修改**：`web_answer` 依摘錄回答那次逾時不熔斷，其他照舊。）（**被 [0037](0037-three-tier-routing.md) 修改**：改成本機先、需要時才上雲端，雲端失敗不退回本機聊天；所有雲端呼叫逾時都不熔斷。）
2. 雲端只用在 Slow Path 的規劃。`match()`、`completeness`、Fast Path、G1、本機搜尋 0 筆後的轉交都不碰雲端。
3. 沒有金鑰、`CLOUD_ENABLED=False`、`AI_API_URL` 不是 https 時，行為與沒有雲端逐字相同（有測試守住）。
4. 雲端有自己的 `CLOUD_SYSTEM_PROMPT`（XML、第三人稱，人格是可愛、熱情、簡潔；`reasoning_effort=low`）與 `CLOUD_TOOLS`。`chat_reply` 多一個 `text` 參數，因為這個模型只要有 `tool_calls` 就不寫文字（混合句 0/19 → 19/19）。
5. 雲端的工具呼叫一樣經過 `validate_calls`（信任邊界、對象守門、搜尋意圖守門、本機優先導向）。文字回覆只在「沒有工具」或「工具全部通過且成功」時採用，不可謊稱已執行。
6. 對話記憶（最近 5 輪、60 秒；**被 [0037](0037-three-tier-routing.md) 修改**：25 輪、程式執行期間一直保留，對象只看 60 秒內）只放 user 訊息，不記完整路徑、網址、截圖。句子有代名詞時，模型決定的 App／專案必須出現在本句、記憶或同句前面成功的步驟裡（`target_error`）。
7. 截圖可以送雲端（K7），格式用 JPEG（`sips` 不能寫 WebP，不加依賴）。

## 後果

- 調雲端提示詞要跑 `pytest -m cloud`（會產生費用），實測時開 `CLOUD_NO_CACHE`，因為 proxy 會逐字快取回應。
- 送雲端的資料範圍要擴大時（例如視窗標題、檔案路徑），先問使用者。
