"""文本斷句器與快速軌道（Fast Path）。"""
import re
from typing import Any, Dict, List, Optional, Tuple

from mac_ai.config import KEEP_AWAKE_DEFAULT_MINUTES
from mac_ai.router.intent import catalog as catalog_mod
from mac_ai.router.macos import context
from mac_ai.router.intent.action_plan import plan_actions
from mac_ai.router.intent.domain import Intent, parse_find, resolve_intent, starts_with_find_verb
from mac_ai.router.text.lexicon import (
    APP_KIND, LEXICON, QUERY_CUES, _FILLERS, _LONG_VERB, _OPEN, _QUIT, _VERB, _alt, _compact, resolve_project,
)
from mac_ai.router.text.normalize import zh_to_int
from mac_ai.router.intent.query_intent import QueryIntent, answer_mode_of, classify_query


_PREFIX_RE = re.compile(rf"^(?:{_alt(_FILLERS.get('prefix', []))})\s*") if _FILLERS.get("prefix") else None
_SUFFIX_RE = re.compile(rf"\s*(?:{_alt(_FILLERS.get('suffix', []))})$") if _FILLERS.get("suffix") else None
# 句首的應聲（好、那、OK、對）只在後面接客氣的請求詞（幫我、麻煩、請、可以）時才當填充詞：『好幫我開 Safari』去掉，『好暗喔』『那邊』不動
_ACK_RE = (re.compile(rf"^(?:(?:{_alt(_FILLERS['lead_ack'])})\s*)+(?=(?:{_alt(_FILLERS['lead_next'])}))", re.IGNORECASE)
           if _FILLERS.get("lead_ack") and _FILLERS.get("lead_next") else None)
_ACTION_WORDS_RE = re.compile(rf"{_VERB}|搜尋|搜索|查|調|切換|鎖|辨識|看|念")
_BA_RE = re.compile(rf"^把\s*(?P<x>.+?)\s*(?P<v>{_VERB})$")
_TOPIC_RE = re.compile(rf"^(?P<x>.+?)\s*(?P<v>{_LONG_VERB})$")
_OPEN_UP_RE = re.compile(r"^(?:把\s*(?P<a>.+?)\s*開起來|叫\s*(?P<b>.+?)\s*出來)$")  # 『把 X 開起來』『叫 X 出來』＝打開 X

# 安全守門：否定、敘述、提問一律不走 Fast（交給 LLM）
# 『不鎖螢幕』『沒開』：只有『不／沒』也算，要直接接動作動詞。依開頭字分組寫，正則才能先跳過不可能的位置（熱路徑，實測快 5 倍）
_NEG_RE = re.compile(rf"不(?:要|用|必|想|能|可以|行|需要|(?:再|先|去)?(?:{_ACTION_WORDS_RE.pattern}))"
                     rf"|沒(?:有|(?:再|先|去)?(?:{_ACTION_WORDS_RE.pattern}))|別|勿|甭|先不")
_NEG_WHOLE = frozenset({"免", "免了", "免啦"})  # 整句才算
# 假觸發詞：含否定字但沒有否定意思（NegEx 的 pseudo-trigger）。先換成分隔符再找否定詞。
# 照舊擋：『要不要』『能不能』這類問法、『別人說要開…』（轉述別人）、『別忘了存檔』（提醒，不確定是不是要助理動手）
_PSEUDO_NEG_RE = re.compile(r"別的|特別|區別|分別|告別|有沒有|沒關係")
_NARR_RE = re.compile(rf"昨天|前天|剛剛|剛才|之前|已經|以前|上次|曾經|本來|原本|(?:{_VERB})了")
_QUESTION_RE = re.compile(_alt(QUERY_CUES["question"]))
_POLITE_RE = re.compile(r"^(?:能不能|可不可以|可以|能)\s*(?P<x>(?:幫我|幫忙|麻煩|請|把).+?)\s*嗎$")  # 一定要明說在請助理做事（幫我、把…）：『可以打開 Chrome 嗎』『可以存檔嗎』仍當問句

# 點歌句型（詞庫 music；規則見 docs/plans/completed/2026-11-21-music-play.md §4.1）：只比對原句，不碰 IO
_MUSIC = LEXICON["music"]
_M_PREFIX = rf"(?:(?:{_alt(_MUSIC['prefix'])})\s*)*"
_M_QTY = _alt(_MUSIC["quantity"])
_MUSIC_RES = (
    ("listen", re.compile(rf"^{_M_PREFIX}我?\s*(?:{_alt(_MUSIC['listen'])})\s*(?P<x>.*)$")),
    ("play", re.compile(rf"^{_M_PREFIX}(?:{_alt(_MUSIC['play'])})\s*(?P<x>.+)$")),
    ("pick", re.compile(rf"^{_M_PREFIX}(?:{_alt(_MUSIC['put'] + _MUSIC['bring'])})(?:{_M_QTY})\s*(?P<x>.*)$")),
    ("pick", re.compile(rf"^{_M_PREFIX}(?:{_alt(_MUSIC['put'])})\s*(?P<x>{_alt(_MUSIC['generic'])})$")),  # 『放音樂』
    ("tail", re.compile(rf"^(?P<x>.+?)的歌來(?:{_M_QTY})$")),  # 『五月天的歌來一首』
    ("bare", re.compile(r"^聽(?P<x>.+)的歌$")),  # 單獨的『聽 X』不收，一定要『聽 X 的歌』
)
_MUSIC_CONTROL = tuple(_MUSIC["play_control"])
_MUSIC_INNER_RE = re.compile(_alt(_MUSIC["inner_command"]))  # 歌名裡出現另一個指令（『我想聽音樂幫我開 Spotify』）：不收，整句交給分流
_MUSIC_GENERIC = frozenset(_MUSIC["generic"])
_MUSIC_LEAD_RE = re.compile(rf"^(?:{_alt(_MUSIC['lead_clean'])})")
_MUSIC_TAIL_RE = re.compile(rf"(?:{_alt(_MUSIC['tail_clean'])})$")
_MUSIC_PENDING = frozenset(["", *_MUSIC["quantity"]])
_MUSIC_REJECT_TAIL = tuple(_MUSIC["reject_tail"])  # 『放首歌給你聽』：歌名是殘渣，不是點歌


