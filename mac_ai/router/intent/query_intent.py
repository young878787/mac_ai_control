"""查詢分類（計畫 docs/plans/completed/2026-11-23-query-routing.md §4.1）：一句話要找什麼（target）、怎麼給（mode）。
純函式：不碰網路、LLM、子程序、資料庫，也不讀前景；catalog 只做唯讀查詢（與 domain.resolve_intent 相同）。
分類結果由 fast_path._route_query 依對應表（§4.2）換成動作。"""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from mac_ai.router.intent.domain import _REALTIME_RE, SCOPE_WORDS, FindRequest, Intent, parse_find, resolve_intent
from mac_ai.router.text.lexicon import APP_KIND, QUERY_CUES, WEATHER_CITY_ALIASES, _OPEN, _alt, _compact

_I = re.IGNORECASE
_LOCAL_DOMAINS = ("app", "project", "folder", "file")

# ---- 查資訊：開網頁還是直接回答（計畫 docs/plans/completed/2026-11-21-web-answer.md §4.1）。純比對，不碰網路、LLM、子程序，也不讀前景 ----
# 明說要看畫面（瀏覽器、網站、Google、上網、給我看、顯示、在 X 搜尋、句首的搜尋）：開網頁，優先於一切（明說優先，同 0006）
_OPEN_CUE_RE = re.compile(
    rf"{_alt(QUERY_CUES['open_cue'] + SCOPE_WORDS['web'])}|在.{{1,12}}?(?:{_alt(QUERY_CUES['lead_search'])})", re.IGNORECASE)
# 問句或要求告知：直接回答（「誰」不只收「是誰」：只收「是誰」時「勇士隊最近一場比賽誰贏了」被當成開網頁，2026-11-23 實測）
_ASK_RE = re.compile(_alt(QUERY_CUES["ask"]))
# 有接 API 的高頻類別（目前只有天氣）；說了類別、沒說要看畫面，查／找也是要答案
_CATEGORY_RE = re.compile(_alt(QUERY_CUES["answer_category"]))


# 天氣窄規則：整句要完全符合「（查／告訴我…）（縣市）（時間）（縣市）（的）主題（時間）（語尾）」才收，其餘（天氣之子是什麼電影、今天天氣好熱、打開天氣）一律不收
_W_WHEN = {
    "今天": ("today", ""), "今日": ("today", ""), "現在": ("today", ""), "目前": ("today", ""),
    "今晚": ("today", "night"), "今夜": ("today", "night"), "今天晚上": ("today", "night"), "今日晚上": ("today", "night"),
    "今早": ("today", "day"), "今天早上": ("today", "day"), "今天白天": ("today", "day"), "今天上午": ("today", "day"), "今天下午": ("today", "day"),
    "明天": ("tomorrow", ""), "明日": ("tomorrow", ""), "隔天": ("tomorrow", ""),
    "明晚": ("tomorrow", "night"), "明天晚上": ("tomorrow", "night"),
    "明早": ("tomorrow", "day"), "明天早上": ("tomorrow", "day"), "明天白天": ("tomorrow", "day"), "明天上午": ("tomorrow", "day"), "明天下午": ("tomorrow", "day"),
}
_W_CITY = rf"(?:{_alt(list(WEATHER_CITY_ALIASES))})"
_W_WHEN_RE = rf"(?:{_alt(list(_W_WHEN))})"
_W_LEAD = r"(?:(?:搜尋|搜索|查詢|查查|查|找找|找|看看|看|問|告訴我|跟我說|和我說|報一下|報|播報|知道|說|講)(?:一下下|一下|看看)?)?"  # 搜尋：句首的搜尋不再算要看畫面（U7）
# 主題：strong 單獨就算天氣（天氣、會下雨嗎、氣溫）；weak（幾度）一定要同時說了縣市或時間，不然太容易誤收
_W_STRONG = r"(?P<strong>天氣|會不會(?:下雨|降雨)|(?:會|有)?(?:下雨|降雨)嗎|(?:下雨|降雨)機率|氣溫|溫度)"  # 下雨一定要帶疑問（嗎、會不會、機率）：『明天會下雨』可能是敘述，不收
_W_WEAK = r"(?P<weak>幾度|多少度)"
_W_TAIL = r"(?:預報|預測|狀況|情況|資訊|如何|怎麼樣|怎樣|嗎|多少|多高|是多少|有多高|幾度)?"
_WEATHER_RE = re.compile(
    rf"^(?P<lead>{_W_LEAD})(?P<c1>{_W_CITY})?(?P<w1>{_W_WHEN_RE})?(?P<c2>{_W_CITY})?(?:的)?(?:{_W_STRONG}|{_W_WEAK})(?P<w2>{_W_WHEN_RE})?{_W_TAIL}$")
