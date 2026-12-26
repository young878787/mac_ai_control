"""AI 軌道（Slow Path，ADR 0042）：Fast Path 沒命中的段一律先由前景 Chat 回話（不帶工具），再把原句與這次的回話交給背景 Agent 判斷要不要動手；
另有 Agent 計畫的驗證與執行接線、旁白的 Chat 呼叫。"""
import json
import re
import time
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple, Union
from mac_ai.config import (AGENT_CHAT_CONTEXT_TURNS, AGENT_MAX_TOKENS, AGENT_REASONING_EFFORT, CHAT_MAX_TOKENS, CHAT_SAMPLING, COMPANION_MOOD, WARMUP_TIMEOUT_S)
from mac_ai.router.background import agent
from mac_ai.router.chat import companion, emotion_va, memory
from mac_ai.router.llm import cloud_client
from mac_ai.router.macos import context
from mac_ai.router.web import search_client
from mac_ai.router.local_tools import local_actions  # noqa: F401  匯入即登錄本機工具（LOCAL_TOOLS），本模組的 run_tool 要靠它
from mac_ai.router.exec.actions import run_tool
from mac_ai.router.local_tools.answer_tools import today_taipei
from mac_ai.router.llm.cloud_client import CloudError
from mac_ai.router.exec.exec_context import _FAIL_PREFIXES, ExecContext, front_context
from mac_ai.router.intent.fast_path import canonicalize_clause, negation_blocked
from mac_ai.router.text.lexicon import QUERY_CUES, _OPEN, _alias_index, _alt, _compact, build_hint_lines, project_index
from mac_ai.router.llm.llm_client import LLMError, _llm, reset_llm_breaker
from mac_ai.router.intent.query_intent import explicit_open, verify_query
from mac_ai.router.llm.tools import validate_tool_call


# 快取前綴：必須逐字穩定，動態資訊（詞庫提示、本機搜尋結果）一律放使用者訊息（見 build_user_message）
# 措辭刻意維持散文、第二人稱：實測（20 句×4 次）改成 Markdown 標題／條列或第三人稱，正確率由 68/80 降到 60/80；
# 加『不要直接寫（長篇）回覆』可縮短提問句的 content，但正確率由 90/96 降到 84～87/96
SYSTEM_PROMPT = (
    "你是運行在 macOS 上的本地語音控制助手。依使用者的繁體中文指令呼叫工具，可一次呼叫多個。"
    "需要回覆使用者時（提問、閒聊、與其他工具無關的話），呼叫 chat_reply。"
    "『打開瀏覽器查某事』只需呼叫 web_search_or_open_url，不要另外開啟瀏覽器。"
    "app_name 必須使用標準英文名稱。"
)


# 搜尋意圖：句子裡要有這些詞（動詞，或天氣、新聞這類 prompt 明確要求要搜尋的即時資訊），LLM 才能開搜尋頁。
# 實測：『沒有我說的是這網頁』這類糾正句，小模型會編出『台北天氣 2025-09-27』之類的 query 亂開搜尋頁
_SEARCH_INTENT_RE = re.compile(_alt(QUERY_CUES["search_intent"]), re.IGNORECASE)
_URL_RE = re.compile(r"^(?:https?://)?[\w-]+(?:\.[\w-]+)+(?:[/?#]\S*)?$", re.IGNORECASE)


# 『打開 YouTube』『上 YouTube』『去 GitHub』：句子明說了詞庫裡的網站、也有開啟的動詞，模型給的網址又屬於那個網站時，放行並改成網站首頁
# （實測雲端對這類說法都回正確的網址，卻被 _search_intent_error 全部擋下：9 種說法 0 通過）。改成首頁而不用模型的網址：模型可能編出深層連結
_SITE_OPEN_RE = re.compile(rf"(?:{_OPEN}|上|去|前往|進入|連到|連上|逛)")


