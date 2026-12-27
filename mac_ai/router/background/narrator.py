"""旁白導演（計畫 docs/plans/active/v1_0_chat_agent.md §5）：決定背景任務的哪些事件要開口、什麼時候、合不合併。
純邏輯、時鐘注入；Chat 呼叫（speak）與送出（send）都由上層注入（task_runner），這裡不 import 編排層、不起執行緒。
- 當 Hook（優先序 90）收事件，tick() 由旁白執行緒定期呼叫。
- 門檻：progress 要 salience ≥ 0.5、每個任務最多一則；slow 一則；終態一則（N9：每個任務的旁白 Chat ≤ 3）。
- 節流：同一個任務兩則旁白（含前景的回話，note_spoken）至少隔 NARRATE_TASK_GAP_S；progress、slow 要等，終態不等。
- 合併：同一次 tick 裡能講的、不同任務、事件時間相差 NARRATE_MERGE_S 內的合成一則（merged）。
- 讓位：前景 Chat 持有 TalkerGate 時不講；progress 等超過 NARRATE_TTL_S 就丟掉，其他不過期。
- 結果類：最後一步是 read_screen／web_answer 的，工具結果當成事實交給 Chat 轉述（不跟別的任務合併）；local_miss 直接送「找不到」，不呼叫 Chat。
  Chat 失敗（speak 回 None）時送工具結果的原文，其他終態改送固定文字，保證結果一定會出現。"""
import threading
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from mac_ai import config
from mac_ai.router.background.tasks import Task, TaskEvent

FIXED_OK = "✅ 背景完成"
FIXED_FAIL = "❌ 背景沒完成"
NARRATION_SCENES = ("progress", "slow", "result", "failure", "empty", "unmet", "merged")  # narration 事件的 scene（desktop/shared/contract.js 鏡像）
_TERMINAL_SCENES = frozenset({"result", "failure", "empty", "unmet"})
_MERGE_WORDS = {"progress": "卡了一下", "slow": "還沒好", "result": "成了", "failure": "沒成"}


class TalkerGate:
    """前景 Chat 開口時持有（可重入的計數）：持有期間旁白不送出，前景先講"""

    def __init__(self):
        self._lock = threading.Lock()
        self._holders = 0

    def __enter__(self):
        with self._lock:
            self._holders += 1
        return self

    def __exit__(self, *exc):
        with self._lock:
            self._holders -= 1

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._holders > 0


@dataclass
class Item:
    task: Task
    scene: str
    t: float          # 事件時間
    fact: str = ""


@dataclass
class _Said:
    last_t: Optional[float] = None
    scenes: set = field(default_factory=set)


# speak(scene, tasks, **kw) → Chat 的文字，或 None（CloudError、length、空字串、claims_done、承諾對不上都算失敗）。
# kw：fact、n（slow 的秒數）、items（merged）、utterance（empty／unmet 的原句）、last_narration
Speak = Callable[..., Optional[str]]


