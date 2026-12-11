"""AI 軌道（Slow Path）：本機 LLM 先規劃與執行、需要時升級到雲端（needs_cloud）、驗證、執行與暖機。"""
import json
import re
import time
from typing import Dict, List, Optional, Sequence, Set, Tuple
from mac_ai.config import (AGENT_MAX_TOKENS, AGENT_REASONING_EFFORT, CHAT_MAX_TOKENS, CHAT_SAMPLING, COMPANION_MOOD, PLAN_TIMEOUT_S,
                           WARMUP_TIMEOUT_S)
from mac_ai.router import agent, cloud_client, companion, context, emotion_va, memory, search_client
from mac_ai.router import local_actions  # noqa: F401  匯入即登錄本機工具（LOCAL_TOOLS），本模組的 run_tool 要靠它
from mac_ai.router.actions import run_tool
from mac_ai.router.answer_tools import today_taipei
from mac_ai.router.cloud_client import CloudError
from mac_ai.router.exec_context import _FAIL_PREFIXES, ExecContext, front_context
from mac_ai.router.fast_path import _NARR_RE, _NEG_RE, FastPathMatcher, Match, answer_mode, canonicalize_clause
from mac_ai.router.lexicon import QUERY_CUES, _OPEN, _alias_index, _alt, _compact, build_hint_lines, project_index
from mac_ai.router.llm_client import LLMError, _llm, reset_llm_breaker
from mac_ai.router.query_intent import explicit_open, has_action_cue, verify_query
from mac_ai.router.tools import validate_tool_call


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


_WEB_TOOLS = ("web_answer", "web_search_or_open_url", "site_search")  # 開網頁或回答由原句決定的幾個工具（validate_calls）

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
    return bool(_LOOK_AT_SCREEN_RE.search(text)) and not any(p.search(text) for p in (_NEG_RE, _NARR_RE, _NOT_A_REQUEST_RE))


# G1（計劃書 §15）：Fast Path 守門擋下的句子交給 LLM 後，4bit 模型幾乎不理會否定（實測 30 句×3 次：
# 『不要鎖定螢幕』『別讓電腦睡眠』『剛剛鎖定螢幕了』都照做，63 次不該動作中 27 次是睡眠／鎖定／關 App；改提示詞無效）。
# 所以否定／敘述句不讓 LLM 規劃工具，只回話；資訊提問只保留不改變狀態的工具。
# 『可以幫我開小算盤嗎』『今天台北會下雨嗎』這類只有『嗎』的是非問句／客氣請求不擋（實測 AI 都做對）。
_INFO_QUESTION_RE = re.compile(_alt(QUERY_CUES["info_question"]))
# front_action 只有雲端會呼叫（『怎麼全螢幕』『關閉視窗要按什麼』是在問，不是要做）
# 說『關掉／關閉…』就一定是關閉：雲端的 front_action 不能把它換成最小化（『收起來』→ 最小化可以）
_CLOSE_RE = re.compile(r"關掉|關閉|關起來|關上|退出|結束|關$")
STATE_TOOLS = frozenset({"control_mac_app", "set_system_volume", "adjust_screen_brightness", "system_power_action", "open_project",
                         "front_action"})
# 否定／敘述句不送本機模型：實測（19 句×3 次）本機 chat 回覆有 7 句謊稱已執行（『昨天把音量調到50』→『音量已調整至50』、
# 『電腦剛剛自己睡眠了』→『睡眠模式已啟動』），system 裡寫明不得聲稱已執行也沒用。沒有雲端時回固定句；有雲端時只聊天（ADR 0037）
NO_ACTION_REPLY = "好，我沒有執行任何動作。"
NO_CLOUD_REPLY = "⚠️ 沒有雲端 AI，這句沒有處理：「{}」"  # 需要雲端、這一段本機又什麼都沒做時（本機不聊天，ADR 0037）
# G1 只聊天那一步的安全網：雲端回覆聲稱已經完成操作（『已幫你關掉睡眠』）就改回 NO_ACTION_REPLY。詞表擋不完所有說法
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
    """這一句 fastpath（Fast Path 規則＋本機 LLM）已經呼叫過的工具名稱，不論成功或失敗：雲端不能再用（只看同一句，「再往下」是有意重複上一句）。
    雲端執行的、以及只是標記的 chat_reply 不算"""
    cloud = set(ctx.cloud_calls)
    return {n for i, (n, _, _) in enumerate(ctx.calls) if i not in cloud and n != "chat_reply"}