def _music_split(text: str) -> Optional[Tuple[str, str]]:
    for kind, pattern in _MUSIC_RES:
        m = pattern.match(text)
        if m:
            return kind, m["x"].strip()
    return None


def music_pending(text: str) -> bool:
    """點歌動詞後面還沒說出歌名（『我想聽』『來一首』『放首』『我想聽一首』）：給完整度判斷用，不等於命中點歌規則"""
    parts = _music_split(text.strip())
    return parts is not None and parts[0] in ("listen", "pick") and parts[1] in _MUSIC_PENDING


# 常用功能說法前後的程度詞（『再往下滑』『多往下滑』『往下滑一點』）：拿掉後整句仍要等於詞庫說法才算
_DEGREE_PREFIX_RE = re.compile(r"^(?:再多|再|多|繼續|稍微)")
_DEGREE_SUFFIX_RE = re.compile(r"(?:多一點|多一些|一點點|一點|一些)$")


def _narrative_exempt(s: str) -> bool:
    """『找昨天下載的 PDF』的『昨天』是檔案的時間條件，不是敘述過去：句首是『找』、沒有『了』、
    敘述詞只有『昨天』才放行（『我昨天找過了』不會）"""
    return starts_with_find_verb(s) and "了" not in s and all(m.group(0) == "昨天" for m in _NARR_RE.finditer(s))


def _negated(s: str) -> bool:
    return s in _NEG_WHOLE or (bool(_NEG_RE.search(s)) and bool(_NEG_RE.search(_PSEUDO_NEG_RE.sub("｜", s))))


def negation_blocked(s: str) -> bool:
    """安全守門（否定、敘述）：Fast Path、match_local、slow_path 的 intent_guard 與看畫面補救共用這一個判斷。s 是 canonicalize 過的子句"""
    if s in _NEG_WHOLE or (_NEG_RE.search(s) and _NEG_RE.search(_PSEUDO_NEG_RE.sub("｜", s))):  # 與 _negated 相同；熱路徑不多一層呼叫
        return True
    return bool(_NARR_RE.search(s)) and not _narrative_exempt(s)


# 用時間詞指稱對象的請求：『把剛剛關掉的 Safari 打開』『打開剛剛關掉的那個』。時間詞只在『…的』修飾的對象裡、沒有否定詞、
# 句尾沒有『了』。守門照舊擋（不走 Fast、不給本機模型），slow_path 有雲端時交給背景 Agent（計畫 2026-12-12-negation-scope 改動 5）
_REF_TIME_RE = re.compile(r"剛剛|剛才|之前|上次|昨天|前天")
_REFERENCE_RE = re.compile(rf"^(?:幫我|請|麻煩)?\s*(?:把\s*(?P<a>.+?的.+?)\s*(?:{_VERB})|(?:{_VERB})\s*(?P<b>.+?的.+))$")


def time_reference(s: str) -> bool:
    m = _REFERENCE_RE.match(s)
    if m is None or _negated(s) or s.endswith("了"):
        return False
    ref = m["a"] or m["b"]
    rest = s.replace(ref, "｜", 1)
    return bool(_REF_TIME_RE.search(ref[:ref.rindex("的")])) and not _NARR_RE.search(rest)


# 否定範圍：『我不想再看了把 Safari 關掉』在『了』之後切開，前半句的否定不管到後半句的請求。只認『了＋請求詞』，
# 而且前半句本身要被守門擋下；『不要把 Safari 關掉』『不要幫我關掉』中間沒有『了』，整句照舊擋
_SCOPE_END_RE = re.compile(r"^(?P<l>.+?了)\s*(?P<r>(?:把|幫我|幫忙|請|給我).+)$")


def _split_scope(clause: str) -> List[str]:
    m = _SCOPE_END_RE.match(clause)
    if m is None or not negation_blocked(canonicalize_clause(m["l"])):
        return [clause]
    return [m["l"], *_split_scope(m["r"])]


def canonicalize_clause(clause: str) -> str:
    """只給 Fast Path 用：去疊用的前綴填充詞與語尾助詞，並把『把 X 打開』『X 打開』『把 X 開起來』『叫 X 出來』改寫成『打開 X』。
    送給 LLM 的仍是原句（填充詞要留給 LLM 判斷語氣）"""
    s = clause.strip()
    while True:
        t = s
        if _PREFIX_RE:
            t = _PREFIX_RE.sub("", t, count=1).strip()
        if _ACK_RE:
            t = _ACK_RE.sub("", t, count=1).strip()
        if _SUFFIX_RE:
            t = _SUFFIX_RE.sub("", t, count=1).strip()
        if t == s:
            break
        s = t
    m = _OPEN_UP_RE.match(s)
    if m:
        x = m["a"] or m["b"]
        if not _ACTION_WORDS_RE.search(x):
            return f"打開{x}"
    for pattern in (_BA_RE, _TOPIC_RE):
        m = pattern.match(s)
        if m and not _ACTION_WORDS_RE.search(m["x"]):
            return f"{m['v']}{m['x']}"
    return s