# 句首語氣詞（C4，計畫 docs/plans/completed/2026-11-24-weather-city-and-answer-timeout.md §3.5）：只給天氣規則用，不動 canonicalize_clause。
# 「嗯、欸」canonicalize 已經去掉，這裡補上不在填充詞裡的「那、好、對了」
_W_INTERJ_RE = re.compile(r"^(?:那麼|好那|那|好|嗯|欸|對了)(?P<help>幫我)?")

# 居住地（C1、C2、C3、C5，同計畫 §3.2～§3.4）：只收「（我／我家／我們家）（現在）住／住在／在 縣市（語尾）」，比對原句（canonicalize 會把「你住台北嗎」的「你」吃掉）
_HOME_SUBJECT = r"(?:我們家|我家|我)"
_HOME_VERB = r"(?:住在|住|在)"
_HOME_TAIL = r"(?:啦|喔|哦|啊|呀|吧|耶|欸|囉)?"
_HOME_RE = re.compile(rf"^{_HOME_SUBJECT}(?:現在)?{_HOME_VERB}(?P<city>{_W_CITY})")
_HOME_BAD_RE = re.compile(r"不|沒|以前|之前|曾|嗎|？|\?")  # 否定、過去、提問：不是在說現在住哪（守門之外再自己擋一次）
_CITY_REPLY_RE = re.compile(rf"^(?:{_HOME_SUBJECT})?(?:現在)?(?:{_HOME_VERB}|是)?(?P<city>{_W_CITY}){_HOME_TAIL}$")


# ---- 會變的事實（計畫 U12）：人物、時事、比分、營業時間、價格。不憑記憶回答，一律查證 ----
# 「X 是誰」的 X 不能是代名詞或指示詞（你是誰、他是誰、這首歌是誰唱的）；價格、比分前面也不能是指示詞（這個多少錢指畫面上的東西）
_SUBJECT_BAD_RE = re.compile(r"^(?:你|妳|您|我|他|她|它|祂|牠|這|那|誰)")
_PERSON_RE = re.compile(r"^(?P<x>.+?)(?:到底)?是誰|^誰是(?P<y>.{2,})")
_VERIFY_WORD_RE = re.compile(rf"(?:{_alt(QUERY_CUES['verify'])})")  # 前面的字（主詞）用 m.start() 取：不用 .*? 免得每個起點都回溯
# 有時間性的問句（今年的冠軍、最新的 iPhone、現在的總統）也要查證；『最近』單獨不算（你最近好嗎）
_TIMELY_RE = re.compile(rf"(?:{_alt(QUERY_CUES['timely'])})")
# 名詞片語（台積電股價、故宮開放時間）也算，但前面是操作動詞（播放新聞、打開股票）的不算
_COMMAND_LEAD_RE = re.compile(rf"^(?:{_OPEN}|{_alt(QUERY_CUES['command_lead'])})", _I)
# 要求告知的開頭：『知道周杰倫是誰嗎』『告訴我台積電股價』去掉後再判斷
_TELL_LEAD_RE = re.compile(rf"^(?:{_alt(QUERY_CUES['tell_lead'])})\s*")
_ASK_TAIL_RE = re.compile(rf"(?:{_alt(QUERY_CUES['question_end'])})+$")


