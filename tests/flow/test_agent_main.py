"""主測試：Agent 整套三案例（計畫 docs/plans/active/v1_0_chat_agent.md §10.0；案例在 support/agent_main_cases.py）。
- 前提檢查：每句的 Fast Path 命中、守門、動作詞、任務意圖鎖在案例的 pre 欄位（不符時換句子，不改預期）
- M-nocloud：沒有雲端時，三案例每一句的回覆與工具呼叫等於現行版本的基線 fixtures/agent_main/nocloud_baseline.json（北極星）。
  基線只在實作前用現行程式錄一次：AGENT_MAIN_RECORD=1 pytest tests/flow/test_agent_main.py -k nocloud；之後只比對，要重錄先列差異給使用者確認
- M-off：有雲端（ScriptedCloud）的整套案例，v1.0 實作完成前 xfail
全部在 dry-run 測試環境（工具只記錄、底層安全網擋下並記錄），不動 Mac。"""
import json
import os
from pathlib import Path

import pytest

import mac_ai.router as r
from support.agent_main_cases import CASES, pre_check
from support.dry_run import dry_run
from support.llm import FakeLLM, tc

BASELINE = Path(__file__).resolve().parent.parent / "fixtures" / "agent_main" / "nocloud_baseline.json"
TEXT_TURNS = [t for turns in CASES.values() for t in turns if t.text]


@pytest.mark.parametrize("turn", TEXT_TURNS, ids=[t.id for t in TEXT_TURNS])
def test_pre_check_is_locked(turn):
    assert pre_check(turn.text) == turn.pre


def _local(turns):
    """假本機 LLM：依規劃請求 user 訊息的第一段（Slow Path 那段原句）回案例的 local；本機聊天不該發生"""
    plans = {t.pre.slow: t.local for t in turns if t.text and t.local is not None}

    def plan(messages):
        slow = messages[-1]["content"].split("\n\n", 1)[0]
        return [tc(n, a) for n, a in plans[slow]] or {"content": "（本機沒選工具）"}
    return FakeLLM(plan=plan, chat="本機聊天（不該發生）")


def run_nocloud(case: int, monkeypatch, front) -> list:
    turns = CASES[case]
    llm = _local(turns).install(monkeypatch)
    out = []
    with dry_run() as run:
        for t in (t for t in turns if t.text):
            front(t.front)
            start = len(run.calls)
            res = r.process_voice_command(t.text)
            out.append({"id": t.id, "text": t.text, "replies": res["replies"], "calls": [[n, a] for n, a in run.calls[start:]]})
        assert run.blocked == []  # G12：安全網沒有擋下任何真的 open／osascript／子程序／native
    assert llm.chats == []
    return out


@pytest.mark.parametrize("case", sorted(CASES))
def test_nocloud_matches_baseline(case, monkeypatch, front):
    got = run_nocloud(case, monkeypatch, front)
    if os.environ.get("AGENT_MAIN_RECORD") == "1":
        data = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
        data[str(case)] = got
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return
    assert got == json.loads(BASELINE.read_text(encoding="utf-8"))[str(case)]


@pytest.mark.xfail(strict=True, reason="2026-12-11：v1.0 前景 Chat＋背景 Agent 尚未實作（計畫 §9 第 8 步拿掉）")
@pytest.mark.parametrize("case", sorted(CASES))
def test_main_case_with_scripted_cloud(case):
    from mac_ai.router import task_runner  # noqa: F401  第 6 步才有
    raise NotImplementedError