def site_open_home(utterance: str, query: str) -> Optional[str]:
    """放行條件（全部成立）：句子沒有搜尋字詞（有的維持模型的搜尋網址）、不是資訊提問、有開啟動詞、句子只明說一個詞庫網站（名稱或別名，
    『YouTube Music』不算）、query 是那個網站網域的網址。回傳要開的首頁；不符合回傳 None（交給 _search_intent_error）"""
    if _SEARCH_INTENT_RE.search(utterance) or _INFO_QUESTION_RE.search(utterance) or not _SITE_OPEN_RE.search(utterance):
        return None
    q = query.strip()
    host = context.parse_host(q if "://" in q else "https://" + q)
    site = context.site_for(host) if host else None
    if site is None or not site.get("home") or context.site_in(utterance) is not site:
        return None
    return site["home"]


def _agent_url(utterance: str, url: str) -> Optional[str]:
    """Agent 明說要開、模型給了網址：原句字面出現的照開；是原句說到的詞庫網站 → 那個網站的首頁（不開模型編的深層連結）；其他 None"""
    q = url.strip().lower()
    if re.sub(r"^https?://", "", q).rstrip("/") in utterance.lower():
        return url
    host = context.parse_host(q if "://" in q else "https://" + q)
    site = context.site_for(host) if host else None
    return site["home"] if site is not None and site.get("home") and context.site_in(utterance) is site else None


def _search_intent_error(utterance: str, query: str, name: str = "web_search_or_open_url") -> Optional[str]:
    """web_search_or_open_url（與雲端的 site_search）的語意守門：沒有搜尋意圖字，且 query 不是原句裡字面出現的網址，就拒絕"""
    if _SEARCH_INTENT_RE.search(utterance):
        return None
    q = query.strip().lower()
    if _URL_RE.match(q) and re.sub(r"^https?://", "", q).rstrip("/") in utterance.lower():
        return None
    return f"{name} 被略過：這句話沒有搜尋的意思（要搜尋請說『搜尋』『查』『找』…）"


# 『要看畫面』的說法：LLM 沒呼叫 read_screen 時，chat call 看不到畫面卻會編內容（實測回過「畫面上寫『Hello…』」），所以直接讀畫面。
# 否定、敘述、提問（『什麼』除外，『寫什麼』本身就是看畫面的問法）不算，避免『網頁是什麼』『怎麼看螢幕亮度』被當成要讀畫面
_LOOK_AT_SCREEN_RE = re.compile(
    r"(?:看|讀|念|辨識|解讀|截).{0,6}(?:畫面|螢幕|網頁|頁面|圖片)|(?:畫面|螢幕|網頁|頁面|圖片)(?:上)?(?:在)?(?:寫|說|講|有|顯示)(?:了)?什麼")
_NOT_A_REQUEST_RE = re.compile(_alt(QUERY_CUES["not_a_request"]))


def _is_look_at_screen(text: str) -> bool:
    return bool(_LOOK_AT_SCREEN_RE.search(text)) and not negation_blocked(text) and not _NOT_A_REQUEST_RE.search(text)


_INFO_QUESTION_RE = re.compile(_alt(QUERY_CUES["info_question"]))
# 說『關掉／關閉…』就一定是關閉：雲端的 front_action 不能把它換成最小化（『收起來』→ 最小化可以）
_CLOSE_RE = re.compile(r"關掉|關閉|關起來|關上|退出|結束|關$")
NO_ACTION_REPLY = "好，我沒有執行任何動作。"  # 前景回覆聲稱已經做好、或承諾了這一句沒做的事時改回這句（回話當下確實什麼都還沒做）
NO_CLOUD_REASON = "沒有雲端 AI 可以判斷要不要上網找"  # local_miss_reply 的原因
NO_CLOUD_REPLY = "⚠️ 沒有雲端 AI，這句沒有處理：「{}」"  # 沒有雲端、或前景 Chat 失敗時
# 回覆聲稱已經完成操作（『已幫你關掉睡眠』）就不採用（見 chat_lane、narration_text）。詞表擋不完所有說法
_CLAIM_RE = re.compile(r"已(?:經)?(?:幫你|為你|替你)?(?:打開|關|調|設定|開啟|啟動|執行|完成)")


def claims_done(text: str) -> bool:
    """回覆裡有「已（經）（幫你）打開／關／調／設定／開啟／啟動／執行／完成」這類完成宣稱"""
    return bool(_CLAIM_RE.search(text))