def _verify_cue(s: str) -> bool:
    """s（canonicalize 之後）是不是在問會變的事實。只看字面，不判斷是不是人名（沒有 NER）"""
    t = _TELL_LEAD_RE.sub("", s, count=1)
    if not t or _COMMAND_LEAD_RE.match(t):
        return False
    m = _PERSON_RE.search(t)
    if m:
        x = (m["x"] or m["y"] or "").strip()
        if len(x) >= 2 and not _SUBJECT_BAD_RE.match(x):
            return True
    m = _VERIFY_WORD_RE.search(t)
    x = t[:m.start()].strip() if m else ""
    if m and (len(x) >= 2 or _ASK_RE.search(t)) and not _SUBJECT_BAD_RE.match(x or "這"):
        return True
    return bool(_TIMELY_RE.search(t) and _ASK_RE.search(t))


def _clean_question(s: str) -> str:
    """查證用的查詢字：去掉要求告知的開頭與句尾的嗎、呢、問號（其餘一個字都不動）"""
    return _ASK_TAIL_RE.sub("", _TELL_LEAD_RE.sub("", s.strip(), count=1)).strip()


def verify_query(raw: str, s: str) -> Optional[str]:
    """會變的事實（U12）→ 查證用的查詢字；不是（或明說要看畫面）回 None。raw＝原句，s＝canonicalize_clause(raw)。
    給 Slow Path 的安全網用：雲端只回文字、原句卻在問會變的事實時，改成查證（計畫 §4.5）"""
    if _OPEN_CUE_RE.search(raw) or not _verify_cue(s):
        return None
    req = parse_find(s)
    verb = req is not None and req.verb_class in ("find", "search")
    return _clean_question(req.query or req.target if verb else s) or None


def answer_mode_of(raw: str, s: str) -> str:
    """『open』（開網頁）或『answer』（直接回答）。raw＝原句（去頭尾空白），s＝canonicalize_clause(raw)。
    依序：明說要看畫面→open；問句或要求告知、天氣、會變的事實（U12：股價、新聞…）→answer；其餘（查周杰倫）→open。
    句首的「搜尋」不再算明說要看畫面（U7，取代 0021 第 1 條的這一項）。
    守門（否定、敘述）不在這裡，由呼叫端先擋"""
    if _OPEN_CUE_RE.search(raw):
        return "open"
    req = parse_find(s)
    asked = _clean_question(req.query or req.target) if req is not None and req.verb_class in ("find", "search") else s
    if _ASK_RE.search(asked) or _CATEGORY_RE.search(s) or _verify_cue(s):  # 『可以搜尋履歷嗎』的嗎是客氣，不是在問事情
        return "answer"
    return "open"


_SEARCH = "(?:" + _alt(["搜尋", "搜索", "查詢", "查一下", "查查", "查"]) + ")(?:一下下|一下|看看)?"  # 動詞後的語氣詞不算關鍵字
# 疑問句尾：『搜尋嗎』這種不是搜尋指令
_QUESTION_END_RE = re.compile(rf"(?:{_alt(QUERY_CUES['question_end'])})$")
_WEB_LEAD_RE = re.compile(rf"^(?:{_alt(SCOPE_WORDS['web'])})", re.IGNORECASE)
_OPEN_SEARCH_RE = re.compile(rf"^(?P<v>{_OPEN})(?:一下|個)?\s*(?P<app>.+?)\s*(?:並且|並|然後|再|且)?\s*(?:{_SEARCH})\s*(?P<q>.+)$", _I)
_SEARCH_RES = (
    re.compile(rf"^(?:上網|網路上|網上|線上)?(?:{_SEARCH})\s*(?P<q>.+)$", _I),
    re.compile(rf"^(?:用\s*)?(?:google|谷歌)\s*(?:一下|{_SEARCH})\s*(?P<q>.+)$", _I),
)


