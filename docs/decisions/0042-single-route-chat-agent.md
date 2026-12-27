# 0042 移除本機 LLM：Fast Path → Chat → Agent 單一路線

- 狀態：採用（取代 [0037](0037-three-tier-routing.md) 第 1～5 條；修改 [0002](0002-stable-prompt-prefix.md)、[0007](0007-no-model-for-negation.md) 第 1、3、4 條、[0009](0009-cloud-optional.md) 第 1 條、[0038](0038-negation-scope.md) 的時間詞請求與 G1、[0039](0039-chat-agent-dual-track.md) 第 1、2、5、6、7 條；被 [0047](0047-windows-prompts-and-capture.md) 修改：提示詞每個平台一份）
- 日期：2026-12-26
- 來源：[單一路線計畫](../plans/active/2026-12-17-chat-dispatch.md) §1～§4、§6、§10；使用者 2026-12-17、2026-12-26 的決定（Q1～Q9、C1～C4）

## 背景

0037 之後，Fast Path 沒命中的句子要先過守門（G1、資訊提問、時間詞指稱），再由本機 4bit 模型規劃，最後依本機的結果分成五條雲端線。決定走哪條線的是詞表（`has_action_cue`、`_is_look_at_screen`、`needs_cloud`），每補一種說法就多一個例外，同一種句子也會因為本機模型選錯而走到不同的線。0039 的 `chat_agent` 線（Chat 一般回話＋Agent 靜默判斷）已經能處理所有情況，其他線都是它的特例。

## 決定

1. **一條路線**：Fast Path 沒命中的段，有雲端時一律先由前景 Chat 回話一次（不帶工具），再把原句與這次的回話交給背景 Agent 判斷要不要動手（`origin="chat"`）。沒有前置分流。
2. **移除本機 LLM**：`mlx_vlm.server`、本機規劃、本機看圖、`chat_reply` 全部刪除。2026-12-03 使用者選了保留本機，這次改成移除。
3. **工具只屬於 Fast Path 與 Agent**。同一句 Fast Path 用過的工具 Agent 不能再用（0037 第 6 條的封鎖沿用，範圍改成 Fast Path）。
4. **否定、敘述、提問只限制 Fast Path**：沒命中的由 Agent 依提示詞規則 8 判斷不動手，不在 slow 段加規則守門。Chat 的完成宣稱照樣由 `claims_done` 擋下。
5. **看畫面移到 Agent**，看到與查到的內容由 Chat 轉述（70 字內），Chat 失敗才送原文。
6. **沒有雲端**：有 Fast 候選（歧義而沒執行的第 1 名）才執行，其餘回固定句；不送任何網路請求、不建立任務。
7. `origin="chat"` 的任務看不到電源工具（沿用 0039）：睡眠與鎖定只靠 Fast Path 的規則。

## 後果

- 沒有雲端時能力下降，使用者接受（Q1）。
- 以前本機約 1 秒做完的句子，現在要等 Agent 規劃；常見的說法靠補 Fast Path 規則追回延遲。
- 每個沒命中的句子至少兩次雲端呼叫（Chat、Agent），閒聊也一樣。
- 否定句的安全改由 Agent 判斷，改 `AGENT_SYSTEM_PROMPT` 或換模型時要重跑 `python bench/chat_dispatch.py l2`。
- 開網頁與看畫面在不同的執行內容裡，「開 Chrome，辨識這個頁面」不再等頁面載完。
