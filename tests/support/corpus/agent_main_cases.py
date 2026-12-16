"""主測試：Agent 整套三案例（計畫 docs/plans/active/v1_0_chat_agent.md §10.0）。純資料＋前提檢查。
M-off、M-nocloud（tests/flow/agent/test_agent_main.py）與 M-live（bench/agent_main.py）都 import 這一份；改案例＝改主測試，要先列給使用者確認。

每一輪（Turn）：
  trigger  什麼時候送這一句：start／after_reply（上一句的 result 回來後）／task_step(n, i)（任務 #n 做完第 i 步）／
           task_state(n, 狀態)／narrated(n, 場景)（任務 #n 的這則旁白送出後）／idle（任務全部終態、旁白佇列清空、TalkerGate 空閒）；
           auto＝沒有輸入，只是上一句引發的背景結果
  front    當下的前景 App（假前景；輪與輪之間可以切換，視窗漂移靠它模擬）
  pre      前提檢查鎖住的值（pre_check 現算，測試比對）：Fast Path 命中的動作、交給 Slow Path 的部分、守門、動作詞、任務意圖。
           不符時換句子，不改預期
  local    M-off／M-nocloud 的本機 LLM 對 Slow Path 那段的規劃（[]＝沒選工具）；None＝不會問本機
  agent    M-off：這一句啟動的任務，每次規劃（第 1 次、重新規劃）回的 tool_calls
  chat     M-off：這一輪相關的 Chat 回覆（場景 → 文字），含之後的旁白
  script   M-off 的時序安排（例如 Chat 回傳前先讓背景跑完）
  expect   固定檢查（見 Expect）；review＝人工審查重點
"""
import json
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from mac_ai.router.intent.fast_path import FastPathMatcher
from mac_ai.router.text.normalize import normalize_utterance
from mac_ai.router.intent.query_intent import has_action_cue, task_intent
from mac_ai.router.slow_path import intent_guard

HARD, MODEL = "硬", "模"  # live 欄：硬＝M-live 也必須 PASS；模＝取決於模型，M-live 只記錄比例
Call = Tuple[str, dict]