@dataclass(frozen=True)
class QueryIntent:
    """target：knowledge（世界知識）／local（本機的 App、專案、資料夾、檔案）；mode：show（開給使用者看）／answer（直接回答）。
    evidence：判斷依據（category／explicit_web／verify／question／realtime／verb，或範圍判斷的 source）。category：weather／verify。
    slots：天氣的 city／day／part；show 的 where（google＝直接開 Google、context＝依前景網站決定）與 app（要先開的瀏覽器）。
    intent：範圍判斷（domain.resolve_intent）的結果；有它就照 action_plan 的對應表執行"""
    target: str
    mode: str
    evidence: str
    query: str = ""
    category: str = ""
    slots: Dict[str, Any] = field(default_factory=dict)
    intent: Optional[Intent] = None
    confidence: str = "exact"
    note: str = ""


def _scope(s: str, catalog, candidates: bool, verbs: Tuple[str, ...], domains: Tuple[str, ...] = (),
           req: Optional[FindRequest] = None) -> Optional[QueryIntent]:
    """範圍判斷（domain.resolve_intent）。verbs＝只處理這幾類動詞；domains＝只接受這幾種範圍；req＝已經解析好的 parse_find(s)"""
    req = req or parse_find(s)
    if req is None or req.verb_class not in verbs:
        return None
    intent = resolve_intent(req, catalog, candidates)
    if intent is None or (domains and intent.domain not in domains):
        return None
    return QueryIntent("knowledge" if intent.domain == "web" else "local", "show", intent.source, intent=intent)


def _weather(raw: str, s: str) -> Optional[QueryIntent]:
    """『台北天氣』『明天會下雨嗎』『查一下台北天氣』『今天幾度』→ 天氣（city 空字串＝用預設：居住地或常問的縣市，執行時才查資料庫）。
    只讀資料、不改變狀態，是 0007（提問不走 Fast）的例外；否定、敘述仍由 Fast Path 的守門先擋。
    句首可以先有語氣詞（那幫我查明天天氣、對了明天會下雨嗎，C4），但語氣詞後面要接幫我、查／告訴我、縣市或時間（『好天氣』是感嘆，不收）。
    明說要看畫面（answer_mode＝open）、說了兩個不同縣市或時間、後天／週末（超過 36 小時）都不收，照舊走搜尋或交給 Slow Path"""
    if not (_CATEGORY_RE.search(s) or "度" in s):  # 便宜的前置檢查
        return None
    t = re.sub(r"\s+", "", s)
    mi = _W_INTERJ_RE.match(t)
    m = _WEATHER_RE.match(t[mi.end():] if mi else t)
    if m is None or (mi and not (mi["help"] or m["lead"] or m["c1"] or m["w1"])):
        return None
    cities = {WEATHER_CITY_ALIASES[c] for c in (m["c1"], m["c2"]) if c}
    whens = {_W_WHEN[w] for w in (m["w1"], m["w2"]) if w}
    if len(cities) > 1 or len(whens) > 1 or (m["weak"] and not (cities or whens)) or answer_mode_of(raw, s) != "answer":
        return None
    day, part = next(iter(whens), ("today", ""))
    return QueryIntent("knowledge", "answer", "category", category="weather",
                       slots={"city": next(iter(cities), ""), "day": day, "part": part})


def parse_city_reply(clause: str) -> Optional[str]:
    """天氣冷啟動後的回答（C1）：整句只說縣市（台北、台北啦、我住台北、在台中、我家在高雄、是台南）→ 正規化的縣市名；不是回傳 None。
    純函式；有沒有待答由 pipeline 決定（match() 看不到待答狀態）"""
    t = re.sub(r"\s+", "", clause)
    t = _W_INTERJ_RE.sub("", t, count=1) or t
    if _HOME_BAD_RE.search(t):
        return None
    m = _CITY_REPLY_RE.match(t)
    return WEATHER_CITY_ALIASES[m["city"]] if m else None


