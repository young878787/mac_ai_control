"""STT 文字正規化：簡轉繁、誤聽詞、中文數字、疊詞。"""
import json
import re
import time
import unicodedata
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from mac_ai.config import NORMALIZE_LOG, hide_home
from mac_ai.router.text.lexicon import APP_MISHEARD, S2T, TERM_MISHEARD, _LONG_VERB, _alt


_MISHEARD_RE = (
    re.compile(_alt(list({**APP_MISHEARD, **TERM_MISHEARD})), re.IGNORECASE)
    if (APP_MISHEARD or TERM_MISHEARD)
    else None
)
_S2T_RE = re.compile(_alt(list(S2T))) if S2T else None
_DUP_VERB_RE = re.compile(rf"({_LONG_VERB})\1+")

# ---------- 中文數字（只在數值語境轉換）----------
_ZH_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_ZH_NUM = r"[零〇一二兩三四五六七八九十百]+"
_NOT_COUNTER = r"(?![點下個些半])"  # 『一點』『一下』『一個』『一半』不是數字
_SET_VERBS = "調到|調成|調整到|調整為|設為|設定為|設成|設定成|開到|降到|升到|改成|改為"


def zh_to_int(s: str) -> Optional[int]:
    """『五十』→50、『一百零五』→105、『一百二』→120、『十五』→15；無法解析回傳 None"""
    total, num = 0, None
    for ch in s:
        if ch in _ZH_DIGITS:
            num = _ZH_DIGITS[ch]
        elif ch in ("十", "百"):
            total += (1 if num is None else num) * (10 if ch == "十" else 100)
            num = None
        else:
            return None
    if num is not None:
        if total >= 100 and total % 100 == 0 and "零" not in s and "〇" not in s:
            num *= 10  # 一百二 = 120
        total += num
    return total


def _num_text(m_text: str) -> str:
    n = zh_to_int(m_text)
    return str(n) if n is not None else m_text


def _convert_numerals(text: str) -> str:
    text = re.sub(rf"百分之({_ZH_NUM})", lambda m: f"{_num_text(m[1])}%", text)
    text = re.sub(rf"({_ZH_NUM})\s*(?:趴|%)", lambda m: f"{_num_text(m[1])}%", text)
    text = re.sub(rf"({_ZH_NUM})(?=\s*格)", lambda m: _num_text(m[1]), text)
    text = re.sub(rf"({_SET_VERBS})\s*({_ZH_NUM}){_NOT_COUNTER}", lambda m: m[1] + _num_text(m[2]), text)
    text = re.sub(rf"(音量|聲音|亮度)\s*({_ZH_NUM}){_NOT_COUNTER}", lambda m: m[1] + _num_text(m[2]), text)
    return text


def to_traditional(text: str) -> str:
    """簡轉繁（只涵蓋詞庫 s2t 表內的詞，無法保證全部轉換）"""
    return _S2T_RE.sub(lambda m: S2T[m.group(0)], text) if _S2T_RE else text


def _basic_normalize(text: str) -> str:
    """NFKC（全形→半形）、空白收斂、移除中文與中文之間的空白；中英之間的空白保留（VS Code）"""
    t = unicodedata.normalize("NFKC", text)
    t = re.sub(r"\s+", " ", t).strip()
    return re.sub(r"(?<=[一-鿿]) (?=[一-鿿])", "", t)


def normalize_utterance(text: str, replacements: Optional[List[Tuple[str, str]]] = None) -> str:
    """正規化 STT 文字：NFKC → 空白 → 簡轉繁 → 誤聽詞（App／指令詞）→ 中文數字 → 疊詞。
    『一點』『一下』不會被當成數字；中英之間的空白保留（VS Code）。
    replacements 若有傳入，依出現順序附加每一次誤聽詞替換的 (替換後, 原字)，給 restore_misheard 還原用"""
    t = to_traditional(_basic_normalize(text))
    if _MISHEARD_RE is not None:
        lookup = {**APP_MISHEARD, **TERM_MISHEARD}

        def swap(m):
            to = lookup[m.group(0).lower()]
            if replacements is not None:
                replacements.append((to, m.group(0)))
            return to

        t = _MISHEARD_RE.sub(swap, t)
    t = _convert_numerals(t)
    return _DUP_VERB_RE.sub(r"\1", t)


def restore_misheard(normalized: str, query: str, replacements: List[Tuple[str, str]], start: int = 0) -> str:
    """把查詢裡被誤聽詞表換掉的字還原成使用者說的原字（『谷哥的評價』不能變成『Google Chrome的評價』）。
    只在對得準的時候還原：正規化後的整句裡，替換字出現的次數要剛好等於替換紀錄的筆數（否則表示使用者本來就
    說過這個字，分不出哪個是替換的，保持原樣）；用 query 在整句中的位置算它是第幾次出現，所以句子前面
    其他子句的替換不會被錯配"""
    if not replacements or not query:
        return query
    qpos = normalized.find(query, start)
    if qpos < 0:
        return query
    by_to: Dict[str, List[str]] = {}
    for to, original in replacements:
        by_to.setdefault(to, []).append(original)
    for to, originals in by_to.items():
        n = query.count(to)
        if not n or normalized.count(to) != len(originals):
            continue
        k = normalized.count(to, 0, qpos)
        picked = originals[k:k + n]
        if len(picked) != n:
            continue
        parts = query.split(to)
        query = parts[0] + "".join(o + p for o, p in zip(picked, parts[1:]))
    return query


def log_normalization(original: str, normalized: str) -> None:
    """把『STT 原文 → 正規化結果』附加寫入 NORMALIZE_LOG，用來回收真實誤聽；寫入失敗不影響流程。
    只記錄詞庫替換造成的改動（簡轉繁、誤聽詞、中文數字、疊詞）；全形／空白這類機械性轉換沒有資訊量，不記。家目錄換成 ~"""
    if normalized == _basic_normalize(original):
        return
    try:
        NORMALIZE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with NORMALIZE_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "ts_iso": datetime.now().astimezone().isoformat(timespec="seconds"),
                                "raw": hide_home(original), "normalized": hide_home(normalized)}, ensure_ascii=False) + "\n")
    except OSError:
        pass
