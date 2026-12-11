"""對話記憶（端雲協同計畫 §6.5）：最近幾輪的原句、執行過的工具與回覆摘要。跨語句，所以不放在 ExecContext。
給雲端規劃參考（user 訊息，不放 system），以及「它／剛剛那個」的對象守門（slow_path.target_error）。
另有雙軌隔離（計畫 docs/plans/active/v1_0_chat_agent.md §4.1）：Chat 對話軌道 chat_turns 只放前景真正的對話（reply、reply_check），
工具／任務歷程軌道 action_history 只放電腦操作；旁白與 Chat 的回覆不進 action_history，旁白也不進 chat_turns。
都只在記憶體（固定長度），程式關閉即清空。跨執行緒（指令執行緒、背景任務）共用，全部操作都加鎖。"""
import threading
import time
from collections import deque
from typing import Callable, Deque, List, Optional, Set, Tuple
from xml.sax.saxutils import escape

from mac_ai.config import (ACTION_HISTORY_LEN, ACTION_HISTORY_TTL_S, AGENT_CHAT_CONTEXT_TURNS, CHAT_HISTORY_TURNS, MEMORY_TURNS,
                           WAKE_SESSION_S)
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


def _kept(calls: List[Call]) -> List[Call]:
    return [(n, a if n in _SCHEMA_TOOLS or n == "front_action" else {}, ok) for n, a, ok in calls]


def targets_of(calls: List[Call]) -> Set[str]:
    """成功的工具呼叫裡的對象（App、專案）"""
    return {args[_TARGET_ARGS[n]] for n, args, ok in calls if ok and n in _TARGET_ARGS and args.get(_TARGET_ARGS[n])}


class MemoryStore:
    """只存在記憶體：程式執行期間一直保留最近 turns 輪，關閉才清空（ADR 0037）"""

    def __init__(self, turns: int = MEMORY_TURNS, target_s: float = WAKE_SESSION_S, clock: Callable[[], float] = time.monotonic,
                 chat_turns: int = CHAT_HISTORY_TURNS, actions: int = ACTION_HISTORY_LEN, action_ttl_s: float = ACTION_HISTORY_TTL_S):
        self.turns, self.target_s, self.clock = turns, target_s, clock
        self.action_ttl_s = action_ttl_s
        self._lock = threading.Lock()
        self._items: List[dict] = []
        self._chat: Deque[dict] = deque(maxlen=chat_turns)
        self._actions: Deque[dict] = deque(maxlen=actions)

    def clear(self) -> None:
        with self._lock:
            self._items = []
            self._chat.clear()
            self._actions.clear()

    def add(self, user: str, calls: List[Call], replies: List[str]) -> None:
        reply = " ".join(replies).strip()
        # 參數只留 render／targets 用得到的（TOOLS_SCHEMA 的工具、front_action 的 id）；其餘本機工具的搜尋字、路徑、來源網址不進記憶（0009 第 6 條）
        kept = _kept(calls)
        with self._lock:
            self._items.append({"t": self.clock(), "user": user, "calls": kept,
                                "reply": reply[:REPLY_MAX_CHARS] + ("…" if len(reply) > REPLY_MAX_CHARS else "")})
            self._items = self._items[-self.turns:]

    def recent(self) -> List[dict]:
        """保留的幾輪（舊→新），沒有有效期"""
        with self._lock:
            return list(self._items)

    def targets(self) -> Set[str]:
        """「它」可以指的對象：只看 target_s（WAKE_SESSION_S）內的輪。記憶不再過期，不限制的話「關掉它」可能指到很久以前開的 App"""
        now = self.clock()
        out: Set[str] = set()
        for item in self.recent():
            if now - item["t"] <= self.target_s:
                out |= targets_of(item["calls"])
        return out

    # ---- Chat 對話軌道：只放前景 reply、reply_check 的 {user_text, chat_reply}；只給 Chat 讀 ----
    def add_chat_turn(self, user_text: str, chat_reply: str) -> None:
        with self._lock:
            self._chat.append({"t": self.clock(), "user_text": user_text, "chat_reply": chat_reply})

    def chat_turns(self) -> List[dict]:
        """舊→新"""
        with self._lock:
            return [dict(x) for x in self._chat]

    # ---- 工具／任務歷程軌道：Fast Path、本機工具、背景任務終態；Agent 主讀，Chat 只讀精簡事實 ----
    def add_action(self, intent: str, calls: List[Call], fact_summary: str = "", status: str = "ok", origin: str = "fast") -> None:
        """origin：fast（前景這一句的操作）／task（背景任務終態）。status：ok／failed／cancelled"""
        with self._lock:
            self._actions.append({"t": self.clock(), "intent": intent, "calls": _kept(calls), "fact_summary": fact_summary,
                                  "status": status, "origin": origin})

    def action_history(self) -> List[dict]:
        """還沒過期（action_ttl_s）的幾筆，舊→新"""
        now = self.clock()
        with self._lock:
            return [dict(x) for x in self._actions if now - x["t"] <= self.action_ttl_s]

    def render_agent(self, current: Optional[List[Call]] = None, user_turns: int = AGENT_CHAT_CONTEXT_TURNS) -> Optional[str]:
        """背景 Agent 的「最近對話」（計畫 §4.1）：工具歷程軌道（原句＋操作）＋最近 user_turns 句使用者原句，依時間排；
        不帶 Chat 的回覆、旁白與事實句（嘴炮不進規劃）。current＝啟動那一句已經執行的工具。沒有內容回傳 None"""
        now = self.clock()
        with self._lock:
            entries = [(a["t"], a["intent"], a["calls"]) for a in self._actions if now - a["t"] <= self.action_ttl_s]
            entries += [(c["t"], c["user_text"], []) for c in (list(self._chat)[-user_turns:] if user_turns > 0 else [])]
        turns = [f'<turn seconds_ago="{int(now - t)}"><user>{escape(user)}</user>'
                 + (f"<actions>{escape('；'.join(call_text(*c) for c in calls))}</actions>" if calls else "") + "</turn>"
                 for t, user, calls in sorted(entries, key=lambda e: e[0])]
        parts = ["<recent_turns>\n" + "\n".join(turns) + "\n</recent_turns>"] if turns else []
        if current:
            parts.append(f"<this_sentence_done>{escape('；'.join(call_text(*c) for c in current))}</this_sentence_done>")
        return "\n".join(parts) or None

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