def _home_city(raw: str, whole: str = "") -> Optional[QueryIntent]:
    """『我住台北』『我家在高雄』『我在台北喔』→ 記下居住地（C2、C5）；『我住台北幫我查台北的天氣』『我住台北明天天氣如何』→ 設居住地並回答天氣（C3）。
    主詞一定要是我／我家／我們家（看原句），否定、過去、提問不收（問號在切句時就被切掉了，看整句 whole）；
    後面另說了不同縣市、或接的不是天氣問句（我住台北很多年了）都不收"""
    if "住" not in raw and "在" not in raw:  # 便宜的前置檢查（每個子句都會跑到）
        return None
    t = re.sub(r"\s+", "", raw)
    t = _W_INTERJ_RE.sub("", t, count=1) or t
    if _HOME_BAD_RE.search(t):
        return None
    m = _HOME_RE.match(t)
    if m is None or (whole and re.search(re.escape(raw) + r"\s*[？?]", whole)):
        return None
    city, rest = WEATHER_CITY_ALIASES[m["city"]], t[m.end():]
    if re.fullmatch(_HOME_TAIL, rest):
        return QueryIntent("profile", "remember", "said", category="home", slots={"city": city})
    mi = _W_INTERJ_RE.match(rest)
    rest = rest[mi.end():] if mi else rest.removeprefix("幫我")
    q = _weather(rest, rest)
    if q is None or q.slots["city"] not in ("", city):
        return None
    return QueryIntent("knowledge", "answer", "category", category="weather", slots={**q.slots, "city": city, "set_home": "said"})


def _open_search(s: str, catalog, candidates: bool) -> Optional[QueryIntent]:
    """『開 google 搜尋 X』→ 開瀏覽器 + 搜尋；『開瀏覽器查 X』→ 只搜尋，不另外開 App"""
    m = _OPEN_SEARCH_RE.match(s)
    if not m or not m["q"].strip():
        return None
    query = m["q"].strip()
    if _QUESTION_END_RE.search(query):
        return None
    if _compact(m["app"]) in ("瀏覽器", "browser"):
        return QueryIntent("knowledge", "show", "explicit_web", query, slots={"where": "google"})
    res = catalog.resolve_app(m["app"], candidates)
    if res is None or APP_KIND.get(res[0]) != "browser":
        return None
    name, conf, note = res
    return QueryIntent("knowledge", "show", "explicit_web", query, slots={"where": "google", "app": name}, confidence=conf, note=note)


class _Local:
    """同一個子句的本機範圍判斷只做一次、用到才做（resolve_intent 是分類裡最慢的一步）"""

    def __init__(self, s: str, req: Optional[FindRequest], catalog, candidates: bool):
        self.s, self.req, self.catalog, self.candidates = s, req, catalog, candidates
        self.done, self.q = False, None

    def get(self) -> Optional[QueryIntent]:
        if not self.done:
            self.done = True
            self.q = _scope(self.s, self.catalog, self.candidates, ("find", "search"), _LOCAL_DOMAINS, self.req)
        return self.q

    def search(self) -> Optional[QueryIntent]:
        """只收搜尋動詞（搜尋、查）的本機範圍"""
        return self.get() if self.req is not None and self.req.verb_class == "search" else None

    def evidence(self) -> bool:
        """『找／查／搜尋』的受詞有本機證據（副檔名、檔案、電腦裡、位置、類型、時間、App、專案、資料夾）：交給本機的規則"""
        q = self.get()
        return q is not None and q.intent.source != "default"


def _explicit(s: str, local: _Local) -> Optional[QueryIntent]:
    """明說範圍的搜尋：『上網查 X』『google 一下 X』（網路）、『搜尋 Xcode 這個 App』『搜尋 a.pdf』『在電腦裡搜尋 X』（本機）。
    比會變的事實、問句先判斷：明說優先（同 0006）"""
    for i, pattern in enumerate(_SEARCH_RES):
        m = pattern.match(s)
        if not m:
            continue
        query = m["q"].strip()
        if not query or query.startswith("看") or _QUESTION_END_RE.search(query):  # 『查看…』不是搜尋
            continue
        if i == 1 or _WEB_LEAD_RE.match(s):
            return QueryIntent("knowledge", "show", "explicit_web", query, slots={"where": "google"})
        return local.search()
    req = local.req
    if req is not None and req.verb_class == "search" and "local" in req.scope:  # 『在電腦裡搜尋 X』：句首不是搜尋動詞
        return local.search()
    return None