# Chat 說「我去／幫你／這就／馬上＋具體動作」就是承諾（計畫 §6.6）：要哪一類工具執行過才算兌現。「我看看」「弄一下」沒有具體動作，不算
_PROMISE_KINDS = (
    (r"打開|開啟|開(?!心|玩笑|始|朗)", frozenset({"control_mac_app", "open_project", "web_search_or_open_url", "site_search"})),
    (r"關掉|關閉|關(?!心|係|於)", frozenset({"control_mac_app", "front_action"})),
    (r"查|搜|找", frozenset({"web_answer", "web_search_or_open_url", "site_search", "read_screen"})),
    (r"播|放(?!心|棄|鬆|過)|暫停", frozenset({"front_action", "control_mac_app", "web_search_or_open_url"})),
    (r"調", frozenset({"set_system_volume", "adjust_screen_brightness"})),
)
_PROMISE_RE = re.compile(r"(?:我去|(?<![不沒別])幫你|這就|馬上)(?:去|幫你|來|就|給你)*(?:" + "|".join(f"(?P<k{i}>{p})" for i, (p, _) in enumerate(_PROMISE_KINDS)) + ")")


def promised_tools(text: str) -> frozenset:
    """Chat 回覆裡承諾的動作要哪些工具才算兌現（任一類的聯集）；沒有承諾回空集合（純函式）"""
    out: set = set()
    for m in _PROMISE_RE.finditer(text):
        out |= next(tools for i, (_, tools) in enumerate(_PROMISE_KINDS) if m.group(f"k{i}"))
    return frozenset(out)


# 同類工具視為同一個名稱（ADR 0037）：網路查詢類算一類，先開了搜尋頁，雲端就不能再用 web_answer 回答一次
_SAME_KIND = dict.fromkeys(("web_search_or_open_url", "site_search", "context_search", "federated_search", "web_answer"), "web")


def _kinds(names) -> Set[str]:
    return {_SAME_KIND.get(n, n) for n in names}


def fastpath_tools(ctx: ExecContext) -> Set[str]:
    """這一句 Fast Path 已經呼叫過的工具名稱，不論成功或失敗：Agent 不能再用（只看同一句，「再往下」是有意重複上一句）"""
    return {n for n, _, _ in ctx.calls}


def local_miss_hint(miss: dict) -> str:
    """只陳述事實，不指示模型怎麼做。實測（34 句）：陳述事實 23/26 該上網的上網、7/8 其他沒亂上網；
    加上『除非…否則請搜尋』會變成一律上網（0/8）；原本的長指示放在使用者訊息只剩 17/26"""
    return f"本機沒有名為「{miss['label']}」的檔案。"


def local_miss_reply(miss: dict, reason: str) -> str:
    """轉交模型後仍沒有任何動作時的保底回覆：告訴使用者找不到、為什麼，以及下一步（要上網查就明說『搜尋』）"""
    return f"⚠️ 找不到「{miss['label']}」：本機沒有符合的檔案（範圍：{miss['scope']}）；{reason}。要上網查請說「搜尋 {miss['label']}」"


def front_hint(ctx: ExecContext) -> Optional[str]:
    """給模型的『目前視窗』：最前面的 App，是瀏覽器而且這一句已經讀過網址時加上 host（不為了提示另外花 200 ms 問網址）"""
    front = front_context(ctx, used=False)
    if front is None:
        return None
    return front.app + (f"：{ctx.front_host}" if front.kind == "browser" and ctx.front_host else "")


# 「它／剛剛那個」：句子沒明說對象。模型（本機或雲端）依記憶決定對象時，對象必須真的出現在最近成功的操作裡（計畫 §6.5 對象守門）
_PRONOUN_RE = re.compile(r"它|牠|剛剛那個|剛才那個|剛剛開的|剛才開的|上一個")
_TARGET_ARGS = {"control_mac_app": "app_name", "open_project": "project_name"}


def _mentioned(name: str, target: str, utterance: str) -> bool:
    """對象（或它的別名）有沒有直接出現在句子裡"""
    u = _compact(utterance)
    if _compact(target) in u:
        return True
    if name == "control_mac_app":
        return any(k and k in u for k, v in _alias_index().items() if v == target)
    return any(k and k in u for k, (n, _) in project_index().items() if n == target)