def answer_mode(utterance: str) -> str:
    """『open』（開網頁）或『answer』（直接回答），規則在 query_intent.answer_mode_of。守門（否定、敘述）不在這裡，由呼叫端先擋"""
    raw = utterance.strip()
    return answer_mode_of(raw, canonicalize_clause(raw))



class Match:
    """Fast Path 比對結果：只有資料（要依序呼叫哪些工具），執行在 pipeline。比對與執行分開，路由器才能依說話順序決定何時執行"""

    def __init__(self, actions: List[Tuple[str, dict]], confidence: str = "exact", note: str = "",
                 intent: Optional[Intent] = None, query: Optional[QueryIntent] = None):
        self.actions = actions
        self.confidence = confidence  # exact／fuzzy／candidate
        self.note = note
        self.intent = intent  # 範圍判斷的結果（找／搜尋／打開走這條路時才有），給 step["intent"] 追查用
        self.query = query  # 查詢分類（查／找／搜尋走這條路時才有）：執行成功後記常搜名詞（pipeline）


def _route_query(q: QueryIntent) -> Match:
    """查詢分類 → 動作（計畫 docs/plans/completed/2026-11-23-query-routing.md §4.2 的對應表）"""
    if q.target == "either":  # 沒說範圍的找／搜尋：本機與網路並行（§4.3）
        return Match([("federated_search", {"query": q.query})], note="聯合搜尋", intent=q.intent, query=q)
    if q.intent is not None:
        return Match(plan_actions(q.intent), q.intent.confidence, q.intent.note, q.intent, query=q)
    if q.category == "weather":
        return Match([("get_weather", dict(q.slots))])
    if q.category == "home":  # 「我住 X」：背景記下居住地，同一步接著聊天（計畫 docs/plans/completed/2026-11-24-weather-city-and-answer-timeout.md §3.3）
        return Match([("remember_home", dict(q.slots))], note="記下居住地")
    if q.mode == "answer":  # 會變的事實、查／找＋問句：查證後回答；金鑰不齊時怎麼退回由 web_answer 在執行時決定（U13）
        return Match([("web_answer", {"query": q.query})], note=f"直接回答（{q.evidence}）")
    search = ("web_search_or_open_url" if q.slots["where"] == "google" else "context_search", {"query": q.query})
    if q.slots.get("app"):
        return Match([("control_mac_app", {"app_name": q.slots["app"], "action": "open"}), search], q.confidence, q.note, query=q)
    return Match([search], query=q)


_TAB = r"(?:分頁|標籤頁|標籤|頁籤)"
_THIS_TAB = r"(?:這個|目前的?|現在的?|當前的?)?"
_DARK = "(?:深色|暗黑|夜間|暗色|黑暗)"
# 防止睡眠的時長（『兩小時』『一個半小時』『半小時』『30 分鐘』『十個鐘頭』），沒說就用預設
_AWAKE_DUR = r"(?:\s*(?:\d+|[一二兩三四五六七八九十]+)?\s*(?:個)?半?\s*(?:小時|鐘頭|分鐘))?"
_AWAKE_DUR_RE = re.compile(r"(\d+|[一二兩三四五六七八九十]+)?\s*(?:個)?(半)?\s*(小時|鐘頭|分鐘)$")


def _awake_minutes(s: str) -> int:
    """句尾的時長 → 分鐘；沒說或說不出數字用 KEEP_AWAKE_DEFAULT_MINUTES（上限由 keep_awake 處理）"""
    m = _AWAKE_DUR_RE.search(s)
    if m is None:
        return KEEP_AWAKE_DEFAULT_MINUTES
    n = (int(m[1]) if m[1].isdigit() else zh_to_int(m[1])) if m[1] else 0
    if m[3] == "分鐘":
        return n or KEEP_AWAKE_DEFAULT_MINUTES
    minutes = (n or 0) * 60 + (30 if m[2] else 0)
    return minutes or KEEP_AWAKE_DEFAULT_MINUTES
_DARK_MODE = rf"(?:{_DARK}模式|(?:暗色|黑色)主題|(?i:dark)\s*mode)"
_LIGHT = "(?:淺色|亮色|日間)"
_VOL_SET = r"(?:調到|調成|調整到|調整為|設為|設定為|設成|設定成|開到|降到|升到|改成|改為|到|成|為)?"
_GIVE = r"(?:給我)?"  # 『音量給我調到最大』
_I = re.IGNORECASE


_SNAP = r"(?:螢幕|畫面)?(?:截圖|截屏|截個圖|截張圖|截一張圖|截一下圖|擷取畫面|截取畫面|截(?:一下)?(?:這張|這個|目前的?|現在的?)(?:圖片|圖|畫面|螢幕))"
_LOOK = r"(?:並且|並|然後|再|後)?(?:看看|看|說明|解讀|分析|辨識|辨認|描述|讀|念)?"
_THING = r"(?:這張|這個|這幅|目前的?|現在的?)?(?:圖片|圖|畫面|螢幕|內容)"
_WHAT = r"(?:上)?(?:在)?(?:說|寫|講|有|顯示|是)(?:了)?什麼"


