"""對話記憶（ADR 0037）：25 輪上限、程式執行期間不過期、「它」的對象只看 60 秒內的輪。純記憶體、假時鐘"""
from mac_ai import config
from mac_ai.router.chat import memory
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
    assert [t["user"] for t in m.recent()] == ["打開 Safari"]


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
    assert m.recent() == [] and m.targets() == set()


# ---------- 雙軌隔離（計畫 v1_0_chat_agent §4.1、T5）----------
def test_chat_turns_keep_the_last_six_and_are_separate_from_actions():
    m = memory.MemoryStore(clock=Clock(0.0))
    for i in range(8):
        m.add_chat_turn(f"說{i}", f"回{i}")
    m.add_action("打開 Safari", SAFARI)
    assert [t["user_text"] for t in m.chat_turns()] == [f"說{i}" for i in range(2, 8)]
    assert [a["intent"] for a in m.action_history()] == ["打開 Safari"]
    assert all("chat_reply" not in a for a in m.action_history()) and all("calls" not in t for t in m.chat_turns())


def test_action_history_keeps_six_and_expires_after_its_ttl():
    now = Clock(0.0)
    m = memory.MemoryStore(clock=now, action_ttl_s=600.0)
    for i in range(8):
        m.add_action(f"動作{i}", SAFARI, fact_summary=f"事實{i}", origin="task")
    assert [a["intent"] for a in m.action_history()] == [f"動作{i}" for i in range(2, 8)]
    assert m.action_history()[-1] | {"t": 0} == {"t": 0, "intent": "動作7", "calls": SAFARI, "fact_summary": "事實7",
                                                  "status": "ok", "origin": "task"}
    now.now += 601
    assert m.action_history() == [] and m.chat_turns() == []


def test_action_history_drops_arguments_of_tools_outside_the_schema():
    m = memory.MemoryStore(clock=Clock(0.0))
    m.add_action("找報告", [("context_search", {"query": "x"}, True), ("front_action", {"action": "next_tab"}, True)])
    assert m.action_history()[0]["calls"] == [("context_search", {}, True), ("front_action", {"action": "next_tab"}, True)]


def test_clear_empties_both_tracks():
    m = memory.MemoryStore(clock=Clock(0.0))
    m.add_chat_turn("嗨", "哼")
    m.add_action("打開 Safari", SAFARI)
    m.clear()
    assert m.chat_turns() == [] and m.action_history() == []


def test_concurrent_writes_lose_nothing():
    import threading
    m = memory.MemoryStore(clock=Clock(0.0), chat_turns=1000, actions=1000)

    def write(k):
        for i in range(250):
            m.add_chat_turn(f"{k}-{i}", "r")
            m.add_action(f"{k}-{i}", [])

    threads = [threading.Thread(target=write, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(m.chat_turns()) == 1000 and len(m.action_history()) == 1000
    assert len({t["user_text"] for t in m.chat_turns()}) == 1000


def test_render_agent_skips_the_launching_sentence_already_in_the_chat_track():
    m = memory.MemoryStore(clock=lambda: 10.0)
    m.add_chat_turn("今天好累", "哼")
    m.add_chat_turn("幫我弄個讀書環境", "好啦")  # 前景 Chat 比 Agent 規劃先寫進對話軌
    text = m.render_agent(user_turns=1, skip="幫我弄個讀書環境")
    assert "今天好累" in text and "讀書環境" not in text