def needs_cloud(calls: List[Tuple[str, dict]], error: bool = False) -> bool:
    """升級條件（純函式，ADR 0037）：看本機這一次規劃的結果，任一成立就升級到雲端——
    本機 LLM 不可用（error）、沒有要執行的工具（沒選、全部被 validate_calls 拒絕、提問句把會改變狀態的工具丟光）、選了 chat_reply（這段要回話，本機不聊天）。
    本機選了工具（沒有 chat_reply）就不升級，不論執行成功或失敗"""
    return error or not calls or any(n == "chat_reply" for n, _ in calls)
# 糾正句開頭的『沒有／不是』是在糾正上一句，不是否定動作（實測：『沒有我說的是這網頁』『沒有，我說的是這個畫面』）
_CORRECTION_RE = re.compile(r"^(?:沒有|不是|不對)(?:啦|喔|啊|耶|欸)?")


def _strip_correction(clause: str) -> str:
    rest = _CORRECTION_RE.sub("", clause, count=1)
    return rest if rest != clause and (not rest or rest.startswith(("我說", "我是說", "我要", "是"))) else clause


def intent_guard(utterance: str) -> Optional[str]:
    """no_action：有任一子句是否定／敘述（整步只回話，寧可少做）；info_question：每個子句都是資訊提問；其餘 None"""
    m = FastPathMatcher()
    clauses = [c for c in (_strip_correction(canonicalize_clause(c)) for c in m.split_clauses(utterance)) if c]
    if any(m._blocked(c) for c in clauses):
        return "no_action"
    if clauses and all(_INFO_QUESTION_RE.search(c) for c in clauses):
        return "info_question"
    return None


