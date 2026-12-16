"""背景任務的測試工具（計畫 §10.1）：ManualRunner＝同一個 TaskRunner，但 AgentPool 與旁白不起執行緒；
測試呼叫 runner.step()／runner.narrate(now) 推進，時鐘是假的（support.clock.Clock）。events 依序記下所有送 UI 的事件。

    runner = ManualRunner(plan=..., execute=...)
    task = runner.launch("幫我查天氣", web=True)
    runner.run()              # 推進到沒有進行中的任務
    runner.narrate(now=200)   # 時鐘撥到 200 再講一輪旁白
    runner.step_only(task)    # 只推進這一個任務（其他進行中的停著）
"""
from typing import List, Optional

from mac_ai.router.task_runner import TaskRunner
from support.clock import Clock


class ManualRunner(TaskRunner):
    def __init__(self, clock: Optional[Clock] = None, **kw):
        self.fake_clock = clock or Clock()
        self.events: List[dict] = []
        kw.setdefault("emit", self.events.append)
        super().__init__(clock=self.fake_clock, threaded=False, **kw)

    def narrate(self, now: Optional[float] = None) -> int:
        if now is not None:
            self.fake_clock.now = now
        return super().narrate()

    def run(self, limit: int = 50) -> int:
        """一直 step() 到沒有進行中的任務（排隊的會接著開始）；回傳 step() 次數。limit 防無窮迴圈"""
        for n in range(limit):
            if not self.step():
                return n
        raise AssertionError(f"{limit} 次 step() 後還有任務在跑")

    def step_only(self, task) -> int:
        """只推進這一個任務一次（其他進行中的任務不動），收尾同 step()：結束或停在 awaiting 就放掉位置、awaiting 記成待確認的提議"""
        with self._lock:
            others = [t for t in self._running if t is not task]
            self._running[:] = [t for t in self._running if t is task]
        try:
            return self.step()
        finally:
            with self._lock:
                self._running[:0] = others

    def of(self, kind: str) -> List[dict]:
        return [e for e in self.events if e.get("type") == kind]

    def finish(self) -> List[str]:
        """背景跑完：推進到沒有進行中的任務、講一輪旁白；回傳全部旁白文字（舊→新）"""
        self.run()
        self.narrate()
        return [e["text"] for e in self.of("narration")]

    @property
    def tasks(self) -> list:
        """建立過、還沒被 forget_done 丟掉的任務（舊→新）"""
        return sorted(self.tm._tasks.values(), key=lambda t: t.id)