def target_error(name: str, args: dict, utterance: str, targets: Set[str]) -> Optional[str]:
    key = _TARGET_ARGS.get(name)
    if key is None or not _PRONOUN_RE.search(utterance):
        return None
    target = args.get(key, "")
    if target in targets or _mentioned(name, target, utterance):
        return None
    return f"{name} 被略過：不確定「它」指的是什麼（{target} 不在最近成功的操作裡）"


def build_user_message(utterance: str, local_miss: Optional[dict] = None, front: Optional[str] = None) -> str:
    """規劃呼叫的使用者訊息：原句在最前面（不改字），有詞庫提示、本機搜尋結果、目前視窗時才附上 Markdown 段落。
    動態資訊放這裡而不是 system：實測放 system 時工具定義的前綴快取失效，prefill 約 2 秒（沒放約 0.2 秒）。
    標題用『名稱對照』：實測用『已知詞庫』時，『幫我開檔案總管』會被規劃成 open_project。
    前景用『前景 App』：實測（2026-12-12，12 句閒聊×3 種前景×5 次）用『目前視窗』時『嗨』『早安啊』『我住台北』被規劃成 read_screen，
    閒聊誤選 40/180 → 15/180；改工具描述（明說才呼叫、目前視窗不代表要看）沒有改善"""
    parts = [utterance]
    hints = build_hint_lines(utterance)
    if hints:
        parts.append("## 名稱對照\n" + "\n".join(f"- {h}" for h in hints))
    if local_miss is not None:
        parts.append("## 本機搜尋結果\n" + local_miss_hint(local_miss))
    if front:
        parts.append("## 前景 App\n" + front)
    return "\n\n".join(parts)


def validate_calls(tool_calls: list, utterance: str, local_miss: Optional[dict], meta: Optional[dict],
                   targets: Set[str], schemas: dict, blocked: Optional[Set[str]] = None) -> Tuple[List[Tuple[str, dict]], List[str], List[str]]:
    """背景 Agent 的 tool_calls → (通過驗證的 [(工具, 參數)], 被拒絕的原因, 導向的紀錄)。schemas＝agent_schemas（有搜尋金鑰時多 web_answer）。
    依序：格式 → validate_tool_call → 對象守門 → 查與開 → 搜尋意圖守門 → 轉交時用原話 → 工具名稱封鎖。
    blocked：這一句 Fast Path 用過的工具（見 fastpath_tools）；同類（_SAME_KIND）也算。被封鎖的不執行、不算拒絕，記在 meta["cloud_blocked"]。
    查與開（v1.0 計畫 §3.2）：web_answer 照用；開網頁類只有原句明說要開（explicit_open）才開，明說要開本身就算搜尋意圖，
    網址只放行原句字面出現的與原句說的詞庫網站首頁；沒明說開 → 改成 web_answer（沒有搜尋金鑰則照舊規則：搜尋意圖守門、網站首頁）；
    回傳 Agent 的工具名稱（dark_mode、site_search 不換成本機名稱，執行時才換）"""
    calls: List[Tuple[str, dict]] = []
    rejected: List[str] = []
    reroutes: List[str] = []
    blocked_kinds = _kinds(blocked or ())

    def allowed(*names: str) -> bool:
        if not _kinds(names) & blocked_kinds:
            return True
        if meta is not None:
            meta.setdefault("cloud_blocked", []).append(names[0])  # 記模型叫的名稱（改寫前）
        return False

    for call in tool_calls:
        func = call.get("function") if isinstance(call, dict) else None
        if not isinstance(func, dict):
            rejected.append("tool_call 格式錯誤（缺少 function 物件）")
            continue
        raw_args = func.get("arguments", {})
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except json.JSONDecodeError:
            rejected.append(f"{func.get('name')} 參數不是合法 JSON")
            continue
        name = func.get("name", "")
        clean, err = validate_tool_call(name, args, schemas)
        if not err:
            err = target_error(name, clean, utterance, targets)
        agent_open = False
        if not err and name in ("web_search_or_open_url", "site_search"):
            if explicit_open(utterance):
                agent_open = True
                url = clean["query"].strip()
                if _URL_RE.match(url.lower()):
                    allowed_url = _agent_url(utterance, url)
                    if allowed_url is None:
                        err = f"{name} 被略過：網址不是原句說的（只開原句裡的網址或說到的網站首頁）"
                    else:
                        clean = {**clean, "query": allowed_url}
            elif "web_answer" in schemas:
                reroutes.append(f"[Agent 導向] 沒說開，改背景查：{name}「{clean['query']}」→ web_answer")
                name = "web_answer"
            # 沒有搜尋金鑰（不能背景查）：照下面的舊規則（搜尋意圖守門、說到的網站首頁、轉交用原話；使用者 2026-12-11 定）
        if not err and name == "web_search_or_open_url" and not agent_open:
            err = _search_intent_error(utterance, clean["query"])
            home = site_open_home(utterance, clean["query"]) if err else None  # 只放寬原本會拒絕的；原本放行的（有搜尋字詞、字面網址）維持不變
            if home:
                clean, err = {**clean, "query": home}, None
        if not err and name == "front_action" and clean["id"] == "minimize" and _CLOSE_RE.search(utterance):
            err = "front_action 被略過：句子說的是關閉，不是最小化"
        if not err and name == "site_search" and not agent_open:
            err = _search_intent_error(utterance, clean["query"], "site_search")
        if err:
            rejected.append(err)
            continue
        if name == "web_search_or_open_url" and local_miss is not None and local_miss.get("query"):
            # 轉交：模型只決定要不要上網，關鍵字用使用者的原話（實測模型會加年份、翻成英文、丟字）
            clean = {**clean, "query": local_miss["query"]}
            if (name, clean) in calls:
                continue
        if allowed(func.get("name", ""), name, cloud_client.CLOUD_TOOL_TARGETS.get(name, name)):
            calls.append((name, clean))  # Agent 的別名（site_search、dark_mode）執行時才換
    return calls, rejected, reroutes