class Narrator:
    def __init__(self, speak: Speak, send: Callable[[dict], None], clock: Callable[[], float], gate: Optional[TalkerGate] = None,
                 gap_s: float = config.NARRATE_TASK_GAP_S, merge_s: float = config.NARRATE_MERGE_S, ttl_s: float = config.NARRATE_TTL_S,
                 log: Callable[[str], None] = print):
        self.speak, self.send, self.clock = speak, send, clock
        self.gate = gate or TalkerGate()
        self.gap_s, self.merge_s, self.ttl_s = gap_s, merge_s, ttl_s
        self._log = log
        self._lock = threading.Lock()
        self._pending: List[Item] = []
        self._outbox: List[tuple] = []  # Chat 講好了、但前景剛好開口：下一輪先送
        self._said: Dict[int, _Said] = {}

    # ---- Hook ----
    def __call__(self, event: TaskEvent, task: Task) -> None:
        scene = self._scene(event, task)
        if scene is None:
            return
        with self._lock:
            said = self._said.setdefault(task.id, _Said())
            if scene in said.scenes or (scene in _TERMINAL_SCENES and said.scenes & _TERMINAL_SCENES):
                return
            if scene in _TERMINAL_SCENES:  # 結果出來了：還沒講的進度、slow 都過時了
                self._pending = [i for i in self._pending if i.task.id != task.id]
            elif any(i.task.id == task.id and i.scene == scene for i in self._pending):
                return  # 同一個任務、同一種進度：合併（只講一次）
            self._pending.append(Item(task, scene, event.t, event.fact or task.fact or ""))

    @staticmethod
    def _scene(event: TaskEvent, task: Task) -> Optional[str]:
        kind = event.kind
        if kind in ("step_failed", "preflight_rejected"):
            return "progress" if event.salience >= 0.5 else None
        if kind == "slow":
            return "slow"
        if kind == "succeeded":
            return "result"
        if kind == "failed":
            return "failure"
        if kind == "empty":
            if task.origin == "agent":
                return "empty"
            return "unmet" if task.promised else None  # origin=chat 已經回過話：安靜結束；回話先承諾了 → unmet（承諾後到的由 attach_promise 補發）
        if kind == "unmet":
            return "unmet"
        return None  # created、queued、planned、step、replanning：不講；cancelled：前景的 cancelled 場景講過了

    def note_spoken(self, task_id: int) -> None:
        """前景 Chat 這一句的回話也算這個任務的一則旁白（節流用）"""
        with self._lock:
            self._said.setdefault(task_id, _Said()).last_t = self.clock()

    # ---- 旁白執行緒 ----
    def tick(self) -> int:
        """講一輪能講的；回傳送出的則數"""
        now = self.clock()
        with self._lock:
            self._pending = [i for i in self._pending if not (i.scene == "progress" and now - i.t > self.ttl_s)]
            if self.gate.busy:
                return 0
            outbox, self._outbox = self._outbox, []
            ready, talking = [], set()
            for i in sorted((i for i in self._pending if self._ready(i, now)), key=lambda i: i.t):
                if i.scene not in _TERMINAL_SCENES:  # 同一個任務一輪最多一則進度類，其餘留著等節流
                    if i.task.id in talking:
                        continue
                    talking.add(i.task.id)
                ready.append(i)
            batches = self._batches(ready)
            for b in batches:
                for i in b:
                    self._pending.remove(i)
                    self._said.setdefault(i.task.id, _Said()).scenes.add(i.scene)
        sent = sum(self._send(*o) for o in outbox)
        for b in batches:
            sent += self._narrate(b, now)
        return sent

    def _ready(self, item: Item, now: float) -> bool:
        if item.scene in _TERMINAL_SCENES:
            return True
        last = self._said.get(item.task.id, _Said()).last_t
        return last is None or now - last >= self.gap_s

    def _batches(self, ready: List[Item]) -> List[List[Item]]:
        """找不到、要轉述的工具結果各自一則；其餘依事件時間，相差 merge_s 內、不同任務的合成一則"""
        def alone(i: Item) -> bool:
            return self._direct(i) is not None or self._reply(i) is not None
        rest = sorted((i for i in ready if not alone(i)), key=lambda i: i.t)
        out: List[List[Item]] = []
        for i in rest:
            if out and i.t - out[-1][0].t <= self.merge_s and i.task.id not in {x.task.id for x in out[-1]}:
                out[-1].append(i)
            else:
                out.append([i])
        return [[i] for i in ready if alone(i)] + out

    @staticmethod
    def _direct(item: Item) -> Optional[str]:
        if item.scene == "empty" and item.task.extra.get("local_miss_reply"):
            return item.task.extra["local_miss_reply"]
        return None

    @staticmethod
    def _reply(item: Item) -> Optional[str]:
        """任務最後一步是 read_screen／web_answer：工具結果的原文，交給 Chat 當事實轉述（ADR 0042）"""
        return item.task.extra.get("reply") if item.scene == "result" else None

    def _narrate(self, batch: List[Item], now: float) -> int:
        tasks = [i.task for i in batch]
        if len(batch) == 1 and self._direct(batch[0]) is not None:
            return self._send(batch, batch[0].scene, self._direct(batch[0]), now)
        if len(batch) > 1:
            items = "；".join(f"「{i.task.intent}」{_MERGE_WORDS.get(i.scene, '有消息')}" + (f"：{i.fact}" if i.fact else "")
                             for i in batch)
            scene, kw = "merged", {"items": items}
        else:
            i = batch[0]
            scene = i.scene
            kw = {"fact": self._reply(i) or i.fact, "n": int(now - i.task.created_t), "utterance": i.task.intent,
                  "last_narration": i.task.last_narration}
        try:
            text = self.speak(scene, tasks, **kw)
        except Exception as e:  # speak 自己會處理 CloudError；這裡只防實作錯誤，旁白執行緒不能死
            self._log(f"⚠️ 旁白失敗（{type(e).__name__}: {e}）")
            text = None
        if not text:
            text = self._fixed(batch)
            if text is None:
                self._log(f"🔇 旁白沒有採用（{scene}，任務 {[t.id for t in tasks]}）")
                return 0
        return self._send(batch, scene, text, now)

    @staticmethod
    def _fixed(batch: List[Item]) -> Optional[str]:
        """Chat 失敗時：要轉述的工具結果送原文，其他終態送固定文字（結果一定要出現）；進度、slow、沒有事實的 empty 不送"""
        lines = []
        for i in batch:
            if (reply := Narrator._reply(i)) is not None:
                lines.append(reply)
            elif i.scene == "result":
                lines.append(f"{FIXED_OK}：{i.fact}" if i.fact else FIXED_OK)
            elif i.scene in ("failure", "unmet"):
                lines.append(f"{FIXED_FAIL}：{i.fact or i.task.intent}")
        return "；".join(lines) or None

    def _send(self, batch: List[Item], scene: str, text: str, now: float) -> int:
        if self.gate.busy:  # Chat 呼叫期間前景開口了：前景先講，這則下一輪再送
            with self._lock:
                self._outbox.append((batch, scene, text, now))
            return 0
        self.send({"type": "narration", "task_ids": [i.task.id for i in batch], "scene": scene, "text": text})
        with self._lock:
            for i in batch:
                i.task.last_narration = text
                self._said.setdefault(i.task.id, _Said()).last_t = now
        return 1
