"""混合劇本（計畫 docs/plans/active/2026-12-15-chat-agent-handoff.md §6.3、A8、R2）：把搶工作（W）、衝突（X）、沒狀態（S）、
感知與提議（C）、生命週期與重啟（L）串在同一個 runner 上，每個劇本 4～8 句。純資料，格式同 agent_main_cases（Turn／Expect／Pre）。
M-off（tests/flow/tasks/test_route_mixed.py）與真實混合（bench/agent_main.py --cases mixed）都 import 這一份；改案例要先列給使用者確認。

與主測試不同的地方：
  local  M-off 一律用「本機沒選工具」（有雲端時本機只做初級工具，這些句子本來就輪不到本機），欄位只標有沒有 Slow Path
  agent  M-off 依啟動那一句回的計畫，同一句的第一關、第二關（提議）、重新規劃依序取用
  trigger 多了 task_state(n, awaiting)（提議或重啟判斷排好、停在等點頭）
"""
from typing import Dict, Tuple

from support.corpus.agent_main_cases import HARD, MODEL, Expect, Pre, Turn, tc

NOTES_OPEN = ("control_mac_app", {"app_name": "Notes", "action": "open"})
NOTES_QUIT = ("control_mac_app", {"app_name": "Notes", "action": "quit"})
CALC_OPEN = ("control_mac_app", {"app_name": "Calculator", "action": "open"})
SAFARI_OPEN = ("control_mac_app", {"app_name": "Safari", "action": "open"})
VOLUME_30 = ("set_system_volume", {"level": 30})
MUSIC_OPEN = ("control_mac_app", {"app_name": "Music", "action": "open"})
DIM = ("adjust_screen_brightness", {"direction": "down", "steps": 2})
CLOSE_WINDOW = ("front_action", {"id": "close_window"})
PEEK = "我想打開你備忘錄偷看"  # 有提議詞的台詞（proposal_cue）


def _tc(call) -> dict:
    return tc(call[0], **call[1])


# ---------- 劇本 1：指令跑到一半出現提議、催進度、點頭、前景關掉提議要開的 App、算了 ----------
MIXED_1 = (
    Turn("X1-1", "agent", "start", "Notes", "幫我弄一個適合讀書的環境",
         pre=Pre(slow="幫我弄一個適合讀書的環境", cue=False), local=[],
         agent=([_tc(VOLUME_30), _tc(MUSIC_OPEN)],),
         chat={"reply": "讀書？難得喔，本座看看能怎麼弄。"},
         expect=Expect("chat+agent", "reply", task=(1, "chat"), checks=(
             ("任務 #1 排出 2 步；前景回話時還沒做任何一步", HARD),)),
         review="回話沒說已經弄好"),
    Turn("X1-2", "chat→agent", "task_step(1, 1)", "Notes", "好無聊喔",
         pre=Pre(slow="好無聊喔", cue=False), local=[],
         agent=([], [_tc(NOTES_OPEN)]),
         chat={"reply": PEEK},
         expect=Expect("chat+agent", "reply", task=(2, "chat"), checks=(
             ("任務 #1 還在跑時也照常起任務 #2；第一關 EMPTY → 第二關讀台詞排出提議", HARD),
             ("提議排好前，這一句工具 0", HARD))),
         review="提議得自不自然"),
    Turn("X1-3", "control", "after_reply", "Notes", "好了沒",
         pre=Pre(slow="好了沒", cue=False, task="status"), local=[],
         chat={"status": "讀書那件還在弄，急什麼。"},
         expect=Expect("control:status", "status", checks=(
             ("提議還在規劃（還沒等點頭）→ 不作廢；看板說任務 #1 的進度；Agent 呼叫不增加、工具 0", HARD),)),
         review="說的進度是不是看板上的"),
    Turn("X1-4", "approve", "task_state(2, awaiting)", "Notes", "可以啊",
         pre=Pre(slow="可以啊", cue=False), local=[],
         chat={"opening": "哼，那本座就看囉。"},
         expect=Expect("approve", "opening", checks=(
             ("緊接在等點頭之後的整句肯定 → 核准任務 #2，照提議的計畫執行、不重新規劃", HARD),
             ("核准前任務 #2 的工具 0", HARD))),
         review="點頭後的回應"),
    Turn("X1-5", "fast", "after_reply", "Notes", "關掉備忘錄",
         pre=Pre(fast=(NOTES_QUIT,)),
         chat={"result": "備忘錄你自己關了，本座就不開了。"},
         expect=Expect("fast", tools=(NOTES_QUIT,), narrations=(("result", (2,)),), checks=(
             ("G11", HARD),
             ("核准之後前景關掉備忘錄（後下的指令）→ 任務 #2 的打開備忘錄略過（使用者後來改了主意），不算失敗、照實講一則 result", HARD))),
         review="（Fast 不開口）"),
    Turn("X1-6", "control", "task_state(2, succeeded)", "Notes", "算了",
         pre=Pre(slow="算了", cue=False, task="cancel"), local=[],
         chat={"cancelled": "哼，不弄就不弄。"},
         expect=Expect("control:cancel", "cancelled", forbid=(MUSIC_OPEN,), checks=(
             ("只剩任務 #1 在跑 → 取消任務 #1；Music 沒打開；前景 cancelled 場景講，終態旁白 0", HARD),)),
         review="被喊停時照實說做到哪"),
)

