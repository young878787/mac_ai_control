"""前景 Chat 的 user 訊息（計畫 docs/plans/active/v1_0_chat_agent.md §6.3、§6.4；寫法規範 docs/guides/chat-prompt.md）。
純敘事、第三人稱、沒有 XML 與 Markdown，不放名稱對照、目前視窗、畫面內容、工具名稱與參數、情緒數值。依序：
Chat 對話軌道（稍早的對話）→ 工具歷程軌道裡剛收工的背景事實（1～2 筆）→ 即時看板 → 使用者剛剛說的話 → 場景句 → 心情、直覺、開場別重複 → 收尾。
純函式（記憶、看板、V／A 都由呼叫端傳入），測試用 SCENES 辨識場景。"""
import re
from typing import Dict, List, Optional, Sequence, Tuple

# 場景句（§6.4）。{} 由 scene_sentence 填：done_part／fail_part 是可有可無的整段，fact、n、utterance、items 是必填
SCENES: Dict[str, str] = {
    "reply": "使用者正在跟它搭話，輪到它接招。",
    "opening": "它剛把這件事丟給背景的小幫手，結果還沒出來。它想讓對方知道自己接下了，至於會怎麼做、做不做得成，現在誰也不知道。",
    "status": "使用者在催背景那件事。它看得到的進度就是上面那些，有多少說多少。",
    "cancelled": "使用者喊停，背景那件事已經停手{done_part}。它可能有點不甘願，但還是應了。",
    "progress": "背景那件事卡了一下：{fact}。小幫手正在換方法，結果還沒個影，它忍不住想碎念一句。",
    "slow": "背景那件事弄了 {n} 秒還沒好。它不想讓對方以為它睡著了，也很想嫌一下這台電腦的速度。",
    "result": "背景那件事成了：{fact}。它很想邀功，又要裝作這沒什麼。",
    "failure": "背景那件事沒成{fail_part}。它面子有點掛不住，但沒做到就是沒做到；要怪也只能怪電腦或網路。",
    "empty": "小幫手看完，說這句用不著動電腦。輪到它親自回使用者那句「{utterance}」。",
    "merged": "背景好幾件事同時有消息：{items}。它只有一句話的空間全部交代完。",
}
FOREGROUND = frozenset({"reply", "opening", "status", "cancelled"})  # 有「使用者剛剛說」的場景
CHAT_TRACK_SCENES = frozenset({"reply"})  # 只有這一種寫進 Chat 對話軌道（旁白、開場、進度都不寫）
CLOSING = "開口前它心裡清楚：沒看到的結果不能吹，而且只有一行、70 字以內的空間。"
# 否定、敘述句（G1）：沒有執行任何操作。只陳述實際發生的事：「別讓電腦睡眠」這類其實在要求做事的句子，
# 舊的「這句話裡沒有要它動手的事」是錯的事實，實測模型會順著答應（「好，我設定了」，計畫 2026-12-11-v1-live-fixes §2.2）
G1_NOTE = "這句話它一個動作都沒做；就算聽起來像是要它動手，它這次也沒動，不能說成已經辦好或正在辦。"


def scene_sentence(scene: str, fact: str = "", n: int = 0, utterance: str = "", items: str = "") -> str:
    fact, utterance, items = _safe(fact), _safe(utterance), _safe(items)
    return SCENES[scene].format(
        fact=fact, n=n, utterance=utterance, items=items,
        done_part=f"，停手前做完的有：{fact}" if fact else "",
        fail_part=f"：{fact}" if fact else "")


# ---- 心情（AI_VT_V2 mood_v1 的欄位與級距，投影成一句敘事；計畫定為固定的 COMPANION_MOOD）----
_LEVELS = ((0.60, 2), (0.35, 1), (0.15, 0))  # 強烈／明顯／微
_MOOD_TEXT = {
    "shy": ("有點不好意思", "明顯在害羞", "害羞到有點慌"),
    "pleased": ("心情不錯", "很開心", "開心到快藏不住"),
    "genuinely_angry": ("有點不爽", "真的生氣了", "氣到話都變少"),
    "sad_or_hurt": ("有點失落", "覺得受傷", "非常難過"),
}
_AXIS_HIGH, _AXIS_LOW = 0.65, 0.35