TASK_STATUS_REPLY = "背景還在做：{}"  # 任務控制的 Chat 失敗時（照看板實際狀態）
TASK_CANCEL_REPLY = "好，「{}」停下來了。"


def execute_slow_path(utterance: str, step: dict, ctx: ExecContext, local_miss: Optional[dict] = None) -> List[str]:
    """Fast Path 沒命中的段（ADR 0042；呼叫前先確認雲端可用）：前景 Chat 回話一次（不帶工具）→ 啟動背景 Agent（ctx.runner.launch，立刻回來），
    把原句與 Chat 這次採用的回話交給它判斷要不要動手。Chat 失敗（逾時、length、空字串）照樣啟動，只是沒有回話；
    雲端因此變成不能用（熔斷、金鑰被拒）就不啟動，Agent 也連不上。Agent 不能再用這一句 Fast Path 用過的工具（blocked）。
    local_miss：本機搜尋 0 筆轉交（origin=agent：看板立刻顯示、空計畫由旁白回「找不到」）；其餘 origin=chat（排出步驟前不顯示、空計畫安靜結束）。
    Chat 的承諾交給 attach_promise；採用的回話算這個任務的一則旁白（節流，也記成任務的 last_narration）"""
    runner = ctx.runner

    def failed() -> str:
        if local_miss is not None and not cloud_client.available():
            return local_miss_reply(local_miss, NO_CLOUD_REASON)
        return NO_CLOUD_REPLY.format(utterance)

    logs = chat_lane("reply", utterance, ctx, step, failed, check_claims=True, launched=runner is not None)
    if runner is None or not cloud_client.available():
        return logs
    said = step.get("chat_text", "")
    front = front_context(ctx, used=False)
    origin = "chat" if local_miss is None else "agent"
    task = runner.launch(utterance, origin, front_app=front.app if front else None, local_miss=local_miss, front=front_hint(ctx),
                         done=list(ctx.calls), blocked=frozenset(fastpath_tools(ctx)),
                         targets=memory.STORE.targets() | memory.targets_of(ctx.calls),  # 「它」可以指的對象：最近幾輪＋這一句前面幾步
                         web=search_client.available(), said=ctx.normalized or utterance, front_reply=said)
    step["task_id"], step["route"] = task.id, "agent"
    if step.get("promised"):
        runner.tm.attach_promise(task.id, frozenset(step["promised"]))
    if said:
        task.last_narration = said  # 之後同一個任務的旁白（含 empty）記得前景說過什麼
        runner.narrator.note_spoken(task.id)
    return logs + [f"🧵 背景任務 #{task.id}（{origin}）"]