def _local_reroute(utterance: str, query: str) -> Optional[Match]:
    """LLM 要開網頁搜尋時，依原句重新判斷範圍：原句是『找／打開』（或帶本機範圍詞），而且受詞是 App、專案、資料夾、
    檔案時，改走本機（本機優先）。『搜尋／查』沒帶範圍詞的維持網頁；否定、敘述、提問句也不導向"""
    matcher = FastPathMatcher()
    q = _compact(query)
    for clause in matcher.split_clauses(utterance):
        m = matcher.match_local(clause)
        if m is not None and m.intent.domain == "file" and not m.intent.slots.get("local_only"):
            continue  # 沒有本機證據：模型判斷要上網，就尊重它（本機已由 Fast Path 先找過）
        if m is not None and m.intent is not None and q and (q in _compact(m.intent.target) or _compact(m.intent.target) in q):
            return m
    return None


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
    標題用『名稱對照』：實測用『已知詞庫』時，『幫我開檔案總管』會被規劃成 open_project"""
    parts = [utterance]
    hints = build_hint_lines(utterance)
    if hints:
        parts.append("## 名稱對照\n" + "\n".join(f"- {h}" for h in hints))
    if local_miss is not None:
        parts.append("## 本機搜尋結果\n" + local_miss_hint(local_miss))
    if front:
        parts.append("## 目前視窗\n" + front)
    return "\n\n".join(parts)


def validate_calls(tool_calls: list, utterance: str, local_miss: Optional[dict], meta: Optional[dict],
                   targets: Set[str], schemas: Optional[dict] = None,
                   blocked: Optional[Set[str]] = None, agent: bool = False) -> Tuple[List[Tuple[str, dict]], List[str], List[str]]:
    """模型回傳的 tool_calls（本機、雲端共用）→ (通過驗證的 [(工具, 參數)], 被拒絕的原因, 導向本機的紀錄)。
    依序：格式 → validate_tool_call → 對象守門 → 搜尋意圖守門 → 轉交時用原話 → 本機優先導向 → 工具名稱封鎖。
    blocked：這一句 fastpath 用過的工具（雲端才傳，見 fastpath_tools）；同類（_SAME_KIND）也算。被封鎖的不執行、不算拒絕，記在 meta["cloud_blocked"]。
    schemas：雲端傳 CLOUD_SCHEMAS（多了 front_action、site_search；有搜尋金鑰時再多 web_answer）；site_search 通過後換成本機的 context_search 執行。
    開網頁或回答由原句決定、不由模型決定（answer_mode，計畫 §4.1）：模型呼叫 web_answer 但原句明說要看畫面 → 改成開網頁；
    模型要開網頁搜尋（web_search_or_open_url、site_search）但原句是在問事情，而且這次有 web_answer → 改成 web_answer。query 沿用模型給的。
    agent（背景 Agent，計畫 §3.2「查與開」）：不做上面的雙向改寫，改成——web_answer 照用；開網頁類只有原句明說要開（explicit_open）才開，
    明說要開本身就算搜尋意圖，網址只放行原句字面出現的與原句說的詞庫網站首頁；沒明說開 → 改成 web_answer（沒有搜尋金鑰則拒絕）；
    不導回本機；回傳 Agent 的工具名稱（dark_mode、site_search 不換成本機名稱，執行時才換）"""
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
        if not err and agent and name in ("web_search_or_open_url", "site_search"):
            if explicit_open(utterance):
                agent_open = True
                url = clean["query"].strip()
                if _URL_RE.match(url.lower()):
                    allowed_url = _agent_url(utterance, url)
                    if allowed_url is None:
                        err = f"{name} 被略過：網址不是原句說的（只開原句裡的網址或說到的網站首頁）"
                    else:
                        clean = {**clean, "query": allowed_url}
            elif schemas and "web_answer" in schemas:
                reroutes.append(f"[Agent 導向] 沒說開，改背景查：{name}「{clean['query']}」→ web_answer")
                name = "web_answer"
            else:
                err = f"{name} 被略過：這句話沒有明說要打開網頁"
        elif not err and name in _WEB_TOOLS and schemas and "web_answer" in schemas and not agent:
            mode = answer_mode(utterance)
            if name == "web_answer" and mode == "open":
                name = "web_search_or_open_url"
                reroutes.append(f"[Answer 導向] web_answer「{clean['query']}」→ 開網頁（原句要看畫面）")
            elif name != "web_answer" and mode == "answer":
                reroutes.append(f"[Answer 導向] {name}「{clean['query']}」→ web_answer（原句是在問事情）")
                name = "web_answer"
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
            if meta is not None:
                meta["model_query"], meta["used_query"] = clean["query"], local_miss["query"]
            clean = {**clean, "query": local_miss["query"]}
            if (name, clean) in calls:
                continue
        if name in ("web_search_or_open_url", "site_search") and local_miss is None and not agent:
            local = _local_reroute(utterance, clean["query"])
            if local is not None:
                calls.extend(a for a in local.actions if allowed(a[0]))
                reroutes.append(f"[Domain 導向] 搜尋「{clean['query']}」→ {local.intent.domain}")
                if meta is not None:
                    meta["intent"] = local.intent.to_log()
                continue
        target = cloud_client.CLOUD_TOOL_TARGETS.get(name, name)
        if allowed(func.get("name", ""), name, target):
            calls.append((name if agent else target, clean))
    return calls, rejected, reroutes


def plan_slow_path(utterance: str, meta: Optional[dict] = None, local_miss: Optional[dict] = None,
                   front: Optional[str] = None, targets: Optional[Set[str]] = None) -> Tuple[List[Tuple[str, dict]], Optional[str], List[str]]:
    """送 LLM 規劃工具呼叫。回傳 (通過驗證的 [(工具, 參數)], LLM 純文字回覆, 被拒絕的原因)。
    meta 若有傳入，回填 llm（server timings）與 validate_ms；LLM 不可用時拋出 LLMError。
    local_miss：本機搜尋 0 筆而轉交過來（{"label", "scope"}）→ 提示模型本機結果，且不再導回本機（避免繞圈）。
    targets：「它」可以指的對象（預設＝記憶裡最近成功的操作）"""
    llm_meta: dict = {}
    message = _llm(
        [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": build_user_message(utterance, local_miss, front)}],
        # 192：工具呼叫每個約 23 tokens（4 個工具實測 94）；模型對提問偶爾直接寫長篇 content（不採用），
        # 實測 261 tokens／6.5 秒、甚至寫到逾時，上限讓它最多約 5 秒就收手
        timeout=PLAN_TIMEOUT_S, max_tokens=192, meta=llm_meta,
    )
    t = time.perf_counter()
    calls, rejected, reroutes = validate_calls(message.get("tool_calls") or [], utterance, local_miss, meta,
                                               memory.STORE.targets() if targets is None else targets)
    if meta is not None:
        meta["llm"] = llm_meta
        meta["validate_ms"] = (time.perf_counter() - t) * 1000
        meta["reroutes"] = reroutes
    return calls, message.get("content"), rejected


def plan_cloud(utterance: str, ctx: ExecContext, step: dict, targets: Set[str], local_miss: Optional[dict] = None,
               blocked: Optional[Set[str]] = None) -> Tuple[List[Tuple[str, dict]], str, List[str]]:
    """雲端規劃：工具＝TOOLS_SCHEMA（chat_reply 多一個 text 參數）＋front_action、site_search（有 BRAVE_API_KEY 再加 web_answer），同一套驗證（validate_calls）。user 訊息＝本機的 build_user_message＋最近對話（有 web_answer 時再加今天日期）。
    local_miss：本機 0 筆轉交過來（U4）→ 與本機規劃相同：附本機搜尋結果、網頁搜尋用原話、不導回本機。
    blocked：這一句 fastpath 用過的工具；在最近對話後面告訴模型不要再呼叫，並在 validate_calls 封鎖（工具清單不變，前綴快取才不會失效）。
    回傳 (通過驗證的呼叫, 文字回覆, 被拒絕的原因)；雲端不可用時拋 CloudError"""
    user = build_user_message(utterance, local_miss, front=front_hint(ctx))
    mem = memory.STORE.render(ctx.calls)
    if mem:
        user += "\n\n## 最近對話\n" + mem
        step["memory_turns"] = len(memory.STORE.recent())
    if blocked:
        user += f"\n\n這一句本機已用過的工具：{'、'.join(sorted(blocked))}（這些不要再呼叫）"
    meta: dict = {}
    web = search_client.available()  # 有搜尋金鑰才多給 web_answer；沒有時工具清單與以前逐字相同
    if web:  # 不給日期時模型會把「今年」「最近」編成訓練資料的年份（2026-11-23 實測，計畫 §9.5）；沒有金鑰時訊息不變
        user += "\n\n## 今天日期\n" + today_taipei()  # 與回答那次同一個時鐘（prefs_db._now，測試可注入）
    try:
        message = cloud_client.chat([{"role": "system", "content": cloud_client.CLOUD_SYSTEM_PROMPT},
                                     {"role": "user", "content": user}], tools=cloud_client.cloud_tools(web), meta=meta)
    finally:
        step["cloud"] = meta
    tool_calls, say = cloud_client.split_chat_texts(message.get("tool_calls") or [])  # chat_reply(text)：伴隨工具的文字回覆
    calls, rejected, reroutes = validate_calls(tool_calls, utterance, local_miss, step, targets, cloud_client.cloud_schemas(web), blocked)
    step["reroutes"] = reroutes
    return calls, message.get("content") or " ".join(say), rejected


def _execute_cloud(utterance: str, step: dict, ctx: ExecContext, guard: Optional[str], targets: Set[str],
                   local_miss: Optional[dict] = None, blocked: Optional[Set[str]] = None) -> Optional[List[str]]:
    """雲端規劃並在本機執行（本機 LLM 之後、needs_cloud 成立時才呼叫）；雲端不可用或沒有任何回應回傳 None（呼叫端不改用本機模型聊天）。
    blocked：這一句 fastpath 用過的工具，雲端再提出時不執行（step["cloud_blocked"]），文字仍然採用；那個工具在 fastpath 失敗過則不採用。
    文字回覆只在「沒有工具」或「工具全部通過驗證且執行成功」時採用（避免回『已幫你打開』但其實被拒絕）。
    U12 安全網：雲端只回文字、原句卻在問會變的事實 → 不採用那段文字，改成 web_answer（查詢字用原話；網路查詢類已用過時不改）。
    local_miss（U4）：模型沒有選任何動作 → 保底的『找不到』（與本機相同）"""
    step["route"] = "cloud"
    t0 = time.perf_counter()
    try:
        calls, content, rejected = plan_cloud(utterance, ctx, step, targets, local_miss, blocked=blocked)
    except CloudError as e:
        step["route"], step["cloud_fallback"] = "local", str(e)
        print(f"☁️ 雲端無法使用（{e}）")
        return None
    finally:
        step["cloud_ms"] = (time.perf_counter() - t0) * 1000
    logs = [f"⚠️ 已拒絕不合法的工具呼叫：{r}" for r in rejected] + list(step.get("reroutes") or [])
    if step.get("cloud_blocked"):
        logs.append(f"⏭️ 這一句已經用過，雲端不再執行：{', '.join(step['cloud_blocked'])}")
    if not calls and not rejected and content and local_miss is None and "web" not in _kinds(blocked or ()):
        query = verify_query(utterance.strip(), canonicalize_clause(utterance.strip()))
        if query:
            calls, content = [("web_answer", {"query": query})], None
            note = f"[Route 導向] 不憑記憶回答：「{query}」→ web_answer"
            step.setdefault("reroutes", []).append(note)
            logs.append(note)
    if local_miss is not None and not calls:  # 模型判斷不是網路查詢、也沒有別的事要做：確認找不到（同本機）
        text = local_miss_reply(local_miss, "AI 沒有選擇上網搜尋")
        ctx.replies.append(text)
        ctx.results.append(text)
        return logs + [text]
    dropped = False
    if guard == "info_question":
        drop = [(n, a) for n, a in calls if n in STATE_TOOLS]
        if drop:
            calls = [(n, a) for n, a in calls if n not in STATE_TOOLS]
            step["guard_dropped"] = [n for n, _ in drop]
            logs.append(f"🛡️ 提問句不執行會改變狀態的動作：{', '.join(f'{n}({a})' for n, a in drop)}")
            dropped = True
    if not calls and not rejected and not content and not step.get("cloud_blocked"):
        if _is_look_at_screen(utterance):
            return logs + [f"[Slow Path - 補救] read_screen({{}}) -> {_run_cloud_tool('read_screen', {}, ctx)}"]
        step["route"], step["cloud_fallback"] = "local", "沒有回應"  # 沒有工具也沒有文字：當成雲端失敗
        return None
    if rejected and not calls:
        ctx.status = "rejected"
    for name, args in calls:
        logs.append(f"[Slow Path - 雲端] {name}({args}) -> {_run_cloud_tool(name, args, ctx)}")
    # 被封鎖的工具在 fastpath 是失敗的：雲端的文字可能在說它做好了（『已經幫你靜音了』），跟執行失敗一樣不採用
    blocked_failed = _kinds(step.get("cloud_blocked") or ()) & _kinds(n for i, (n, _, ok) in enumerate(ctx.calls)
                                                                      if not ok and i not in ctx.cloud_calls)
    all_ok = not rejected and not dropped and not blocked_failed and not any(r.startswith(_FAIL_PREFIXES) for r in ctx.results)
    if content and all_ok and not {"read_screen", "web_answer"} & {n for n, _ in calls}:  # 看畫面、長尾回答的結果本身就是回覆
        ctx.replies.append(content)
        ctx.ai_reply = True
        logs.append(f"☁️ AI 回覆：{content}")
    return logs


def _run_cloud_tool(name: str, args: dict, ctx: ExecContext) -> str:
    """執行雲端規劃的工具，並記下它在 ctx.calls 的索引（fastpath_tools 不算它）"""
    res = run_tool(name, args, ctx)
    ctx.cloud_calls.append(len(ctx.calls) - 1)
    return res


# 這些場景的 Chat 文字有完成宣稱（claims_done）就不採用（計畫 §10.0.2 G4）：結果還沒出來、或沒做成
CLAIM_SCENES = frozenset({"opening", "reply_check", "status", "progress", "slow", "failure", "unmet"})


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


def chat_lane(scene: str, utterance: str, ctx: ExecContext, step: dict, fallback: str, note: str = "",
              check_claims: bool = False, unmet: str = NO_ACTION_REPLY, fact: str = "", board: Sequence[dict] = (),
              launched: bool = False) -> List[str]:
    """前景 Chat（計畫 §6）：companion 組成純敘事的 user 訊息，不帶工具呼叫雲端一次，文字只拿來顯示、永遠不進路由。
    note：程式已經在背景做了、或沒做的事（敘事句）；fact：reply_check／cancelled 場景的事實；board：即時看板。
    沒有雲端、CloudError、length、空字串 → fallback（固定句，本機不聊天）；
    check_claims（G1）或 CLAIM_SCENES：回覆聲稱已經執行（claims_done）→ fallback；
    回覆承諾的動作（promised_tools）：launched（背景任務剛啟動）→ 記在 step["promised"] 交給 TaskManager.attach_promise；
    否則不在這一句執行過的呼叫裡 → unmet。reply／reply_check 採用的文字寫進 Chat 對話軌道（memory.add_chat_turn）"""
    ctx.utterance = utterance
    if not cloud_client.available():
        step.setdefault("route", "local")
        return _fallback(fallback, ctx)
    said = ctx.normalized or utterance
    step["chat_scene"] = scene
    step.setdefault("route", "chat")
    if step["route"] == "local":
        step["route"] = "chat"
    user = companion.build_user_message(scene, utterance=said, fact=fact, chat_turns=memory.STORE.chat_turns(), board=board,
                                        actions=memory.STORE.action_history(), mood=COMPANION_MOOD, va=emotion_va.score(said), note=note)
    text = _chat_text(user, step)
    step["llm_ms"] = step.get("local_ms", 0.0) + step["cloud_ms"]
    if text is None:
        if step.get("cloud_fallback"):
            step["route"] = "local"
        return _fallback(fallback, ctx)
    if (check_claims or scene in CLAIM_SCENES) and claims_done(text):
        step["claims_blocked"] = True
        return ["🛡️ 回覆聲稱已經執行，改用固定回覆"] + _fallback(fallback, ctx)
    promised = promised_tools(text)
    if promised and launched:
        step["promised"] = sorted(promised)
    elif promised and not promised & {n for n, _, _ in ctx.calls}:
        step["promise_unmet"] = sorted(promised)
        return ["🛡️ 回覆承諾的動作這一句沒有執行，改用固定回覆"] + _fallback(unmet, ctx)
    ctx.replies.append(text)
    ctx.ai_reply = True
    if scene in companion.CHAT_TRACK_SCENES:
        memory.STORE.add_chat_turn(said, text)
    return [f"☁️ AI 回覆：{text}"]


def _fallback(text: str, ctx: ExecContext) -> List[str]:
    ctx.replies.append(text)
    if text.startswith(_FAIL_PREFIXES):  # NO_CLOUD_REPLY：這一步的結果是失敗（UI 顯示錯誤泡泡）
        ctx.results.append(text)
    return [f"💬 {text}"]


def narration_text(scene: str, tasks: Sequence[agent.Task], board: Sequence[dict] = (), **kw) -> Optional[str]:
    """旁白的 Chat（narrator 的 speak，計畫 §5）：失敗回 None（CloudError、length、空字串、CLAIM_SCENES 的完成宣稱、
    終態場景承諾的動作不在任務的 calls 裡）。旁白不寫進任何記憶軌道"""
    user = companion.build_user_message(scene, chat_turns=memory.STORE.chat_turns(), actions=memory.STORE.action_history(), board=board,
                                        mood=COMPANION_MOOD, **kw)
    step: dict = {}
    text = _chat_text(user, step)
    if text is None or (scene in CLAIM_SCENES and claims_done(text)):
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
    不含 Chat 回覆與旁白）＋本機已用過的工具＋今天日期（有 web_answer 時）"""
    user = build_user_message(info["utterance"], info.get("local_miss"), info.get("front"))
    recent = memory.STORE.render_agent(info.get("done"))
    if recent:
        user += "\n\n## 最近對話\n" + recent
    if info.get("blocked"):
        user += "\n\n## 本機已用過的工具\n" + "、".join(sorted(info["blocked"]))
    if info.get("web"):
        user += "\n\n## 今天日期\n" + today_taipei()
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
    """PREFLIGHT：每一步各自過 validate_calls（agent 模式：查與開）＋提問守門；被封鎖的略過，被拒的記原因（整份不執行）"""
    schemas = cloud_client.agent_schemas(info["web"])
    ok: List[Tuple[str, dict]] = []
    rejected: Dict[int, str] = {}
    for i, (name, args) in enumerate(calls):
        meta: dict = {}
        passed, rej, reroutes = validate_calls([{"function": {"name": name, "arguments": args}}], info["utterance"], info.get("local_miss"),
                                               meta, info.get("targets") or set(), schemas, info.get("blocked"), agent=True)
        if not rej and info.get("guard") == "info_question" and \
                any(cloud_client.CLOUD_TOOL_TARGETS.get(n, n) in STATE_TOOLS for n, _ in passed):
            rej = [f"{name} 被略過：提問句不執行會改變狀態的動作"]
        if rej:
            rejected[i] = rej[0]
            continue
        ok += passed
        info.setdefault("reroutes", []).extend(reroutes)
    return agent.Preflight(ok, rejected)


