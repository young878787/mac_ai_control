"""Windows 版的提示詞與工具描述（ADR 0047）：只差 prompt-spec.md §1.1 列出的平台用語，逐字穩定；依平台選用；App 名稱對得回詞庫"""
import hashlib
import json

import pytest

from mac_ai import config
from mac_ai.router.llm import cloud_client as cc, tools, windows_prompts as win
from mac_ai.router.llm.tools import validate_tool_call

# 有意改 Windows 版時更新；字數只能往下調（紅線 2「不增大」），放寬先問使用者
WINDOWS_TOOLS_SHA256 = "9da025f26711a776508d6e1a84b63fe819c8716863493e3bfa427d7caa619941"
WINDOWS_TOOLS_MAX_CHARS = 2303
PAIRS = [
    ("AGENT", lambda: cc.AGENT_SYSTEM_PROMPT, lambda: win.WINDOWS_AGENT_SYSTEM_PROMPT),
    ("CHAT", lambda: cc.CHAT_SYSTEM_PROMPT, lambda: win.WINDOWS_CHAT_SYSTEM_PROMPT),
    ("CLOUD", lambda: cc.CLOUD_SYSTEM_PROMPT, lambda: win.WINDOWS_CLOUD_SYSTEM_PROMPT),
    ("VISION", lambda: cc.CLOUD_VISION_SYSTEM_PROMPT, lambda: win.WINDOWS_CLOUD_VISION_SYSTEM_PROMPT),
    ("TOOLS", lambda: _dump(tools.TOOLS_SCHEMA), lambda: _dump(win.WINDOWS_TOOLS_SCHEMA)),
    ("SPLIT", lambda: _dump(cc.AGENT_SPLIT_TOOLS), lambda: _dump(win.WINDOWS_AGENT_SPLIT_TOOLS)),
    ("CLOUD_TOOLS", lambda: _dump(cc.CLOUD_TOOLS), lambda: _dump(cc.WINDOWS_CLOUD_TOOLS)),
]


def _dump(x) -> str:
    return json.dumps(x, ensure_ascii=False)


def _words():
    """prompt-spec.md §1.1 的差異表"""
    text = (config.ROOT / "docs" / "guides" / "prompt-spec.md").read_text(encoding="utf-8").split("### 1.1", 1)[1].split("\n## ", 1)[0]
    rows = [[c.strip() for c in line.strip("|").split("|")] for line in text.splitlines() if line.startswith("|")]
    return rows[2:]


@pytest.mark.parametrize("name, mac, windows", PAIRS, ids=[p[0] for p in PAIRS])
def test_windows_text_differs_only_in_the_documented_platform_words(name, mac, windows):
    want = mac()
    for a, b in _words():
        want = want.replace(a, b)
    assert windows() == want != mac()
    assert not any(w in windows() for w in ("macOS", "Mac ", "Safari", "Finder", "Dock"))


def test_every_documented_word_is_used():
    everything = "".join(mac() for _, mac, _ in PAIRS)
    assert len(_words()) == 7 and all(a in everything for a, _ in _words())


def test_windows_tools_are_byte_stable_and_do_not_grow():
    assert hashlib.sha256(json.dumps(win.WINDOWS_TOOLS_SCHEMA).encode()).hexdigest() == WINDOWS_TOOLS_SHA256
    assert len(_dump(win.WINDOWS_TOOLS_SCHEMA)) <= WINDOWS_TOOLS_MAX_CHARS


def _shape(x):
    if isinstance(x, dict):
        return {k: _shape(v) for k, v in x.items() if k != "description" or not isinstance(v, str)}
    return [_shape(v) for v in x] if isinstance(x, list) else x


@pytest.mark.parametrize("web", [True, False])
@pytest.mark.parametrize("origin", ["agent", "chat"])
def test_both_platforms_have_the_same_tools_and_parameters(monkeypatch, web, origin):
    """名稱、參數、enum、必填都一樣：validate_tool_call 只有一套"""
    mac = cc.agent_tools(web, origin)
    monkeypatch.setattr(config, "WINDOWS", True)
    windows = cc.agent_tools(web, origin)
    assert _shape(mac) == _shape(windows) and mac != windows


def test_the_platform_picks_the_prompt(monkeypatch):
    picks = (cc.agent_prompt, cc.chat_prompt, cc.answer_prompt, cc.vision_prompt)
    assert [f() for f in picks] == [cc.AGENT_SYSTEM_PROMPT, cc.CHAT_SYSTEM_PROMPT, cc.CLOUD_SYSTEM_PROMPT, cc.CLOUD_VISION_SYSTEM_PROMPT]
    monkeypatch.setattr(config, "WINDOWS", True)
    assert [f() for f in picks] == [win.WINDOWS_AGENT_SYSTEM_PROMPT, win.WINDOWS_CHAT_SYSTEM_PROMPT, win.WINDOWS_CLOUD_SYSTEM_PROMPT,
                                    win.WINDOWS_CLOUD_VISION_SYSTEM_PROMPT]
    assert all(f() is f() for f in picks)  # 每次都是同一份常數，前綴不變
    assert cc.web_answer_messages("x", [], "2026-12-27")[0]["content"] == win.WINDOWS_CLOUD_SYSTEM_PROMPT


@pytest.mark.parametrize("name, app", [
    ("Notepad", "Notes"), ("File Explorer", "Finder"), ("Windows Terminal", "Terminal"), ("Settings", "System Settings"), ("Calculator", "Calculator"),
    ("記事本", "Notes"), ("Notes", "Notes"), ("Apple Music", "Music"), ("Google Chrome", "Google Chrome"),
])
def test_windows_app_names_from_the_model_become_standard_names(windows, name, app):
    """中文版 Windows 的開始功能表是「記事本」：已安裝清單裡沒有 Notepad，要靠詞庫對應"""
    assert validate_tool_call("control_mac_app", {"app_name": name, "action": "open"}) == ({"app_name": app, "action": "open"}, None)


def test_made_up_names_are_still_rejected_on_windows(windows):
    for name in ("Notepad Ultra", "cmd.exe", r"C:\\Windows\\System32\\calc.exe", "TextEdit"):
        assert validate_tool_call("control_mac_app", {"app_name": name, "action": "open"})[0] is None, name


def test_windows_names_are_not_accepted_on_macos():
    assert validate_tool_call("control_mac_app", {"app_name": "Notepad", "action": "open"})[0] is None
