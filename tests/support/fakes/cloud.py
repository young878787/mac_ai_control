"""假雲端的共用工具：測試用金鑰、組 tool_call、把劇本轉成 message、禁止走到 slow 段的捷徑"""
import json

import pytest

from mac_ai.router import pipeline
from mac_ai.router.llm import cloud_client

KEY = "sk-TEST-7f3a9c"  # 測試用金鑰（不得出現在任何輸出、紀錄、子程序環境）


def tc(name, args=None):
    """一個 tool_call。args 給 dict 會轉成 JSON 字串；給字串則原樣放入（測畸形參數時用）"""
    if args is None:
        args = {}
    return {"type": "function", "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}


def message(value):
    """把回覆來源轉成 message：dict 原樣、tool_call 清單 → {"tool_calls"}、字串 → {"content"}"""
    if isinstance(value, list):
        return {"tool_calls": value}
    if isinstance(value, str):
        return {"content": value}
    return value


def forbid_cloud(monkeypatch, why="不應走到 slow 段或呼叫雲端"):
    """任何一段走到 Chat／Agent（有沒有雲端都算）、本機 0 筆轉交，或送出雲端請求，都讓測試失敗（Fast Path、本機搜尋等不該問模型的路徑）"""
    def fail(*a, **k):
        pytest.fail(why)
    monkeypatch.setattr(cloud_client, "_post", fail)
    for name in ("_slow_segment", "execute_slow_path", "local_miss_reply"):
        monkeypatch.setattr(pipeline, name, fail)