def _question(raw: str, s: str, local: _Local) -> Optional[QueryIntent]:
    """直接回答（knowledge／answer）：
    ① 會變的事實（U12）：周杰倫是誰、台積電股價、查一下最近的新聞、故宮幾點開門；
    ② 查／找／搜尋＋問句（U2、U3、U7）：查一下 Python 怎麼安裝、找一下周杰倫是誰、搜尋周杰倫是誰。
    明說要看畫面（瀏覽器、網站、在 X 搜尋）的不收；有本機證據的交給本機規則"""
    if _OPEN_CUE_RE.search(raw):
        return None
    req = local.req
    verb = req is not None and req.verb_class in ("find", "search")
    if _verify_cue(s):
        q = QueryIntent("knowledge", "answer", "verify", _clean_question(req.query or req.target if verb else s), category="verify")
    elif verb and _ASK_RE.search(query := _clean_question(req.query or req.target)):
        q = QueryIntent("knowledge", "answer", "question", query)
    else:
        return None
    if verb and (req.scope or local.evidence()):  # 範圍判斷較慢，確定是查證或問句才做
        return None
    return q


def _search(s: str, either: bool = True) -> Optional[QueryIntent]:
    """沒說範圍、也不是問句的搜尋（搜尋履歷、查周杰倫）：即時資訊直接 Google；其餘聯合搜尋（either，U1、U5），
    執行時前景停在詞庫網站（FB）照舊站內搜尋。either=False（同一句明說要看畫面）→ 看前景開網頁"""
    m = _SEARCH_RES[0].match(s)
    if not m:
        return None
    query = m["q"].strip()
    if not query or query.startswith("看") or _QUESTION_END_RE.search(query):  # 『查看…』『搜尋嗎』不是搜尋
        return None
    if _REALTIME_RE.search(query):
        return QueryIntent("knowledge", "show", "realtime", query, slots={"where": "google"})
    return QueryIntent("either" if either else "knowledge", "show", "verb", query, slots={"where": "context"})


_NOT_FILE = frozenset(QUERY_CUES["find_not_file"])
_NOT_FILE_ACTION_RE = re.compile(_alt(QUERY_CUES["find_not_file_action"]))


def _not_a_file(query: str) -> bool:
    """『找』的受詞不是檔案名稱：整段就是人、工作、對象、朋友、時間、機會，或帶著聊天、出去玩這類動作（『找工作報告』不是）"""
    return query in _NOT_FILE or bool(_NOT_FILE_ACTION_RE.search(query))


def _find(s: str, catalog, candidates: bool) -> Optional[QueryIntent]:
    """『找 X』：範圍判斷（本機優先）。檔案而且沒有任何本機證據（找周杰倫、找 python 教學）→ 聯合搜尋（either，U6）；
    『我的…』、副檔名（找 node.js）算本機證據（我的履歷是自己的檔案）"""
    q = _scope(s, catalog, candidates, ("find",))
    if q is not None and q.intent.domain == "file" and q.intent.source == "default" and _not_a_file(q.intent.query):
        return None  # 『我想找人聊天』『找個時間出去玩』『我想找工作』：找的是人、時間、機會，不是檔案
    if (q is None or q.intent.domain != "file" or q.intent.source != "default" or q.intent.query.startswith("我的")
            or any(q.intent.slots.get(k) for k in ("filename", "kinds", "since", "location"))):
        return q
    return QueryIntent("either", "show", "default", q.intent.query, intent=q.intent)