def _level(x: float) -> Optional[int]:
    return next((lv for th, lv in _LEVELS if x >= th), None)


def mood_sentence(mood: Dict[str, float]) -> str:
    """主要（與輔助）情緒＋表達方式＋互動意願 → 一句。中性＝「它現在心情不好不壞，有力氣鬥嘴，但沒打算沒完沒了。」"""
    ranked = sorted(_MOOD_TEXT, key=lambda k: -mood.get(k, 0.0))
    first, second = ranked[0], ranked[1]
    if _level(mood.get(first, 0.0)) is None:
        parts = ["它現在心情不好不壞"]
    else:
        parts = [f"它現在{_MOOD_TEXT[first][_level(mood[first])]}"]
        if _level(mood.get(second, 0.0)) is not None and mood[second] >= mood[first] / 2:
            parts.append(f"又{_MOOD_TEXT[second][_level(mood[second])]}")
    masking = mood.get("masking_positive_feeling", 0.5)
    if masking >= _AXIS_HIGH:
        parts.append("嘴比平常更硬")
    elif masking <= _AXIS_LOW:
        parts.append("難得想坦率撒嬌")
    talk = mood.get("wants_continue_interaction", 0.5)
    parts.append("很想繼續聊下去" if talk >= _AXIS_HIGH else "懶得多講" if talk <= _AXIS_LOW else "有力氣鬥嘴，但沒打算沒完沒了")
    return "，".join(parts) + "。"


# ---- 使用者這句的 V／A（emotion_va，1～9）→ 一句白話的直覺；門檻固定、沒校準（計畫風險 7）----
def intuition_sentence(va: Optional[Tuple[float, float]]) -> Optional[str]:
    if va is None:
        return None
    v, a = va
    if v < 4.0:
        feel = "又急又煩" if a >= 6.0 else "有點悶"
    elif v >= 6.5:
        feel = "很興奮" if a >= 6.0 else "心情不錯"
    elif a >= 6.5:
        feel = "有點激動"
    else:
        return None
    return f"它直覺對方這句聽起來{feel}，這種事放在心裡就好。"


# ---- 開場別重複：上兩次回覆的開頭 ----
_LEAD_RE = re.compile(r"^[^，。！？、,.!?…～~\s]+")


def opener(reply: str) -> Optional[str]:
    """回覆的開頭（到第一個標點為止；超過 3 個字只取前 2 個字）"""
    m = _LEAD_RE.match(reply.strip())
    if not m:
        return None
    lead = m.group(0)
    return lead if len(lead) <= 3 else lead[:2]


def opener_sentence(replies: Sequence[str]) -> Optional[str]:
    leads = [x for x in (opener(r) for r in replies[-2:]) if x]
    if not leads:
        return None
    if len(leads) == 1:
        return f"上一次它用「{_safe(leads[0])}」開場，同一招再用就遜了。"
    return f"前兩次它用「{_safe(leads[0])}」「{_safe(leads[1])}」開場，同一招再用就遜了。"


# ---- 兩條軌道與看板 → 敘事句 ----
def history_lines(chat_turns: Sequence[dict]) -> List[str]:
    """Chat 對話軌道（舊→新）；不含旁白、開場、進度（那些本來就不寫進軌道）"""
    return [f"稍早，使用者說「{_safe(t['user_text'])}」，它回了「{_safe(t['chat_reply'])}」。" for t in chat_turns]


