"""背景任務的生命週期測試共用（計畫 docs/plans/active/2026-12-15-chat-agent-handoff.md §6.2）：前景與背景的工具都換成記錄器，本機規劃的假模型。"""
import pytest

from mac_ai.router import pipeline, slow_path
from support.fakes.llm import FakeLLM


class Ran(list):
    """執行過的 (工具, 參數)，前景與背景都記（chat_reply 只是回話的標記，不記）。
    fail：這些工具回 ❌；during：{工具: callable()}，執行這個工具時先呼叫（模擬步驟執行中發生的事）"""

    def __init__(self):
        super().__init__()
        self.fail, self.during = set(), {}

    @property
    def names(self):
        return [n for n, _ in self]


@pytest.fixture
def ran(monkeypatch):
    calls = Ran()

    def fake(name, args, ctx):
        if name in calls.during:
            calls.during.pop(name)()
        if name != "chat_reply":
            calls.append((name, dict(args)))
        ctx.calls.append((name, dict(args), name not in calls.fail))
        return f"❌ {name} 失敗" if name in calls.fail else f"✅ {name}"
    monkeypatch.setattr(pipeline, "run_tool", fake)
    monkeypatch.setattr(slow_path, "run_tool", fake)
    return calls


@pytest.fixture
def silent(monkeypatch):
    """本機規劃沒選任何工具（有雲端時升級）"""
    return FakeLLM(plan={"content": "嗯"}, chat="不該出現").install(monkeypatch)
