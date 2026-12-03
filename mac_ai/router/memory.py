"""對話記憶（端雲協同計畫 §6.5）：最近幾輪的原句、執行過的工具與回覆摘要。跨語句，所以不放在 ExecContext。
給雲端規劃參考（user 訊息，不放 system），以及「它／剛剛那個」的對象守門（slow_path.target_error）。"""
import time
from typing import Callable, List, Optional, Set, Tuple
from xml.sax.saxutils import escape

from mac_ai.config import MEMORY_TURNS, WAKE_SESSION_S
from mac_ai.router.tools import TOOLS_SCHEMA

Call = Tuple[str, dict, bool]  # (工具, 參數, 是否成功)
_SCHEMA_TOOLS = {t["function"]["name"] for t in TOOLS_SCHEMA}
_TARGET_ARGS = {"control_mac_app": "app_name", "open_project": "project_name"}
REPLY_MAX_CHARS = 80


def call_text(name: str, args: dict, ok: bool) -> str:
    """給模型看的一筆工具紀錄。不在 TOOLS_SCHEMA 的本機工具只留名稱（參數可能有路徑、搜尋字）；
    front_action 留功能代號（詞庫的 id，雲端才看得出『再往下』要重複哪個操作）"""
    shown = ", ".join(f"{k}={v}" for k, v in args.items()) if name in _SCHEMA_TOOLS else ""
    if name == "front_action":
        shown = f"id={args.get('id')}"
    return f"{name}({shown}) {'✅' if ok else '❌'}"


def targets_of(calls: List[Call]) -> Set[str]:
    """成功的工具呼叫裡的對象（App、專案）"""
    return {args[_TARGET_ARGS[n]] for n, args, ok in calls if ok and n in _TARGET_ARGS and args.get(_TARGET_ARGS[n])}


class MemoryStore:
    """只存在記憶體：程式執行期間一直保留最近 turns 輪，關閉才清空（ADR 0037）"""

    def __init__(self, turns: int = MEMORY_TURNS, target_s: float = WAKE_SESSION_S, clock: Callable[[], float] = time.monotonic):
        self.turns, self.target_s, self.clock = turns, target_s, clock
        self._items: List[dict] = []

    def clear(self) -> None:
        self._items = []

    def add(self, user: str, calls: List[Call], replies: List[str]) -> None:
        reply = " ".join(replies).strip()
        # 參數只留 render／targets 用得到的（TOOLS_SCHEMA 的工具、front_action 的 id）；其餘本機工具的搜尋字、路徑、來源網址不進記憶（0009 第 6 條）
        kept = [(n, a if n in _SCHEMA_TOOLS or n == "front_action" else {}, ok) for n, a, ok in calls]
        self._items.append({"t": self.clock(), "user": user, "calls": kept,
                            "reply": reply[:REPLY_MAX_CHARS] + ("…" if len(reply) > REPLY_MAX_CHARS else "")})
        self._items = self._items[-self.turns:]

    def recent(self) -> List[dict]:
        """保留的幾輪（舊→新），沒有有效期"""
        return list(self._items)

    def targets(self) -> Set[str]:
        """「它」可以指的對象：只看 target_s（WAKE_SESSION_S）內的輪。記憶不再過期，不限制的話「關掉它」可能指到很久以前開的 App"""
        now = self.clock()
        out: Set[str] = set()
        for item in self._items:
            if now - item["t"] <= self.target_s:
                out |= targets_of(item["calls"])
        return out

    def render(self, current: Optional[List[Call]] = None) -> Optional[str]:
        """XML 片段（雲端 user 訊息用）；current＝這一句前面幾步已經執行的工具。沒有內容回傳 None"""
        now = self.clock()
        turns = []
        for item in self.recent():
            calls = "；".join(call_text(*c) for c in item["calls"])
            turns.append(f'<turn seconds_ago="{int(now - item["t"])}"><user>{escape(item["user"])}</user>'
                         + (f"<actions>{escape(calls)}</actions>" if calls else "")
                         + (f"<reply>{escape(item['reply'])}</reply>" if item["reply"] else "") + "</turn>")
        parts = ["<recent_turns>\n" + "\n".join(turns) + "\n</recent_turns>"] if turns else []
        if current:
            parts.append(f"<this_sentence_done>{escape('；'.join(call_text(*c) for c in current))}</this_sentence_done>")
        return "\n".join(parts) or None


STORE = MemoryStore()