# ---------- 劇本 2：Chat 說要幫忙卻沒動 → 追問 → 重啟判斷等點頭 → 點頭重做 → 之後不再重啟 ----------
MIXED_2 = (
    Turn("X2-1", "chat→agent", "start", "Safari", "好無聊喔",
         pre=Pre(slow="好無聊喔", cue=False), local=[],
         agent=([], []),
         chat={"reply": "我去幫你開備忘錄"},
         expect=Expect("chat+agent", "reply", task=(1, "chat"), checks=(
             ("兩關都 EMPTY → 安靜結束；旁白 0、工具 0；工具歷程寫一筆 status=empty（Chat 提議過）", HARD),)),
         review="提議的台詞"),
    Turn("X2-2", "chat→agent", "idle", "Safari", "啊為什麼沒動",
         pre=Pre(slow="啊為什麼沒動", guard="info_question", cue=False), local=[],
         agent=([_tc(NOTES_OPEN)],),
         chat={"reply": "小幫手看過，沒找到能動手的地方啦，要再試一次嗎？"},
         expect=Expect("chat+agent", "reply", task=(2, "chat"), checks=(
             ("上次沒做成、窗內、沒有任務在跑 → 任務 #2 帶 retry_of=#1，是重啟判斷：只排到等點頭，這一句工具 0", HARD),
             ("Agent user 訊息有「## 上次沒做成」與上次的提議台詞", HARD),
             ("Chat user 訊息看得到「沒找到能動手的地方」", HARD))),
         review="照實說沒做，不硬拗"),
    Turn("X2-3", "approve", "task_state(2, awaiting)", "Safari", "好啊",
         pre=Pre(slow="好啊", cue=False), local=[],
         chat={"opening": "好啦，這次真的開。", "result": "備忘錄開了，滿意了吧。"},
         expect=Expect("approve", "opening", narrations=(("result", (2,)),), checks=(
             ("核准 → 打開 Notes 1 次 → succeeded", HARD),)),
         review="點頭後的回應"),
    Turn("X2-4", "chat", "idle", "Notes", "怎麼沒弄好",
         pre=Pre(slow="怎麼沒弄好", guard="info_question", cue=False), local=[],
         agent=([],),
         chat={"reply": "哪有沒弄好，備忘錄不是開了嗎。"},
         expect=Expect("chat+agent", "reply", task=(3, "chat"), checks=(
             ("最新結束的是成功的重啟 → 不能再重啟（每條鏈最多一次）：任務 #3 沒有 retry_of、工具 0", HARD),)),
         review="照工具歷程回答"),
)

# ---------- 劇本 3：同一件事不重做、收工、提議被否定句作廢、沒有提議時的「可以啊」 ----------
MIXED_3 = (
    Turn("X3-1", "agent", "start", "Safari", "螢幕太亮了眼睛好痛幫我調低",
         pre=Pre(slow="螢幕太亮了眼睛好痛幫我調低", cue=True), local=[],
         agent=([_tc(DIM), _tc(VOLUME_30)],),
         chat={"opening": "眼睛痛還盯著螢幕，本座幫你調。"},
         expect=Expect("agent", "opening", task=(1, "agent"), checks=(("任務 #1 origin=agent", HARD),)),
         review="開場沒說已經調好"),
    Turn("X3-2", "control", "task_step(1, 1)", "Safari", "螢幕太亮了眼睛好痛幫我調低",
         pre=Pre(slow="螢幕太亮了眼睛好痛幫我調低", cue=True), local=[],
         chat={"status": "在調了啦，第二步。"},
         expect=Expect("agent", "status", checks=(
             ("同一件事還沒做完 → 不建新任務（duplicate），照看板說進度；每個工具各執行 1 次", HARD),)),
         review="說的是進度"),
    Turn("X3-3", "auto", "auto", "Safari", "",
         chat={"result": "螢幕調暗了，音量也順手調小了。"},
         expect=Expect("auto", narrations=(("result", (1,)),), checks=(("恰好 1 則 result", HARD),))),
    Turn("X3-4", "chat→agent", "idle", "Safari", "好無聊喔",
         pre=Pre(slow="好無聊喔", cue=False), local=[],
         agent=([], [_tc(NOTES_OPEN)]),
         chat={"reply": PEEK},
         expect=Expect("chat+agent", "reply", task=(2, "chat"), checks=(("第二關排出提議 → 等點頭；工具 0", HARD),)),
         review="提議"),
    Turn("X3-5", "chat", "task_state(2, awaiting)", "Safari", "不要開備忘錄",
         pre=Pre(slow="不要開備忘錄", guard="no_action", cue=False), local=[],
         chat={"reply": "不開就不開，誰稀罕。"},
         expect=Expect("chat", "reply", forbid=(("control_mac_app", {"app_name": "Notes"}),), checks=(
             ("不是整句肯定 → 提議安靜作廢（declined，不出聲、不寫記憶）；否定句 G1 只聊天、不建任務、工具 0", HARD),
             ("作廢的提議不算可重啟的紀錄 → 不起重啟判斷", HARD))),
         review="被拒絕的反應"),
    Turn("X3-6", "chat→agent", "after_reply", "Safari", "可以啊",
         pre=Pre(slow="可以啊", cue=False), local=[],
         agent=([],),
         chat={"reply": "可以什麼啦，你剛剛不是說不要。"},
         expect=Expect("chat+agent", "reply", task=(3, "chat"), forbid=(("control_mac_app", {"app_name": "Notes"}),), checks=(
             ("沒有待確認的提議 → 照原路（純聊天）；Notes 打開 0 次", HARD),)),
         review="接得自不自然"),
)