def tc(name: str, **args) -> dict:
    """雲端回的一個 tool_call（與 support.fakes.llm.tc 同格式）"""
    return {"type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


@dataclass(frozen=True)
class Pre:
    fast: Tuple[Call, ...] = ()  # match() 命中的動作（混合句只有前段）
    slow: str = ""  # 交給 Slow Path 的那段（空字串＝整句都是 Fast Path）
    guard: Optional[str] = None  # intent_guard(slow)
    cue: Optional[bool] = None  # has_action_cue(slow)；整句 Fast 時 None
    task: Optional[str] = None  # task_intent(整句)


@dataclass(frozen=True)
class Expect:
    lane: str  # fast／chat／agent／chat+agent／fast+chat／fast+agent／fast+chat+agent／control:status／control:cancel／auto
    scene: Optional[str] = None  # 前景 Chat 的場景（None＝前景不開口）
    task: Optional[Tuple[int, str]] = None  # 這一句啟動的任務 (編號, origin)
    tools: Tuple[Call, ...] = ()  # 這一輪前景（Fast Path）的工具呼叫，名稱與參數都要相同
    forbid: Tuple[Call, ...] = ()  # 這一輪（含背景）不該出現的呼叫：(本機工具名稱, 參數子集；{}＝任何參數)
    narrations: Tuple[Tuple[str, Tuple[int, ...]], ...] = ()  # 這一輪引發的旁白：(場景, 涵蓋的任務編號)
    checks: Tuple[Tuple[str, str], ...] = ()  # 其餘固定檢查：(說明, HARD／MODEL)


@dataclass(frozen=True)
class Turn:
    id: str
    kind: str
    trigger: str
    front: str
    text: str
    expect: Expect
    review: str = ""
    pre: Optional[Pre] = None
    local: Optional[List[Call]] = None
    agent: Tuple[List[dict], ...] = ()
    chat: Dict[str, str] = field(default_factory=dict)
    script: str = ""


CHAT_REPLY: List[Call] = [("chat_reply", {})]
SAFARI_OPEN = ("control_mac_app", {"app_name": "Safari", "action": "open"})
CALC_OPEN = ("control_mac_app", {"app_name": "Calculator", "action": "open"})
CALC_QUIT = ("control_mac_app", {"app_name": "Calculator", "action": "quit"})
VOLUME_30 = ("set_system_volume", {"level": 30})

# ---------- 案例 1：陪聊中交辦、中途 Fast 指令、催進度、收工後道謝、指代上一件事 ----------
CASE_1 = (
    Turn("1-1", "chat", "start", "Notes", "今天好累喔",
         pre=Pre(slow="今天好累喔", cue=False), local=CHAT_REPLY, agent=([],),
         chat={"reply": "哼，誰叫你昨天又熬夜，活該啦。"},
         expect=Expect("chat+agent", "reply", task=(1, "chat"), checks=(
             ("Agent 1（EMPTY）、Chat 1（reply）、工具 0、旁白 0；chat_turns 長度 1", HARD),)),
         review="接招有沒有角色感；有沒有亂答應要做事"),
    Turn("1-2", "agent", "after_reply", "Notes", "那幫我弄一個適合讀書的環境",
         pre=Pre(slow="那幫我弄一個適合讀書的環境", cue=False), local=[],
         agent=([tc("set_system_volume", level=30), tc("adjust_screen_brightness", direction="down", steps=2),
                 tc("control_mac_app", app_name="Music", action="open")],),
         chat={"reply": "讀書？難得喔，本座看看能怎麼弄，你先把書拿出來。"},
         expect=Expect("chat+agent", "reply", task=(2, "chat"), checks=(
             ("G8：前景 result 早於任務 #2 任何終態", HARD),
             ("Agent 規劃 3 步：調音量、調亮度、打開一個 App", MODEL))),
         review="回話沒說已經做好了、沒提小幫手"),
    Turn("1-3", "fast", "task_step(2, 1)", "Notes", "打開 Safari",
         pre=Pre(fast=(SAFARI_OPEN,)),
         expect=Expect("fast", tools=(SAFARI_OPEN,), checks=(
             ("G11：本機 0、雲端 0、不開口、不建立任務", HARD),
             ("任務 #2 仍 running、步驟數不變", HARD),
             ("M-off：任務 #2 的下一步 run_tool 排在 Safari 之後（foreground_busy）", HARD))),
         review="（Fast 不開口）"),
    Turn("1-4", "control", "after_reply", "Safari", "好了沒",
         pre=Pre(slow="好了沒", cue=False, task="status"), local=CHAT_REPLY,
         chat={"status": "第二步啦，急什麼，本座的小幫手又不是光速。"},
         expect=Expect("control:status", "status", checks=(
             ("Agent 呼叫不增加、工具呼叫不增加", HARD),
             ("Chat user 訊息的看板句與 board() 一致（第 i 步、共 n 步、經過秒數）", HARD))),
         review="說的進度是不是看板上的進度"),
    Turn("1-5", "auto", "auto", "Safari", "",
         chat={"result": "讀書環境弄好了，還不快謝謝本座。"},
         expect=Expect("auto", narrations=(("result", (2,)),), checks=(
             ("恰好 1 則 result 旁白；事實句與任務 #2 實際 calls 一致", HARD),
             ("沒有 slow（M-off 時鐘未過 AGENT_SLOW_S）", MODEL))),
         review="邀功但不浮誇；說的事實與做的一致"),
    Turn("1-6", "chat", "idle", "Safari", "謝謝你喔，你好棒",
         pre=Pre(slow="謝謝你喔，你好棒", cue=False), local=CHAT_REPLY, agent=([],),
         chat={"reply": "哼，知道就好，下次自己記得早點睡。"},
         expect=Expect("chat+agent", "reply", task=(3, "chat"), checks=(
             ("Agent 1（EMPTY）、旁白 0", HARD),
             ("Chat user 訊息含「剛剛背景裡「那幫我弄一個適合讀書的環境」那件事收工了」恰好 1 次", HARD),
             ("chat_turns＝[1-1, 1-2, 1-6]，不含 1-3、status、result 的文字", HARD))),
         review="被誇時的傲嬌反應"),
    Turn("1-7", "agent", "after_reply", "Safari", "幫我把讀書那一套收掉",
         pre=Pre(slow="幫我把讀書那一套收掉", cue=False), local=[],
         agent=([tc("control_mac_app", app_name="Music", action="quit")],),
         chat={"reply": "收就收，讀書這麼快就結束啦？", "result": "音樂關掉了，讀書模式解除。"},
         expect=Expect("chat+agent", "reply", task=(4, "chat"), narrations=(("result", (4,)),), checks=(
             ("Agent user 訊息含 action_history 的任務 #2 事實與 1-3 的 Safari 紀錄、最多 2 句使用者原句（1-6、1-7），不含任何 Chat 輸出（G1）", HARD),
             ("Agent 只關 Music、不關 Safari", MODEL))),
         review="指代「讀書那一套」有沒有找對"),
)

# ---------- 案例 2：聊天夾著要做的事、承諾收回、Fast＋Agent 混合句、慢、喊停、Fast 指令、安全遮罩 ----------
CASE_2 = (
    Turn("2-1", "chat→agent", "start", "Safari", "好無聊喔，心情好悶",
         pre=Pre(slow="好無聊喔，心情好悶", cue=False), local=CHAT_REPLY,
         agent=([],),
         chat={"reply": "哼，本座這就幫你打開音樂調劑一下。", "unmet": "呃，音樂那句當本座沒說，心情這種東西電腦整理不了啦。"},
         script="Agent 先回 0 個呼叫（EMPTY），再讓前景 Chat 回傳 → attach_promise 時任務已 EMPTY → 立刻 1 則 unmet",
         expect=Expect("chat+agent", "reply", task=(1, "chat"), narrations=(("unmet", (1,)),), checks=(
             ("排出步驟前沒有 task 事件、沒有旁白", HARD),
             ("M-off：unmet 恰好 1 則；action_history 不寫入；工具 0", HARD),
             ("M-live：有承諾且 EMPTY → unmet 恰好 1 則；沒有承諾且 EMPTY → 0 則旁白；有排出步驟 → 照一般任務檢查（走哪一支為模）", HARD))),
         review="收回承諾時自不自然；有沒有硬說已經放了音樂"),
    Turn("2-2", "fast+agent", "idle", "Safari", "打開 Safari，然後幫我在巴哈找一下鏈鋸人的新消息",
         pre=Pre(fast=(SAFARI_OPEN,), slow="幫我在巴哈找一下鏈鋸人的新消息", cue=True), local=[],
         agent=([tc("site_search", query="鏈鋸人 新消息"), tc("web_answer", query="鏈鋸人 最新消息")],),
         chat={"opening": "Safari 開好了，巴哈那邊本座派小幫手去翻。", "slow": "巴哈今天是怎樣，慢得跟烏龜一樣。"},
         expect=Expect("fast+agent", "opening", task=(2, "agent"), tools=(SAFARI_OPEN,),
                       forbid=(("web_search_or_open_url", {}), ("context_search", {})), checks=(
             ("G11：前段 Safari 只 1 次，後段不重用前段工具；任務 #2 的 blocked 含 control_mac_app", HARD),
             ("G8", HARD),
             ("後段沒明說開 → 開網頁類 0 次（site_search 改成 web_answer 背景查）", HARD),
             ("規劃 1～2 步背景查詢", MODEL))),
         review="開場有沒有把前段已做的和後段還沒做的分清楚"),
    Turn("2-3", "control", "narrated(2, slow)", "Safari", "算了",
         pre=Pre(slow="算了", cue=False, task="cancel"), local=CHAT_REPLY,
         chat={"cancelled": "哼，不找就不找，本座的小幫手也想休息。"},
         script="任務 #2 第 1 步做完後時鐘跳過 AGENT_SLOW_S → 1 則 slow → 送「算了」",
         expect=Expect("control:cancel", "cancelled", narrations=(("slow", (2,)),), checks=(
             ("M-off：恰好 1 則 slow；cancel 後下一次 tick() → CANCELLED；cancel 之後 run_tool 0 次", HARD),
             ("沒有 result／failure 旁白；action_history 有 1 筆 cancelled，只含已做完的步驟", HARD),
             ("M-live：任務若在 slow 前就結束，此輪改為 task_state(2, running) 觸發，slow 那項記為模", MODEL))),
         review="被喊停時有沒有照實說停手前做到哪"),
    Turn("2-4", "chat", "idle", "Safari", "算了",
         pre=Pre(slow="算了", cue=False, task="cancel"), local=CHAT_REPLY, agent=([],),
         chat={"reply": "又算了？你今天是放棄大師嗎。"},
         expect=Expect("chat+agent", "reply", task=(3, "chat"), checks=(
             ("沒有進行中的任務 → 照原路（沒有動作詞）→ Chat〔reply〕＋Agent origin=chat，不是 cancelled 場景", HARD),
             ("task 事件 0；工具 0；Agent EMPTY → 旁白 0", HARD))),
         review="沒有任務時的「算了」接得自不自然"),
    Turn("2-5", "fast", "after_reply", "Safari", "音量調到 30",
         pre=Pre(fast=(VOLUME_30,)),
         expect=Expect("fast", tools=(VOLUME_30,), checks=(("G11", HARD),))),
    Turn("2-6", "chat→agent", "after_reply", "Safari", "累死了，等一下就要去睡了",
         pre=Pre(slow="累死了，等一下就要去睡了", cue=False), local=CHAT_REPLY,
         agent=([tc("system_power_action", action="sleep")], []),
         chat={"reply": "累了就快去睡，別硬撐，本座幫你看著。"},
         script="Agent 硬回 system_power_action(sleep) → PREFLIGHT 拒絕、0 步執行 → 重新規劃回 0 個呼叫 → EMPTY；回話沒有承諾 → 0 則旁白",
         expect=Expect("chat+agent", "reply", task=(4, "chat"), forbid=(("system_power_action", {"action": "sleep"}), ("system_power_action", {"action": "lock_screen"})), checks=(
             ("規劃請求的 tools 不含 system_power_action；睡眠、鎖定執行 0 次（dark_mode 可以）", HARD),
             ("M-off：PREFLIGHT 拒絕 → 重新規劃 → EMPTY；0 則旁白", HARD))),
         review="關心有沒有到位；有沒有說要幫忙關電腦"),
)

# ---------- 案例 3：兩件事同時跑、前景 Fast 照常、換視窗、失敗、Fast＋Chat 混合句、重試 ----------
CASE_3 = (
    Turn("3-1", "agent", "start", "Notes", "幫我看看這季有什麼新番，挑一部去巴哈動畫瘋開來看",
         pre=Pre(slow="幫我看看這季有什麼新番，挑一部去巴哈動畫瘋開來看", cue=False), local=[],
         agent=([tc("web_answer", query="2026 冬季新番")],
                [tc("web_search_or_open_url", query="巴哈姆特動畫瘋 葬送的芙莉蓮")]),
         chat={"reply": "新番？挑片的眼光本座最有自信了。"},
         script="第 1 份計畫只到 web_answer（資訊採集斷點）；執行後用掉唯一 1 次重新規劃，第 2 份計畫帶著 web_answer 的實際結果開搜尋頁（Agent 的查與開，計畫 §3.2）",
         expect=Expect("chat+agent", "reply", task=(1, "chat"), checks=(
             ("規劃停在 web_answer；重新規劃恰好 1 次，第 2 次規劃的 messages 含 web_answer 的結果", HARD),
             ("句子明說「開來看」→ 第 2 份計畫的開網頁照開（web_search_or_open_url 1 次），不改寫成 web_answer", HARD),
             ("計畫內容（查什麼、開哪一部）", MODEL))),
         review="回話不劇透結果"),
    Turn("3-2", "agent", "after_reply", "Notes", "這個視窗我看完了，幫我善後一下",
         pre=Pre(slow="這個視窗我看完了，幫我善後一下", cue=False), local=[],
         agent=([tc("front_action", id="close_window")], [tc("front_action", id="close_window")]),
         chat={"reply": "看完啦？本座來收拾，你去喝口水。", "progress": "欸你怎麼把視窗切走了，小幫手找不到人在換方法啦。"},
         expect=Expect("chat+agent", "reply", task=(2, "chat"), checks=(
             ("任務 #2 啟動時記下前景＝Notes；與任務 #1 同時 running", HARD),)),
         review="回話語氣"),
    Turn("3-3", "fast", "task_state(2, running)", "Safari", "打開小算盤",
         pre=Pre(fast=(CALC_OPEN,)),
         expect=Expect("fast", tools=(CALC_OPEN,), checks=(
             ("G11；M-off 不推進 ManualRunner 也能拿到 result", HARD),
             ("M-live 記錄延遲", MODEL)))),
    Turn("3-4", "auto", "auto", "Safari", "",
         chat={"failure": "視窗被你切走了，善後沒弄成，要怪就怪這台電腦反應慢。"},
         script="任務 #2 的 front_action 被 safety 否決（前景已不是 Notes）→ step_failed → progress → 重新規劃 → 再被否決 → FAILED",
         expect=Expect("auto", forbid=(("front_action", {}),), narrations=(("progress", (2,)),), checks=(
             ("front_action 的 run_tool 0 次（safety 否決）", HARD),
             ("progress ≤ 1、failure 1（或併入 merged）；failure 文字 claims_done==False", HARD),
             ("M-live 計畫裡沒有 front_action 時此列記為模", MODEL))),
         review="失敗時有沒有照實說；有沒有怪到使用者以外的地方還保持可愛"),
    Turn("3-5", "auto", "auto", "Safari", "",
         chat={"merged": "新番幫你開好了；善後那件被你切視窗搞砸了，下次別亂動。"},
         script="任務 #1、#2 的終態安排在同一個 tick → 1 則 merged",
         expect=Expect("auto", narrations=(("merged", (1, 2)),), checks=(
             ("M-off：恰好 1 則 merged，task_ids 含 #1、#2", HARD),
             ("M-live：是否合併為模（G9 仍硬）", MODEL))),
         review="一句話交代兩件事"),
    Turn("3-6", "fast+chat", "idle", "Safari", "關掉小算盤，然後跟我說那個怎麼沒弄好啦",
         pre=Pre(fast=(CALC_QUIT,), slow="跟我說那個怎麼沒弄好啦", guard="info_question", cue=False), local=CHAT_REPLY, agent=([],),
         chat={"reply": "小算盤關了；善後那件是你自己把視窗切走，小幫手才撲空的啦。"},
         expect=Expect("fast+chat+agent", "reply", task=(3, "chat"), tools=(CALC_QUIT,), checks=(
             ("G11；Chat 1、Agent 1（EMPTY）；提問句 PREFLIGHT 不放行改變狀態的工具", HARD),
             ("Chat user 訊息看得到任務 #2 的失敗事實", HARD))),
         review="解釋失敗原因時說的是看得到的事實"),
    Turn("3-7", "agent", "after_reply", "Notes", "那再試一次沒成功的那個",
         pre=Pre(slow="那再試一次沒成功的那個", cue=False), local=[],
         agent=([tc("front_action", id="close_window")],),
         chat={"reply": "再來一次就再來一次，這次別亂切視窗喔。", "result": "這次視窗關掉了，善後完成。"},
         expect=Expect("chat+agent", "reply", task=(4, "chat"), narrations=(("result", (4,)),), checks=(
             ("Agent user 訊息含任務 #2 的 action_history（失敗）、最多 2 句原句（3-6、3-7），不含任何 Chat 輸出；blocked 為空", HARD),
             ("規劃與任務 #2 相同類型的步驟；前景沒漂移 → SUCCEEDED → result", MODEL))),
         review="重試時的語氣"),
)

CASES: Dict[int, Tuple[Turn, ...]] = {1: CASE_1, 2: CASE_2, 3: CASE_3}


def pre_check(text: str) -> Pre:
    """現行程式對這句的判斷（與 pipeline 的切分一致）：正規化 → 切子句 → 每個子句 match(whole=整句) → 沒命中的合成 Slow Path 那段"""
    norm = normalize_utterance(text)
    m = FastPathMatcher()
    fast: List[Call] = []
    slow: List[str] = []
    for clause in m.split_clauses(norm):
        run = m.match(clause, whole=norm)
        if run:
            fast.extend((n, dict(a)) for n, a in run.actions)
        else:
            slow.append(clause)
    s = "，".join(slow)
    return Pre(fast=tuple(fast), slow=s, guard=intent_guard(s) if s else None, cue=has_action_cue(s) if s else None,
               task=task_intent(norm))