def agent_fallback(info: dict) -> List[Tuple[str, dict]]:
    """第一份計畫是空的（EMPTY 前）：原句要看畫面 → 補 read_screen；origin=agent：本機 0 筆轉交 → 記下「找不到」（旁白直接送）；
    會變的事實、網路查詢沒被封鎖、有 web_answer → 補 web_answer（U12）。其他回空（EMPTY）"""
    text = info["utterance"].strip()
    if _is_look_at_screen(text):
        return [("read_screen", {})]
    if info["origin"] != "agent":
        return []
    if info.get("local_miss") is not None:
        info["local_miss_reply"] = local_miss_reply(info["local_miss"], "AI 沒有選擇上網搜尋")
        return []
    query = verify_query(text, canonicalize_clause(text))
    if query and info.get("web") and "web" not in _kinds(info.get("blocked") or ()):
        return [("web_answer", {"query": query})]
    return []


def agent_execute(ctx: ExecContext, name: str, args: dict) -> Tuple[bool, str]:
    """EXECUTING 的一步（任務自己的 ExecContext）：Agent 的工具名稱換成本機名稱再 run_tool；以 _FAIL_PREFIXES 判斷成敗。
    回傳的文字＝這一步產生的回覆（read_screen、web_answer 的結果本身就是回覆），沒有就是結果字串"""
    before = len(ctx.replies)
    res = run_tool(cloud_client.CLOUD_TOOL_TARGETS.get(name, name), args, ctx)
    reply = " ".join(ctx.replies[before:]).strip()
    return not res.startswith(_FAIL_PREFIXES), reply or res