def classify_query(s: str, catalog, *, raw: str = "", whole: str = "", candidates: bool = False,
                   stage: str = "lead", answer: bool = True) -> Optional[QueryIntent]:
    """s＝canonicalize_clause 之後的子句，raw＝原句（天氣要看原句有沒有明說要看畫面；預設同 s），
    whole＝整句（多個子句時，其他子句明說要看畫面也算，例如『開 Safari，搜尋台北天氣』）。判斷不出是查詢回傳 None。
    stage＝lead：句首就看得出是查詢的說法（天氣、開瀏覽器搜尋、搜尋／查），在 Fast Path 的問句守門之前判斷（關鍵字裡的疑問詞是搜尋內容）；
    stage＝find：『找 X』，排在其他指令規則之後（沒有更具體的指令才當成找東西），本機優先。
    answer=False：跳過直接回答（_question），等於加入 U2、U3、U7、U12 之前的路線（沒有雲端時用）"""
    if stage == "find":
        return _find(s, catalog, candidates)
    raw = raw or s
    home = _home_city(raw, whole)  # 其他子句明說要看畫面也照收：『我住台北』與要不要開網頁無關
    if home is not None:
        return home
    local = _Local(s, parse_find(s), catalog, candidates)
    if whole and _OPEN_CUE_RE.search(whole):  # 同一句的其他子句明說要看畫面：這個子句也是要開網頁，不直接回答
        return _open_search(s, catalog, candidates) or _explicit(s, local) or _search(s, either=False)
    return (_weather(raw, s) or _open_search(s, catalog, candidates) or _explicit(s, local)
            or (_question(raw, s, local) if answer else None) or _search(s))


# ---- 前景 Chat＋背景 Agent（計畫 docs/plans/active/v1_0_chat_agent.md §2.1、§2.2）。純比對，「有沒有任務在跑」由 pipeline 判斷 ----
# 動作詞：本機只選 chat_reply 時，句子有這些詞才同時啟動背景 Agent。不收單一個「開」「關」「查」（「開心」「沒關係」會誤中）
_ACTION_CUE_RE = re.compile(_alt(QUERY_CUES["action_cue"]))
_TASK_STATUS = frozenset(QUERY_CUES["task_status"])
_TASK_CANCEL = frozenset(QUERY_CUES["task_cancel"])
_TASK_TAIL_RE = re.compile(r"(?:啦|喔|哦|吧|啊|呀|耶|欸|囉|[\s，,。.！!？?～~])+$")


def has_action_cue(text: str) -> bool:
    return bool(_ACTION_CUE_RE.search(text))


# 查與開（計畫 §3.2，使用者 2026-12-11 定，只用在 Agent）：句子明說要開（瀏覽器、網頁、給我看…，或打開、點開、開來看…）才開網頁，否則背景查
_EXPLICIT_OPEN_RE = re.compile(_alt(QUERY_CUES["explicit_open"]), re.IGNORECASE)


def explicit_open(text: str) -> bool:
    """明說要開（背景 Agent 的查與開）：只認動詞（打開、開啟、點開、開來看、給我看、顯示…；使用者 2026-12-11 定）。
    網頁、網站、瀏覽器這類名詞單獨出現不算（糾正句「沒有我說的是這網頁」不是要開）；不收單一個「開」（「開心」）"""
    return bool(_EXPLICIT_OPEN_RE.search(text))


# Chat 的台詞有沒有提議要動手（計畫 2026-12-15-chat-agent-handoff §3.3）：「我想／我來／讓我／要不要我／我幫你／我去…」後面幾個字內接動作詞。
# 只是省錢的前置篩選（通過才多一次 Agent 第二關），真正要不要排步驟由 Agent 判斷；「不幫你」「沒幫你」不算
_PROPOSAL_RE = re.compile(r"(?<![不沒別])(?:" + _alt(QUERY_CUES["proposal_lead"]) + r")[^，,。！!？?]{0,6}?(?:" + _alt(QUERY_CUES["proposal_action"]) + ")")


def proposal_cue(text: str) -> bool:
    return bool(_PROPOSAL_RE.search(text))


def task_intent(text: str) -> Optional[str]:
    """整句（去掉句尾語氣詞與標點）是任務查詢 → "status"、取消 → "cancel"，其餘 None"""
    s = _TASK_TAIL_RE.sub("", text.strip())
    return "status" if s in _TASK_STATUS else "cancel" if s in _TASK_CANCEL else None
