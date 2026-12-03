"""對話記憶（ADR 0037）：25 輪上限、程式執行期間不過期、「它」的對象只看 60 秒內的輪。純記憶體、假時鐘"""
from mac_ai import config
from mac_ai.router import memory
from support.clock import Clock

SAFARI = [("control_mac_app", {"app_name": "Safari", "action": "open"}, True)]


def test_defaults_are_25_turns_and_a_60_second_target_window():
    assert config.MEMORY_TURNS == 25 and memory.STORE.turns == 25 and memory.STORE.target_s == config.WAKE_SESSION_S == 60.0


def test_26th_turn_pushes_out_the_first():
    m = memory.MemoryStore(clock=Clock(0.0))
    for i in range(26):
        m.add(f"第{i}句", [], [])
    assert [t["user"] for t in m.recent()] == [f"第{i}句" for i in range(1, 26)]


def test_memory_never_expires_while_running():
    now = Clock(0.0)
    m = memory.MemoryStore(clock=now)
    m.add("打開 Safari", SAFARI, [])
    now.now += 3600
    assert [t["user"] for t in m.recent()] == ["打開 Safari"] and 'seconds_ago="3600"' in m.render()


def test_targets_only_look_at_the_last_60_seconds():
    now = Clock(0.0)
    m = memory.MemoryStore(clock=now)
    m.add("打開 Safari", SAFARI, [])
    now.now += 60
    assert m.targets() == {"Safari"}
    now.now += 1  # 61 秒後：對象沒了，記憶還在
    assert m.targets() == set() and len(m.recent()) == 1
    m.add("打開小算盤", [("control_mac_app", {"app_name": "Calculator", "action": "open"}, True)], [])
    assert m.targets() == {"Calculator"}  # 只有 60 秒內的那一輪


def test_clear_empties_everything():
    m = memory.MemoryStore(clock=Clock(0.0))
    m.add("打開 Safari", SAFARI, [])
    m.clear()
    assert m.recent() == [] and m.targets() == set() and m.render() is None