# 這些場景的 Chat 文字有完成宣稱（claims_done）就不採用（計畫 §10.0.2 G4）：結果還沒出來、或沒做成
CLAIM_SCENES = frozenset({"status", "progress", "slow", "failure", "unmet"})


def _chat_text(user: str, step: dict) -> Optional[str]:
    """呼叫一次 Chat（不帶工具，計畫 §6.1）；CloudError、length、空字串回 None（原因記在 step["chat_dropped"]）"""
    meta: dict = {}
    text = ""
    t0 = time.perf_counter()
    try:
        message = cloud_client.chat([{"role": "system", "content": cloud_client.CHAT_SYSTEM_PROMPT}, {"role": "user", "content": user}],
                                    max_tokens=CHAT_MAX_TOKENS, sampling=CHAT_SAMPLING, no_cache=True, meta=meta)
        text = (message.get("content") or "").strip()
    except CloudError as e:
        step["cloud_fallback"] = str(e)
        print(f"☁️ 雲端無法使用（{e}）")
    finally:
        step["cloud"], step["cloud_ms"] = meta, (time.perf_counter() - t0) * 1000
    if not text or meta.get("finish_reason") == "length":
        step["chat_dropped"] = "length" if text else (step.get("cloud_fallback") or "empty")
        return None
    return text


def chat_lane(scene: str, utterance: str, ctx: ExecContext, step: dict, fallback: Union[str, Callable[[], str]], note: str = "",
              check_claims: bool = False, unmet: str = NO_ACTION_REPLY, fact: str = "", board: Optional[Sequence[dict]] = None,
              launched: bool = False) -> List[str]:
    """前景 Chat（計畫 §6）：companion 組成純敘事的 user 訊息，不帶工具呼叫雲端一次，文字只拿來顯示、永遠不進路由。
    note：程式已經在背景做了的事（敘事句）；fact：cancelled 場景的事實；board：即時看板（None＝有背景就照實拿）。
    沒有雲端、CloudError、length、空字串 → fallback（固定句，本機不聊天；給函式就等 Chat 失敗後才算）；
    回覆聲稱已經執行（claims_done）：check_claims → unmet，CLAIM_SCENES → fallback；
    回覆承諾的動作（promised_tools）：launched（接著會啟動背景任務）→ 記在 step["promised"] 交給 TaskManager.attach_promise；
    否則不在這一句執行過的呼叫裡 → unmet。採用的文字記在 step["chat_text"]；reply 場景寫進 Chat 對話軌道（memory.add_chat_turn）"""
    ctx.utterance = utterance
    if not cloud_client.available():
        step.setdefault("route", "local")
        return _fallback(fallback, ctx)
    said = ctx.normalized or utterance
    step["chat_scene"] = scene
    step.setdefault("route", "chat")
    if step["route"] == "local":
        step["route"] = "chat"
    if board is None:
        board = ctx.runner.tm.board() if ctx.runner is not None else ()
    user = companion.build_user_message(scene, utterance=said, fact=fact, chat_turns=memory.STORE.chat_turns(), board=board,
                                        actions=memory.STORE.action_history(), mood=COMPANION_MOOD, va=emotion_va.score(said), note=note)
    text = _chat_text(user, step)
    step["llm_ms"] = step["cloud_ms"]
    if text is None:
        if step.get("cloud_fallback"):
            step["route"] = "local"
        return _fallback(fallback, ctx)
    if (check_claims or scene in CLAIM_SCENES) and claims_done(text):
        step["claims_blocked"] = True
        return ["🛡️ 回覆聲稱已經執行，改用固定回覆"] + _fallback(unmet if check_claims else fallback, ctx)
    promised = promised_tools(text)
    if promised and launched:
        step["promised"] = sorted(promised)
    elif promised and not promised & {n for n, _, _ in ctx.calls}:
        step["promise_unmet"] = sorted(promised)
        return ["🛡️ 回覆承諾的動作這一句沒有執行，改用固定回覆"] + _fallback(unmet, ctx)
    ctx.replies.append(text)
    ctx.ai_reply = True
    step["chat_text"] = text
    if scene in companion.CHAT_TRACK_SCENES:
        memory.STORE.add_chat_turn(said, text)
    return [f"☁️ AI 回覆：{text}"]


