# 0039 雙發：前景 Chat＋背景 Agent，Hook 閉環與旁白

- 狀態：採用（修改 [0037](0037-three-tier-routing.md) 第 2、5 條、[0009](0009-cloud-optional.md) 第 4、5 條；第 1、6、7 條被 [0042](0042-agent-perception-proposal.md) 修改：分線只看原句、刪 reply_check；Chat 的提議台詞只進 Agent 第二關與重啟；origin=chat 的 EMPTY 先走第二關）
- 日期：2026-12-12
- 來源：[v1.0 前景 Chat＋背景 Agent](../plans/completed/v1_0_chat_agent.md) §1～§6、§11；[早期設計稿](../plans/completed/2026-12-10-humanlike-chat.md)（已被 v1.0 取代）；[v1.0 實測修正](../plans/completed/2026-12-11-v1-live-fixes.md)；使用者 2026-12-11 的決定

## 背景

0037 之後，升級到雲端的句子仍由前景一次規劃、一次回話：動作做完才開口，使用者等著沒有回應；雲端又同時負責聊天與規劃工具，回覆會謊稱已執行。使用者要助手一邊做事一邊陪聊，而且不能說謊（說做了就真的做了）。

## 決定

1. **升級後分線，不再做前景雲端規劃**（修改 0037 第 2 條的後半）：`needs_cloud` 成立後由純函式 `cloud_lanes` 分成 answer／chat／reply_check／chat_agent／opening；後三者 `launch_agent` 交給背景 Agent，前景只呼叫一次 Chat。Fast Path 與本機規劃不變。
2. **G1 與「我住 X」改走前景 Chat**（修改 0037 第 5 條的提示詞部分）：Chat 的第三人稱純敘事提示詞，不帶工具，`claims_done` 照擋；沒有雲端回 `NO_ACTION_REPLY` 不變。
3. **雲端提示詞與工具分成兩組**（修改 0009 第 4 條）：Chat 不帶工具；Agent 用 `agent_tools`（不含 `chat_reply`，電源與深色模式拆開，`origin="chat"` 看不到電源工具）。`chat_reply` 的 `text` 參數刪除。
4. **Agent 的工具呼叫一樣過 `validate_calls`，另加 PREFLIGHT 與執行前安全網**（修改 0009 第 5 條）：PREFLIGHT 拒絕 `visible_tools` 看不到的工具；執行前 `safety_veto` 與 `front_action` 視窗漂移否決。完成與否只由 Hook 依工具結果決定，旁白不能謊稱已執行。
5. **狀態只有 `TaskManager.transition` 能改**，Hook 依優先序同步執行；旁白由 narrator 依門檻、節流、合併、讓位決定；`read_screen`／`web_answer` 只在是任務最後一步時直接送。
6. **Chat 與 Agent 的記憶分開**：Chat 對話軌（`chat_turns`）與 Agent 工具歷程軌（`action_history`）各自滑動視窗；旁白與導演訊息不進對話上下文，Chat 回覆與旁白不進 Agent 上下文。
7. **實測修正（2026-12-11）**：完成宣稱只從源頭處理（`G1_NOTE` 只陳述實際發生的事，不擴充 `claims_done`）；防止睡眠做成本機工具 `keep_awake`，只給 Fast Path 窄句型，Agent 看不到；Chat 看得到最近 5 筆工具歷程（含 Fast Path 的事實句）；本機什麼都沒選、沒有動作詞、不是要看畫面、不是會變的事實 → `chat_agent`（Chat 一般回話＋Agent `origin="chat"` 靜默判斷，排不出步驟就安靜結束）。本機提示詞收斂的草稿 live 未達標（看畫面類 18/18 → 10/18），維持原文，0002 不動。

## 後果

- 每句升級多 2～6 次雲端呼叫；背景結果比 `result` 事件晚到，桌面靠 `task_id` 對應。
- 「不用了」會取消進行中的任務，已做完的步驟不復原。
- `claims_done`、`promised_tools` 是詞表，抓不到所有說法；`attach_promise` 在鎖內檢查，消弭前景 Chat 與 EMPTY 任務的時間差。
- 背景任務在 `task_runner` 的 `agent-N` 執行緒，資源鎖（apps、browser、screen、system）只在任務之間互斥，前景句子優先（`foreground()` 讓位）；`command_worker` 仍是單執行緒。
- 已知缺口：EMPTY 旁白偶爾會說「再幫你按一次」這類沒做的事（R1 實測 3 則中 1 則），尚未處理。