class FastPathMatcher:
    # --- 讀畫面（含『什麼』問句，所以在問句守門之前判斷）---
    _read_screen_re = (
        re.compile(r"^(?:辨識|辨認|識別|解讀|分析|看看|看|讀|念|瞄)(?:一下)?(?:目前的?|現在的?|這個?)?(?:(?:頁面|網頁|畫面|頁|螢幕)(?:上)?(?:的)?(?:內容)?|內容)$"),
        re.compile(r"^(?:這個?)?(?:頁面|網頁|畫面|頁)(?:上)?(?:在)?(?:寫|說|講|有|顯示)(?:了)?(?:什麼|啥)$"),
        re.compile(r"^(?:螢幕|畫面|(?i:screen)\s*)上(?:寫|說|講|有|顯示)(?:了)?(?:什麼|啥)$"),
        # 『看看畫面上寫什麼』『看一下這個網頁在寫什麼』：動詞＋頁面／畫面＋什麼問句
        re.compile(r"^(?:看看|看一下|看|讀|念|辨識|解讀|瞄)(?:一下)?(?:目前的?|現在的?|這個?)?(?:頁面|網頁|畫面|螢幕|頁|(?i:screen))\s*(?:上)?(?:在)?(?:寫|說|講|有|顯示)(?:了)?(?:什麼|啥)$"),
        # 『看一下這畫面是什麼』：『是什麼』一定要有看的動詞和『這個／目前的』（『網頁是什麼』『看看網頁是什麼』是在問網頁的定義）
        re.compile(r"^(?:看看|看一下|看|讀|念|辨識|解讀|瞄)(?:一下)?(?:目前的?|現在的?|這個?)(?:頁面|網頁|畫面|螢幕|頁|(?i:screen))\s*是(?:在)?(?:寫|說|講|顯示)?(?:了)?(?:什麼|啥)$"),
        # 截圖：『截圖』『截個圖看看』『截圖看這張圖片在說什麼』『截這張圖』
        re.compile(rf"^{_SNAP}{_LOOK}(?:{_THING}(?:{_WHAT})?)?$"),
        # 『看這張圖片』『這張圖在說什麼』
        re.compile(rf"^(?:看看|看|讀|念|辨識|分析|解讀|說明)(?:一下)?(?:這張|這個|這幅)(?:圖片|圖)(?:{_WHAT})?$"),
        re.compile(rf"^(?:這張|這個|這幅)(?:圖片|圖){_WHAT}$"),
    )
    # --- 其餘規則 ---
    _project_re = re.compile(rf"^(?:(?:用|使用|在)\s*(?P<ed>.+?)\s*)?(?:{_OPEN})(?:一下|個)?\s*(?P<proj>.+?)\s*(?:的)?(?:專案|項目|project)$", _I)
    _vol_level_re = re.compile(rf"^(?:把)?(?:系統)?(?:音量|聲音)\s*{_GIVE}\s*{_VOL_SET}\s*(?P<n>\d{{1,3}})\s*(?:%|趴|度)?$")
    _vol_word_re = re.compile(rf"^(?:把)?(?:系統)?(?:音量|聲音)\s*{_GIVE}\s*{_VOL_SET}\s*(?P<w>最大|最小|最高|最低|一半)$")
    # 相對音量：『大聲一點』『再小聲一點』『調大聲一點』『音量大一點』『把音量調小一點』。一定要有『一點／一些／點』：『大聲說話』『小聲點說』『聲音好大』都不收
    _vol_step_res = (
        re.compile(r"^(?:再|稍微)?(?:調|弄)?(?P<d>大|小)聲(?:一點|一些|點)$"),
        re.compile(r"^(?:把)?(?:系統)?(?:音量|聲音)(?:再|稍微)?(?:調|弄)?(?P<d>大|小)(?:聲)?(?:一點|一些|點)$"),
    )
    _mute_re = re.compile(r"^(?:(?:把喇叭)?靜音|(?:關掉|關閉|關)(?:系統)?(?:聲音|音量|喇叭))$")
    _unmute_re = re.compile(r"^(?:取消靜音|解除靜音|(?:打開|開啟|開)(?:系統)?(?:聲音|音量))$")
    _bright_re = re.compile(
        r"^(?:把)?(?P<subj>(?:螢幕|屏幕|畫面)?(?:的)?(?:亮度)?)\s*(?:稍微|再)?(?P<verb>調整|調|弄|開|變|設定|設)?(?:得|到|成)?(?P<most>最)?(?P<d>暗|亮|低|高)\s*(?P<rest>.*)$"
    )
    _bright_full_re = re.compile(r"^(?:把)?(?:(?:螢幕|屏幕|畫面)(?:的)?)?亮度拉滿$")
    _dark_on_re = re.compile(rf"^(?:打開|開啟|開|啟用|用|切換到|切換成|切到|切成|換成|改成|轉成)(?:一下)?\s*{_DARK_MODE}$")
    _dark_off_re = re.compile(rf"^(?:(?:關掉|關閉|關|停用|取消|退出)(?:一下)?\s*{_DARK_MODE}|(?:切換到|切換成|切到|切成|換成|改成|轉成)(?:一下)?{_LIGHT}模式|(?:打開|開啟|開|啟用){_LIGHT}模式)$")
    _dark_toggle_re = re.compile(rf"^切換\s*{_DARK_MODE}$")
    _lock_res = (
        re.compile(r"^(?:鎖定|鎖|lock)\s*(?:一下)?\s*(?:電腦)?(?:螢幕|屏幕|畫面|電腦|屏)$", _I),
        re.compile(r"^(?:把)?(?:電腦)?(?:螢幕|電腦)(?:先)?(?:幫我)?(?:鎖定|鎖起來|鎖住|鎖上|lock)(?:一下)?$", _I),
    )
    _tab_new_re = re.compile(rf"^(?:再)?(?:{_OPEN}|新增|新建|建立|增加)(?:一下|一個|個|一張)?\s*(?:新的?|空白)?{_TAB}$|^新的?{_TAB}$")
    _tab_close_re = re.compile(rf"^(?:{_QUIT})(?:一下)?\s*{_THIS_TAB}{_TAB}$")
    _tab_reload_re = re.compile(rf"^(?:重新整理|重新載入|重新讀取|重整|刷新)(?:一下)?{_THIS_TAB}(?:{_TAB}|頁面|網頁|頁)?$")
    _tab_next_re = re.compile(rf"^(?:(?:切換|跳|切|換)(?:到|去)?)?(?:下一個|下個|下一張|後一個|右邊的?){_TAB}$")
    _tab_prev_re = re.compile(rf"^(?:(?:切換|跳|切|換)(?:到|去)?)?(?:上一個|上個|上一張|前一個|左邊的?){_TAB}$")
    _app_re = re.compile(rf"^(?P<v>{_VERB})(?:一下|個|一個)?\s*(?:那個|這個)?\s*(?P<app>.+)$", _I)
    # 開已知網站：『打開 YouTube』『上 YouTube』『開瀏覽器看 YouTube』『去油管』『開 GitHub 首頁』。整句只能是「動詞（＋瀏覽器）＋網站名稱（＋網站）」，
    # 名稱必須整段等於詞庫 sites 的名稱或別名；多的受詞（『去 YouTube 看影片』）不收，交給 LLM（再由 slow_path.site_open_home 放行）
    _site_re = re.compile(
        rf"^(?:{_OPEN}|上|去|前往|進入|連到|連上)(?:一下|個)?\s*(?:瀏覽器\s*(?:看|上|去|到|開|打開)?\s*)?(?P<site>.+?)\s*(?P<w>的?(?:網站|網頁|官網|首頁))?$", _I)
    # 選擇多筆結果：『第二個』『打開第三個』『在 Finder 顯示第一個』『最後一個』（一定要有序號，不會和『下一個分頁』混淆）
    _pick_re = re.compile(
        rf"^(?:(?P<open>{_OPEN})|(?P<reveal>顯示|在\s*Finder\s*(?:中)?\s*(?:顯示|打開)))?(?:就是)?"
        r"(?:第(?P<n>[一二三四五1-5])(?:個|項|筆)?|(?P<last>最後(?:一)?(?:個|項|筆)))$", _I)
    _PICK_N = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}
    # 否定即指令：說的是『不要現在這個狀態』。『不要打開深色模式』『不要鎖定螢幕』是真否定，不在這裡（交給守門）
    _neg_unmute_re = re.compile(r"^(?:不要|別)(?:再)?靜音了$")  # 要有『了』：『不要靜音』可能是真否定（別幫我靜音）
    _neg_bright_re = re.compile(r"^(?:把)?(?:螢幕|畫面)?(?:不要|別)(?:那麼|這麼)(?P<d>亮|暗)(?:了)?$")
    _neg_dark_re = re.compile(rf"^(?:我)?(?:不要|不想要?|別)(?:再)?(?:用)?{_DARK}模式(?:了)?$")
    # 防止睡眠（計畫 2026-12-11-v1-live-fixes §2.5）：整句錨定的窄句型，誤觸發案例見計畫表格與 test_route_keep_awake。
    # 「睡著／睡覺」一定要有主詞（電腦／mac／螢幕）：『不要睡覺』可能是在跟人說話；結尾有『了』的不收（可能是抱怨）。
    # 結束要有主詞（我／電腦／mac）：canonicalize 會吃掉句首的『可以』，『可以睡了』只剩『睡了』，太模糊
    _neg_sleep_re = re.compile(
        rf"^(?:先)?(?:不要|別)(?:讓)?(?:\s*(?:電腦|mac|螢幕)\s*(?:先)?(?:睡著|睡眠|睡覺|休眠|進入睡眠|自動睡眠)|(?:休眠|進入睡眠|自動睡眠|睡眠)){_AWAKE_DUR}$", _I)
    _keep_awake_re = re.compile(rf"^(?:讓)?\s*(?:電腦|mac)?\s*保持(?:清醒|不睡){_AWAKE_DUR}$|^防止\s*(?:電腦|mac)?\s*睡眠{_AWAKE_DUR}$", _I)
    _allow_sleep_re = re.compile(r"^(?:(?:我|電腦|mac)\s*可以睡(?:了|覺了)|恢復(?:自動)?睡眠|取消防止睡眠|不用(?:再)?保持清醒了)$", _I)
    # 只說『睡』要有主詞電腦／mac（『不要睡』可能是在跟人說話）；『了』結尾不收（計畫 2026-12-12-negation-scope Q2）
    _neg_doze_re = re.compile(rf"^(?:電腦|mac)\s*(?:先)?(?:不要|別)(?:先)?睡{_AWAKE_DUR}$", _I)
    _neg_volume_re = re.compile(r"^(?:把)?(?:聲音|音量)(?:不要|別)(?:那麼|這麼)(?P<d>大|小|吵)(?:聲)?(?:了)?$")  # 一定要有主詞

    # 點歌回饋（整句完全相同才收）：換一首／不是這首、我喜歡這首、不要再放這首（含否定詞，在 _r_negated_command 比對）、我最常聽什麼
    _music_replace_re = re.compile(r"^(?:換一首|不是這首)歌?$")
    _music_like_re = re.compile(r"^我喜歡這首歌?$")
    _neg_music_dislike_re = re.compile(r"^(?:不要再放|別再放)這首歌?$")
    _music_top_re = re.compile(r"^我最常聽(?:什麼歌?|誰)$")

    # 否定即指令（_r_negated_command）：依序比對，第一個命中的決定動作
    _NEG_COMMANDS = (
        (_neg_unmute_re, lambda m, s: [("set_system_volume", {"mute": False})]),
        (_neg_bright_re, lambda m, s: [("adjust_screen_brightness", {"direction": "down" if m["d"] == "亮" else "up", "steps": 3})]),
        (_neg_volume_re, lambda m, s: [("volume_step", {"direction": "up" if m["d"] == "小" else "down"})]),
        (_neg_dark_re, lambda m, s: [("system_power_action", {"action": "dark_mode_off"})]),
        (_neg_music_dislike_re, lambda m, s: [("music_feedback", {"kind": "dislike"})]),
        (_neg_sleep_re, lambda m, s: [("keep_awake", {"minutes": _awake_minutes(s)})]),
        (_neg_doze_re, lambda m, s: [("keep_awake", {"minutes": _awake_minutes(s)})]),
        (_keep_awake_re, lambda m, s: [("keep_awake", {"minutes": _awake_minutes(s)})]),
        (_allow_sleep_re, lambda m, s: [("keep_awake", {"minutes": 0})]),
    )

    def __init__(self, catalog=None):
        self.catalog = catalog if catalog is not None else catalog_mod.DEFAULT

    def split_clauses(self, text: str) -> List[str]:
        """將 STT 輸出的長句依據標點符號與中文口語連接詞切分為獨立子句（不以空白切分，以免拆壞「VS Code」「調到 50」）"""
        pattern = r"[，。、；,;！!？?]+|(?:然後|接著|再幫我|順便|還有|並且|以及)"
        return [part for c in re.split(pattern, text) if c.strip() for part in _split_scope(c.strip())]

    def match(self, clause: str, candidates: bool = False, whole: str = "", answer: bool = True) -> Optional[Match]:
        """以 Fast Path 比對單一子句；命中回傳「尚未執行」的 Match，未命中回傳 None。
        candidates=True 時，歧義（兩個 App 相似度太接近）的第 1 名也會回傳（信心 candidate），
        供 LLM 不可用時補救；被安全守門擋下的句子永遠回傳 None。
        answer=False：不做直接回答的判斷（會變的事實、查／找＋問句），給沒有雲端時退回原本的路線用"""
        raw = clause.strip()
        if raw == "讓電腦睡眠":  # 睡眠誤觸成本高：只接受這個固定句，不做放寬
            return Match([("system_power_action", {"action": "sleep"})])
        s = canonicalize_clause(raw)
        neg = self._r_negated_command(s)  # 『不要靜音了』這類是要求改變狀態：在否定守門之前比對（只收窄句型）
        if neg is not None:
            return neg
        if not s or negation_blocked(s):
            return None
        for pattern in self._read_screen_re:
            if pattern.match(s):
                return Match([("read_screen", {})])
        if self._music_top_re.match(s):  # 『我最常聽什麼』含『什麼』：要在問句守門之前判斷，只收這幾句
            return Match([("music_top", {})])
        # 查詢分類：天氣問句（含『會下雨嗎』『幾度』）、開瀏覽器搜尋、句首是搜尋動詞。在問句守門之前：
        # 關鍵字裡的疑問詞（『搜尋台北天氣怎麼樣』）是搜尋內容，不是在問助理；明說要看畫面的天氣句照舊走搜尋
        q = classify_query(s, self.catalog, raw=raw, whole=whole, candidates=candidates, answer=answer)
        if q is not None:
            return _route_query(q)
        if _QUESTION_RE.search(s):
            return self._r_polite(raw, candidates, whole, answer)
        for rule in (
            self._r_front, self._r_music_feedback, lambda _s, _c: self._r_music(raw),  # 點歌看原句：canonicalize 會吃掉『我想』『來』等開頭；常用功能的整句說法（播放、暫停）先比對
            self._r_tab, self._r_project, self._r_volume, self._r_mute,
            self._r_brightness, self._r_dark, self._r_lock, self._r_find, self._r_pick, self._r_site, self._r_app,
            self._r_front_degree,
        ):
            m = rule(s, candidates)
            if m is not None:
                return m
        return None

    def _r_polite(self, raw: str, candidates: bool, whole: str, answer: bool) -> Optional[Match]:
        """客氣的請求（『可以幫我開小算盤嗎』『能不能幫我鎖螢幕嗎』）：句首是可以／能不能／可不可以／能、接著是幫我／把…、句尾是嗎，
        去掉頭尾後整句要命中其他規則才算；否則照舊當問句（『你會開 Safari 嗎』『可以聊聊天嗎』）。去掉之後照常過一遍守門"""
        m = _POLITE_RE.match(raw)
        return self.match(m["x"], candidates, whole, answer) if m else None

    def _r_negated_command(self, s: str) -> Optional[Match]:
        for pattern, actions in self._NEG_COMMANDS:
            m = pattern.match(s)
            if m:
                return Match(actions(m, s))
        return None

    def match_local(self, clause: str) -> Optional[Match]:
        """給 LLM 導向用：只做『找／打開』的範圍判斷（守門規則與 Fast Path 相同）。
        命中 App、專案、資料夾、檔案才回傳；網頁（維持 LLM 的搜尋）與不確定都回傳 None。
        『搜尋／查』沒帶 App 或本機範圍詞時也不處理（決策：維持網頁搜尋）"""
        s = canonicalize_clause(clause.strip())
        if not s or negation_blocked(s) or _QUESTION_RE.search(s):
            return None
        req = parse_find(s)
        if req is None or (req.verb_class == "search" and not req.scope & {"app", "local"}):
            return None
        intent = resolve_intent(req, self.catalog)
        if intent is None or intent.domain == "web":
            return None
        return Match(plan_actions(intent), intent.confidence, intent.note, intent)

    def _intent_match(self, s: str, candidates: bool, verbs: Tuple[str, ...], domains: Tuple[str, ...] = ()) -> Optional[Match]:
        """範圍判斷（第一層）→ 對應表（第二層）。verbs＝只處理這幾類動詞；domains＝只接受這幾種範圍"""
        req = parse_find(s)
        if req is None or req.verb_class not in verbs:
            return None
        intent = resolve_intent(req, self.catalog, candidates)
        if intent is None or (domains and intent.domain not in domains):
            return None
        return Match(plan_actions(intent), intent.confidence, intent.note, intent)

    # ---- 規則：命中回傳 Match，否則 None ----
    def _r_tab(self, s: str, candidates: bool) -> Optional[Match]:
        for pattern, action in (
            (self._tab_new_re, "new"), (self._tab_close_re, "close"), (self._tab_reload_re, "reload"),
            (self._tab_next_re, "next"), (self._tab_prev_re, "previous"),
        ):
            if pattern.match(s):
                tab = ("browser_tab", {"action": action})
                if action == "new":  # 前景是終端機就開它的新分頁；其餘照舊開瀏覽器分頁
                    return Match([("front_action", {"id": "terminal_new_tab", "fallback": [list(tab)]})])
                return Match([tab])
        return None

    def _r_front(self, s: str, candidates: bool) -> Optional[Match]:
        """常用功能（詞庫 app_shortcuts 的說法，整句完全相同才算）：執行時才看前景 App 決定按鍵。
        原本就有動作的說法（『開終端機』→ 開 Terminal.app）保留為 fallback，前景不適用時照舊"""
        sid = context.SHORTCUT_PHRASES.get(_compact(s))
        if sid is None:
            return None
        args: Dict[str, Any] = {"id": sid}
        direction = context.SHORTCUT_DIRECTIONS.get(_compact(s))
        if direction:
            args["direction"] = direction
        prior = self._r_app(s, candidates)
        if prior is not None:
            args["fallback"] = [list(a) for a in prior.actions]
        return Match([("front_action", args)], prior.confidence if prior else "exact", prior.note if prior else "")

    def _r_music_feedback(self, s: str, candidates: bool) -> Optional[Match]:
        """『換一首』『不是這首』→ music_replace；『我喜歡這首』→ music_feedback(like)。純比對；『不要再放這首』在 _r_negated_command"""
        if self._music_replace_re.match(s):
            return Match([("music_replace", {})])
        if self._music_like_re.match(s):
            return Match([("music_feedback", {"kind": "like"})])
        return None

    @staticmethod
    def _r_music(text: str) -> Optional[Match]:
        """『我想聽 X』『播放 X』『放一首 X』『來點 X』『聽 X 的歌』『X 的歌來一首』→ play_media(query)；query 空字串＝常聽的歌。
        受詞是你／我、結尾是『給你聽』、疊字『聽聽』、『聽說』、『播放』後接控制詞（播放速度、播放器…）、後面還接另一個指令（『…幫我開 Spotify』）不收。純比對，不讀前景、不做 IO"""
        parts = _music_split(text)
        if parts is None:
            return None
        kind, x = parts
        if _MUSIC_INNER_RE.search(x):
            return None
        if kind in ("listen", "bare") and x.startswith(("你", "我", "聽")):
            return None
        if kind == "listen" and x.startswith("說"):
            return None
        if kind == "play" and x.startswith(_MUSIC_CONTROL):
            return None
        if x.endswith(_MUSIC_REJECT_TAIL):
            return None
        x = _MUSIC_LEAD_RE.sub("", x, count=1).strip()
        while True:
            y = _MUSIC_TAIL_RE.sub("", x).strip()
            if y == x:
                break
            x = y
        if x in _MUSIC_GENERIC:
            x = ""
        if kind == "bare" and not x:
            return None
        return Match([("play_media", {"query": x})])

    def _r_front_degree(self, s: str, candidates: bool) -> Optional[Match]:
        """常用功能的說法前後多了程度詞（『再往下滑』『往下滑一點』）。放在規則最後：只補原本沒命中的句子"""
        t = _DEGREE_SUFFIX_RE.sub("", _DEGREE_PREFIX_RE.sub("", s, count=1), count=1).strip()
        return self._r_front(t, candidates) if t and t != s else None

    def _r_project(self, s: str, candidates: bool) -> Optional[Match]:
        m = self._project_re.match(s)
        if not m:
            return None
        args: Dict[str, Any] = {}
        conf, note = "exact", ""
        if m["ed"]:
            ed = self.catalog.resolve_app(m["ed"], candidates)
            if ed is None or APP_KIND.get(ed[0]) != "editor":
                return None
            args["editor"], conf, note = ed
        hit = resolve_project(m["proj"], candidates)
        if hit is not None:
            args["project_name"] = hit[0][0]
            if hit[1] != "exact":
                conf, note = hit[1], hit[2]
        else:  # 不在白名單：照樣比對成功，由 open_project 回報「找不到專案」，不交給 LLM 亂猜
            args["project_name"] = m["proj"].strip()
        return Match([("open_project", args)], conf, note)

    def _r_volume(self, s: str, candidates: bool) -> Optional[Match]:
        for pattern in self._vol_step_res:
            m = pattern.match(s)
            if m:
                return Match([("volume_step", {"direction": "up" if m["d"] == "大" else "down"})])
        m = self._vol_level_re.match(s)
        if m:
            return Match([("set_system_volume", {"level": int(m["n"])})])
        m = self._vol_word_re.match(s)
        if m:
            level = {"最大": 100, "最高": 100, "最小": 0, "最低": 0, "一半": 50}[m["w"]]
            return Match([("set_system_volume", {"level": level})])
        return None

    def _r_mute(self, s: str, candidates: bool) -> Optional[Match]:
        if self._mute_re.match(s):
            return Match([("set_system_volume", {"mute": True})])
        if self._unmute_re.match(s):
            return Match([("set_system_volume", {"mute": False})])
        return None

    def _r_brightness(self, s: str, candidates: bool) -> Optional[Match]:
        if self._bright_full_re.match(s):
            return Match([("adjust_screen_brightness", {"direction": "up", "steps": 16})])
        m = self._bright_re.match(s)
        if not m:
            return None
        has_subject = bool(m["subj"])
        if m["d"] in ("低", "高") and not has_subject:
            return None  # 『調高』可能是音量，必須指明螢幕或亮度
        bare = not has_subject and not m["verb"] and not m["most"] and m["rest"].strip() in ("一點", "一些")  # 『亮一點』『再暗一些』：整句就只有這個
        if not has_subject and not bare and not (m["most"] and m["verb"]):
            return None
        direction = "down" if m["d"] in ("暗", "低") else "up"
        rest = m["rest"].strip()
        if m["most"]:
            return Match([("adjust_screen_brightness", {"direction": direction, "steps": 16})]) if not rest else None
        if rest in ("", "一點", "一點點", "一些", "些", "稍微"):
            steps = 3
        else:
            n = re.fullmatch(r"(\d+)\s*格", rest)
            if not n:
                return None
            steps = int(n[1])
        return Match([("adjust_screen_brightness", {"direction": direction, "steps": steps})])

    def _r_dark(self, s: str, candidates: bool) -> Optional[Match]:
        if self._dark_on_re.match(s):
            return Match([("system_power_action", {"action": "dark_mode_on"})])
        if self._dark_off_re.match(s):
            return Match([("system_power_action", {"action": "dark_mode_off"})])
        if self._dark_toggle_re.match(s):
            return Match([("system_power_action", {"action": "toggle_dark_mode"})])
        return None

    def _r_lock(self, s: str, candidates: bool) -> Optional[Match]:
        if any(p.match(s) for p in self._lock_res):
            return Match([("system_power_action", {"action": "lock_screen"})])
        return None

    def _r_find(self, s: str, candidates: bool) -> Optional[Match]:
        """『找 X』：先判斷範圍（App／專案／資料夾／檔案／網頁），本機優先"""
        q = classify_query(s, self.catalog, candidates=candidates, stage="find")
        return _route_query(q) if q is not None else None

    def _r_pick(self, s: str, candidates: bool) -> Optional[Match]:
        m = self._pick_re.match(s)
        if not m:
            return None
        n = -1 if m["last"] else self._PICK_N.get(m["n"]) or int(m["n"])
        args: Dict[str, Any] = {"n": n}
        if m["open"]:
            args["action"] = "open"
        elif m["reveal"]:
            args["action"] = "reveal"
        return Match([("pick_choice", args)], intent=Intent("choice", "pick", s, dict(args), "scope_word"))

    def _r_site(self, s: str, candidates: bool) -> Optional[Match]:
        """開詞庫裡的網站首頁。本機優先：同名 App 已存在（『打開 Google』→ Chrome）就讓給 _r_app，除非句子明說『網站／網頁／官網／首頁』。
        純比對：不讀前景、不做 IO（開在哪個瀏覽器由執行階段依對象優先順序決定）"""
        m = self._site_re.match(s)
        if not m:
            return None
        site = context.site_exact(m["site"])
        if site is None or not site.get("home"):
            return None
        if not m["w"] and self.catalog.resolve_app(m["site"]) is not None:
            return None
        intent = Intent("web", "open", site["name"], {"query": site["home"]}, "site")
        return Match([("web_search_or_open_url", {"query": site["home"]})], "exact", f"開網站：{site['name']}", intent)

    def _r_app(self, s: str, candidates: bool) -> Optional[Match]:
        m = self._app_re.match(s)
        if not m:
            return None
        res = self.catalog.resolve_app(m["app"], candidates)
        if res is None:
            if re.fullmatch(_QUIT, m["v"]):
                return None
            # 不是 App：『打開下載資料夾』『打開履歷.pdf』。判斷不出範圍就交給 LLM
            return self._intent_match(s, candidates, ("open",), ("app", "project", "folder", "file"))
        name, conf, note = res
        action = "quit" if re.fullmatch(_QUIT, m["v"]) else "open"
        intent = Intent("app", action, m["app"], {"app": name}, "catalog", conf, note)
        return Match([("control_mac_app", {"app_name": name, "action": action})], conf, note, intent)