def _fallback(fallback: Union[str, Callable[[], str]], ctx: ExecContext) -> List[str]:
    text = fallback if isinstance(fallback, str) else fallback()
    ctx.replies.append(text)
    if text.startswith(_FAIL_PREFIXES):  # NO_CLOUD_REPLY：這一步的結果是失敗（UI 顯示錯誤泡泡）
        ctx.results.append(text)
    return [f"💬 {text}"]


def narration_text(scene: str, tasks: Sequence[agent.Task], board: Sequence[dict] = (), **kw) -> Optional[str]:
    """旁白的 Chat（narrator 的 speak，計畫 §5）：失敗回 None（CloudError、length、空字串、CLAIM_SCENES 與轉述工具結果時的完成宣稱、
    終態場景承諾的動作不在任務的 calls 裡）。旁白不寫進任何記憶軌道"""
    user = companion.build_user_message(scene, chat_turns=memory.STORE.chat_turns(), actions=memory.STORE.action_history(), board=board,
                                        mood=COMPANION_MOOD, **kw)
    step: dict = {}
    text = _chat_text(user, step)
    relay = scene == "result" and any(t.extra.get("reply") for t in tasks)  # 轉述看到、查到的內容：沒有動手做什麼
    if text is None or ((relay or scene in CLAIM_SCENES) and claims_done(text)):
        return None
    promised = promised_tools(text)
    if promised and scene in ("result", "failure", "empty", "unmet", "merged"):
        done = {cloud_client.CLOUD_TOOL_TARGETS.get(n, n) for t in tasks for n, _, ok in t.calls if ok} | \
            {n for t in tasks for n, _, ok in t.calls if ok}
        if not promised & done:
            return None
    return text


# ---------- 背景 Agent 的接線（計畫 §3.2；task_runner 注入 ThinAgentFSM）。info＝task.extra ----------
def agent_user_message(info: dict) -> str:
    """Agent 的 user 訊息（§4.1 上下文隔離）：build_user_message（原句、名稱對照、本機搜尋結果、目前視窗）＋最近對話（工具歷程＋極少量使用者原句，
    不含旁白與更早的 Chat 回覆）＋本機已用過的工具＋今天日期（有 web_answer 時）＋前景 Chat 對這一句的回話（front_reply；沒有就不附）"""
    user = build_user_message(info["utterance"], info.get("local_miss"), info.get("front"))
    recent = memory.STORE.render_agent(info.get("done"), user_turns=AGENT_CHAT_CONTEXT_TURNS - 1,  # 啟動這一句本身算一句
                                       skip=info.get("said", ""))
    if recent:
        user += "\n\n## 最近對話\n" + recent
    if info.get("blocked"):
        user += "\n\n## 本機已用過的工具\n" + "、".join(sorted(info["blocked"]))
    if info.get("web"):
        user += "\n\n## 今天日期\n" + today_taipei()
    if info.get("front_reply"):
        user += "\n\n## 前景剛說的話\n" + info["front_reply"]
    return user


def agent_plan(info: dict, replan: Optional[agent.Replan]) -> agent.Plan:
    """PLANNING／REPLANNING 的雲端呼叫（high、4096 token、不帶取樣鍵）；重新規劃附上原計畫與每步一則 role: tool。CloudError 往上拋"""
    messages = [{"role": "system", "content": cloud_client.AGENT_SYSTEM_PROMPT}, {"role": "user", "content": agent_user_message(info)}]
    if replan is not None:
        ids = [f"call_{i}" for i in range(len(replan.calls))]
        messages.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": i, "type": "function", "function": {"name": n, "arguments": a if isinstance(a, str) else json.dumps(a, ensure_ascii=False)}}
            for i, (n, a) in zip(ids, replan.calls)]})
        messages += [{"role": "tool", "tool_call_id": i, "content": o} for i, o in zip(ids, replan.observations)]
    meta: dict = {}
    try:
        message = cloud_client.chat(messages, tools=cloud_client.agent_tools(info["web"], info["origin"]), max_tokens=AGENT_MAX_TOKENS,
                                    sampling={"reasoning_effort": AGENT_REASONING_EFFORT}, meta=meta)
    finally:
        info.setdefault("plans", []).append(meta)
    calls = []
    for call in message.get("tool_calls") or []:
        func = call.get("function") if isinstance(call, dict) else None
        func = func if isinstance(func, dict) else {}
        raw = func.get("arguments", {})
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            args = raw  # 交給 preflight 拒絕（參數不是合法 JSON）
        calls.append((func.get("name", ""), args))
    return agent.Plan(calls, meta.get("finish_reason"), meta.get("completion_tokens") or 0)