def fact_lines(actions: Sequence[dict], limit: int = 5) -> List[str]:
    """工具歷程軌道最新 limit 筆（舊→新）。前景的操作（origin=fast）寫成「使用者說…時，它…」（這句沒進對話軌）；
    收工的背景任務（origin=task）用獨立的敘事格式（不套用「使用者說」，避免同一句寫兩次）"""
    out = []
    for a in list(actions)[-limit:]:
        intent, fact = _safe(a["intent"]), _safe(a.get("fact_summary") or "")
        if a.get("origin") != "task":
            fact = fact or ("動手做了" if a["status"] == "ok" else "沒做成")
            out.append(f"使用者說「{intent}」時，它{fact}。")
        elif a["status"] == "ok":
            out.append(f"剛剛背景裡「{intent}」那件事收工了" + (f"，那時{fact}。" if fact else "。"))
        elif a["status"] == "empty":
            out.append(f"剛剛「{intent}」那件事，小幫手看過，沒找到能動手的地方。")
        elif a["status"] == "cancelled":
            out.append(f"剛剛背景裡「{intent}」那件事被喊停了" + (f"，停手前做完的有：{fact}。" if fact else "。"))
        else:
            out.append(f"剛剛背景裡「{intent}」那件事沒成" + (f"，{fact}。" if fact else "。"))
    return out


def board_lines(board: Sequence[dict]) -> List[str]:
    """即時看板：每件進行中的任務 {intent, step: (正在做第 i 步, 共 n 步) 或 None, elapsed_s, state}；沒有任務就不寫"""
    out = []
    for b in board:
        intent, secs = _safe(b["intent"]), int(b.get("elapsed_s") or 0)
        step = b.get("step")
        if b.get("quiet"):
            out.append(f"現在背景裡，「{intent}」那件事還在看要不要動手，已經過了 {secs} 秒。")
        elif b.get("state") == "awaiting":
            out.append(f"現在背景裡，「{intent}」那件事排好了，等使用者點頭。")
        elif b.get("state") == "queued":
            out.append(f"現在背景裡，「{intent}」那件事還在排隊，已經過了 {secs} 秒。")
        elif step and step[1]:
            out.append(f"現在背景裡，「{intent}」那件事正在做第 {step[0]} 步（共 {step[1]} 步），已經過了 {secs} 秒。")
        else:
            out.append(f"現在背景裡，「{intent}」那件事還在想要怎麼做，已經過了 {secs} 秒。")
    return out


def build_user_message(scene: str, *, utterance: str = "", fact: str = "", n: int = 0, items: str = "",
                       chat_turns: Sequence[dict] = (), actions: Sequence[dict] = (), board: Sequence[dict] = (),
                       mood: Optional[Dict[str, float]] = None, va: Optional[Tuple[float, float]] = None,
                       note: str = "", last_narration: str = "") -> str:
    """一則 Chat 的 user 訊息（一行一件事）。utterance：前景場景是使用者這句話；empty 是任務的原句。
    note：程式已經在背景做了、或沒做的事（敘事句，例如 G1_NOTE）。last_narration：旁白場景附上這個任務上一則旁白"""
    lines = history_lines(chat_turns) + fact_lines(actions) + board_lines(board)
    if scene in FOREGROUND and utterance:
        lines.append(f"使用者剛剛說：「{_safe(utterance)}」。")
    if note:
        lines.append(note)
    lines.append(scene_sentence(scene, fact=fact, n=n, utterance=utterance, items=items))
    if last_narration and scene not in FOREGROUND:
        lines.append(f"它記得上一次是這樣說的：「{_safe(last_narration)}」，同樣的話講兩次太遜了。")
    inner = [mood_sentence(mood or {})]
    if scene in FOREGROUND:
        inner.append(intuition_sentence(va) or "")
    inner.append(opener_sentence([t["chat_reply"] for t in chat_turns]) or "")
    lines.append("".join(inner))
    lines.append(CLOSING)
    return "\n".join(lines)


# 嵌進敘事的文字（使用者原句、回覆、事實）：不讓 XML／Markdown 記號、網址、家目錄路徑、狀態符號進到 Chat（計畫 G3、A6）
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_PATH_RE = re.compile(r"(?:/Users/|~/)\S*")


def _safe(text: str) -> str:
    text = _PATH_RE.sub("某個路徑", _URL_RE.sub("某個網址", text))
    return text.translate(str.maketrans({"<": "＜", ">": "＞", "#": "＃", "✅": "", "❌": "", "⚠": "", "️": ""})).strip()