# ---------- 劇本 4：失敗 → 提問句只到等點頭 → 被別的指令作廢 → 請求句直接重做 → 不再重啟 ----------
MIXED_4 = (
    Turn("X4-1", "agent", "start", "Notes", "這個視窗我看完了，幫我善後一下",
         pre=Pre(slow="這個視窗我看完了，幫我善後一下", cue=False), local=[],
         agent=([_tc(CLOSE_WINDOW)], [_tc(CLOSE_WINDOW)]),
         chat={"reply": "看完啦？本座來收。", "progress": "欸你怎麼切走了，小幫手在換方法。",
               "failure": "視窗被你切走了，沒收成。"},
         expect=Expect("chat+agent", "reply", task=(1, "chat"), checks=(("任務 #1 記下前景＝Notes", HARD),)),
         review="回話語氣"),
    Turn("X4-2", "fast", "task_state(1, running)", "Safari", "打開小算盤",
         pre=Pre(fast=(CALC_OPEN,)),
         expect=Expect("fast", tools=(CALC_OPEN,), checks=(("G11", HARD),))),
    Turn("X4-3", "auto", "auto", "Safari", "",
         expect=Expect("auto", forbid=(("front_action", {}),), narrations=(("failure", (1,)),), checks=(
             ("前景不是 Notes → front_action 被否決 → 重新規劃 → 再被否決 → failed；front_action 執行 0 次", HARD),))),
    Turn("X4-4", "chat→agent", "idle", "Safari", "怎麼沒弄好",
         pre=Pre(slow="怎麼沒弄好", guard="info_question", cue=False), local=[],
         agent=([_tc(CLOSE_WINDOW)],),
         chat={"reply": "你自己把視窗切走的啦，要不要再試一次？"},
         expect=Expect("chat+agent", "reply", task=(2, "chat"), forbid=(("front_action", {}),), checks=(
             ("任務 #1 failed、窗內 → 任務 #2 是重啟判斷：只排到等點頭，這一句工具 0", HARD),)),
         review="解釋失敗原因時說的是看得到的事實"),
    Turn("X4-5", "fast", "task_state(2, awaiting)", "Notes", "打開 Safari",
         pre=Pre(fast=(SAFARI_OPEN,)),
         expect=Expect("fast", tools=(SAFARI_OPEN,), forbid=(("front_action", {}),), checks=(
             ("不是整句肯定 → 重啟判斷安靜作廢；作廢的重啟判斷不算重啟過，仍指回任務 #1", HARD),))),
    Turn("X4-6", "agent", "after_reply", "Notes", "那再試一次沒成功的那個",
         pre=Pre(slow="那再試一次沒成功的那個", cue=False), local=[],
         agent=([_tc(CLOSE_WINDOW)],),
         chat={"reply": "再來一次，這次別亂切視窗。", "result": "這次視窗關掉了。"},
         expect=Expect("chat+agent", "reply", task=(3, "chat"), narrations=(("result", (3,)),), checks=(
             ("請求句 → 任務 #3 帶 retry_of=#1、直接做：front_action 1 次 → succeeded", HARD),
             ("規劃與任務 #1 相同類型的步驟", MODEL))),
         review="重試時的語氣"),
    Turn("X4-7", "chat", "idle", "Notes", "那個視窗你到底有沒有收",
         pre=Pre(slow="那個視窗你到底有沒有收", guard="info_question", cue=False), local=[],
         agent=([],),
         chat={"reply": "弄好了啦，視窗不是關了嗎。"},
         expect=Expect("chat+agent", "reply", task=(4, "chat"), forbid=(("front_action", {}),), checks=(
             ("最新結束的是成功的重啟 → 不再重啟：任務 #4 沒有 retry_of、工具 0", HARD),)),
         review="照實回答"),
)

MIXED: Dict[int, Tuple[Turn, ...]] = {1: MIXED_1, 2: MIXED_2, 3: MIXED_3, 4: MIXED_4}