def agent_preflight(info: dict, calls: List[Tuple[str, dict]]) -> agent.Preflight:
    """PREFLIGHT：每一步各自過 validate_calls（查與開、對象守門）；被封鎖的略過（記在 info["cloud_blocked"]），被拒的記原因（整份不執行）"""
    schemas = cloud_client.agent_schemas(info["web"])
    visible = agent.visible_tools("planning", info["origin"], web=info["web"])
    ok: List[Tuple[str, dict]] = []
    rejected: Dict[int, str] = {}
    for i, (name, args) in enumerate(calls):
        if name in schemas and name not in visible:  # 這個任務看不到的工具（origin=chat 的電源工具）：整份不執行，不等到執行時才被否決
            rejected[i] = f"這個任務不能用 {name}"
            continue
        meta: dict = {}
        passed, rej, reroutes = validate_calls([{"function": {"name": name, "arguments": args}}], info["utterance"], info.get("local_miss"),
                                               meta, info.get("targets") or set(), schemas, info.get("blocked"))
        info.setdefault("cloud_blocked", []).extend(meta.get("cloud_blocked") or [])
        if rej:
            rejected[i] = rej[0]
            continue
        ok += passed
        info.setdefault("reroutes", []).extend(reroutes)
    return agent.Preflight(ok, rejected)


def agent_fallback(info: dict) -> List[Tuple[str, dict]]:
    """第一份計畫是空的（EMPTY 前）：原句要看畫面 → 補 read_screen；本機 0 筆轉交 → 記下「找不到」（旁白直接送）；
    會變的事實（前景 Chat 只能憑記憶說）、網路查詢沒被封鎖、有 web_answer，又不是否定或敘述 → 補 web_answer（U12）。其他回空（EMPTY）"""
    text = info["utterance"].strip()
    if _is_look_at_screen(text):
        return [("read_screen", {})]
    if info.get("local_miss") is not None:
        info["local_miss_reply"] = local_miss_reply(info["local_miss"], "AI 沒有選擇上網搜尋")
        return []
    s = canonicalize_clause(text)
    query = None if negation_blocked(s) else verify_query(text, s)  # 『不要查周杰倫是誰』『剛剛查過…』：空計畫就是對的
    if query and info.get("web") and "web" not in _kinds(info.get("blocked") or ()):
        return [("web_answer", {"query": query})]
    return []


def agent_execute(ctx: ExecContext, name: str, args: dict) -> Tuple[bool, str]:
    """EXECUTING 的一步（任務自己的 ExecContext）：Agent 的工具名稱換成本機名稱再 run_tool；以 _FAIL_PREFIXES 判斷成敗。
    回傳的文字＝這一步產生的回覆（read_screen、web_answer：旁白轉述的內容），沒有就是結果字串"""
    before = len(ctx.replies)
    res = run_tool(cloud_client.CLOUD_TOOL_TARGETS.get(name, name), args, ctx)
    reply = " ".join(ctx.replies[before:]).strip()
    return not res.startswith(_FAIL_PREFIXES), reply or res


def warmup_llm() -> Optional[float]:
    """啟動時送一次極短請求，把首次載入／編譯成本吃掉；回傳耗時秒數。
    LLM 連不上時只印警告並回傳 None，不讓程式結束（Fast Path 照常可用）"""
    start = time.perf_counter()
    try:  # 帶上與正式請求相同的 system prompt，prefix cache 才會對到
        _llm([{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": "你好"}], timeout=WARMUP_TIMEOUT_S)
    except LLMError as e:
        print(f"⚠️ LLM 暖機失敗：{e}（Fast Path 仍可使用）")
        return None
    reset_llm_breaker()
    return time.perf_counter() - start