def execute_slow_path_llm(utterance: str, timing: Optional[dict] = None, ctx: Optional[ExecContext] = None,
                          local_miss: Optional[dict] = None) -> List[str]:
    """slow 段（ADR 0037）：本機 LLM 先規劃並執行；needs_cloud 成立才升級到雲端，雲端不能再用這一句 fastpath 用過的工具。
    沒有雲端或雲端失敗時不改用本機模型聊天：本機有執行動作就照常回報，什麼都沒做就回 NO_CLOUD_REPLY（狀態算失敗）。
    若傳入 timing，回填 local_ms、cloud_ms、llm_ms（兩者合計）、llm（server timings）、validate_ms。
    本機 LLM 不可用、雲端也沒處理時拋出原本的 LLMError，由呼叫端補救（與以前相同）。
    local_miss：本機搜尋 0 筆轉交過來；沒有任何動作、也沒有雲端時回保底的『找不到』"""
    step = timing if timing is not None else {}
    ctx = ctx or ExecContext()
    ctx.utterance = utterance
    guard = intent_guard(utterance) if local_miss is None else None
    if guard is not None:
        step["guard"] = guard
    if guard == "no_action":  # G1：不呼叫本機 LLM、不執行任何工具；有雲端時只聊天，沒有回固定句
        logs = ["🛡️ 這句是否定或敘述，不執行任何電腦操作"]
        return logs + chat_lane("reply", utterance, ctx, step, NO_ACTION_REPLY, note=companion.G1_NOTE, check_claims=True)
    targets = memory.STORE.targets() | memory.targets_of(ctx.calls)  # 「它」可以指的對象：最近幾輪＋這一句前面幾步
    step["route"] = "local"
    calls: List[Tuple[str, dict]] = []
    rejected: List[str] = []
    error: Optional[LLMError] = None
    t0 = time.perf_counter()
    try:
        calls, _, rejected = plan_slow_path(utterance, step, local_miss, front_hint(ctx), targets)
    except LLMError as e:
        error, step["local_error"] = e, str(e)
    finally:
        step["local_ms"] = step["llm_ms"] = (time.perf_counter() - t0) * 1000
    llm = step.get("llm") or {}
    if llm.get("prefill_ms") is not None and llm.get("decode_ms") is not None:
        llm["overhead_ms"] = max(0.0, step["local_ms"] - llm["prefill_ms"] - llm["decode_ms"])

    logs = [f"⚠️ 已拒絕不合法的工具呼叫：{r}" for r in rejected] + list(step.get("reroutes") or [])
    if guard == "info_question":
        dropped = [(n, a) for n, a in calls if n in STATE_TOOLS]
        if dropped:
            calls = [(n, a) for n, a in calls if n not in STATE_TOOLS]
            step["guard_dropped"] = [n for n, _ in dropped]
            logs.append(f"🛡️ 提問句不執行會改變狀態的動作：{', '.join(f'{n}({a})' for n, a in dropped)}")
    if error is None and not calls and not rejected and _is_look_at_screen(utterance):
        return logs + [f"[Slow Path - 補救] read_screen({{}}) -> {run_tool('read_screen', {}, ctx)}"]
    for name, args in calls:  # 本機先：動作在呼叫雲端之前就發生
        logs.append(f"[Slow Path - LLM] {name}({args}) -> {run_tool(name, args, ctx)}")
    if not needs_cloud(calls, error is not None):
        return logs
    step["needs_cloud"] = True
    if cloud_client.available() and error is None and calls and not rejected and local_miss is None and \
            all(n == "chat_reply" for n, _ in calls):  # 本機判成只要回話（計畫 §2.1）
        query = verify_query(utterance.strip(), canonicalize_clause(utterance.strip()))
        if query and "web" not in _kinds(fastpath_tools(ctx)):  # U12：會變的事實不憑記憶回答
            note, args = f"[Route 導向] 不憑記憶回答：「{query}」→ web_answer", {"query": query}
            step["route"], step["reroutes"] = "cloud", list(step.get("reroutes") or []) + [note]
            return logs + [note, f"[Slow Path - 雲端] web_answer({args}) -> {_run_cloud_tool('web_answer', args, ctx)}"]
        if not has_action_cue(utterance) and not _is_look_at_screen(utterance):
            return logs + chat_lane("reply", utterance, ctx, step, NO_CLOUD_REPLY.format(utterance))
    if cloud_client.available():
        more = _execute_cloud(utterance, step, ctx, guard, targets, local_miss, blocked=fastpath_tools(ctx))
        step["llm_ms"] = step["local_ms"] + step["cloud_ms"]
        if more is not None:
            return logs + more
    if error is not None:
        raise error
    if any(n != "chat_reply" for n, _ in calls):  # 本機已經執行的動作照常回報，不另外聊天
        return logs
    if rejected and not calls:  # 本機選的工具全部被拒：狀態維持 rejected（比 exec_failed 具體）
        ctx.status = "rejected"
    text = local_miss_reply(local_miss, "AI 沒有選擇上網搜尋") if local_miss is not None else NO_CLOUD_REPLY.format(utterance)
    ctx.replies.append(text)
    ctx.results.append(text)  # 這一步的結果是失敗（UI 顯示錯誤泡泡）
    return logs + [text]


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
