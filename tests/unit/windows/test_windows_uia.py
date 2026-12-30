"""Windows 的常用功能：按鍵白名單、送鍵前的確認、一句話到按鍵（假的 user32／advapi32，兩個平台都能跑）"""
import ctypes
import json

import pytest

from mac_ai.config import LEXICON_PATH
from mac_ai.router.osapi import front as os_front
from mac_ai.router.pipeline import process_voice_command
from mac_ai.router.text import context, lexicon
from mac_ai.router.windows import front, uia

NAMES = {0x11: "ctrl", 0x10: "shift", 0x12: "alt", 0x25: "left", 0x27: "right", 0x21: "pageup", 0x22: "pagedown", 0x24: "home",
         0x7A: "F11", 0xBB: "=", 0xBD: "-", 0xC0: "`"}
WT = r"C:\Program Files\WindowsApps\Microsoft.WindowsTerminal_1.25.3551.0_x64__8wekyb3d8bbwe\WindowsTerminal.exe"
SHORTCUTS = json.loads(LEXICON_PATH.read_text(encoding="utf-8"))["app_shortcuts"]


class Keyboard:
    """假的 Windows：sent＝送出的 (鍵, 按下／放開)；level＝目標的完整性等級；now＝目前最前面的視窗"""

    def __init__(self, monkeypatch):
        self.sent, self.held, self.level, self.accept, self.log = [], set(), 0x2000, None, []
        self.lang, self.ime = 0x0404, {0x5: 1, 0x1: 0}  # 注音鍵盤、英數模式
        self.now, self.closes, self.exe = None, True, WT
        monkeypatch.setattr(uia, "_user32", lambda: self)
        monkeypatch.setattr(uia, "_imm32", lambda: self)
        monkeypatch.setattr(uia, "_own_pid", lambda: 1)
        monkeypatch.setattr(uia, "_integrity", lambda pid: 0x2000 if pid == 1 else self.level)
        monkeypatch.setattr(uia, "_CLOSE_WAIT_S", 0.0)
        monkeypatch.setattr(front, "exe_path", lambda pid: self.exe)
        monkeypatch.setattr(front, "minimize", lambda h: self.log.append(("minimize", h)) or True)
        monkeypatch.setattr(front, "request_close", lambda h: self.log.append(("close", h)) or "")
        monkeypatch.setattr(front, "is_open", lambda h: not self.closes)
        self.chat_focused = False  # 聊天室有鍵盤焦點：對象仍是 now，但按鍵會打進聊天室
        monkeypatch.setattr(front, "reach", lambda h: not self.chat_focused)
        monkeypatch.setattr(front, "is_front", lambda h: not self.chat_focused)
        monkeypatch.setattr(os_front, "read_front", lambda: self.now)

    def focus(self, app, window=70):
        self.now = context.FrontContext(app, lexicon.APP_KIND.get(app, "other"), 7, window)

    def SendInput(self, n, events, size):
        assert size == ctypes.sizeof(uia._Input)
        count = n if self.accept is None else min(self.accept, n)
        self.sent += [(NAMES.get(e.u.key.vk) or chr(e.u.key.vk), "up" if e.u.key.flags & 2 else "down") for e in events[:count]]
        self.accept = None
        return count

    def GetAsyncKeyState(self, vk):
        return -0x8000 if vk in self.held else 0

    def MapVirtualKeyW(self, vk, kind):
        return 1

    def GetWindowThreadProcessId(self, hwnd, ref):
        return 9

    def GetKeyboardLayout(self, thread):
        return self.lang

    def ImmGetDefaultIMEWnd(self, hwnd):
        return 99

    def SendMessageTimeoutW(self, hwnd, msg, what, zero, flags, ms, ref):
        if self.ime is None:
            return 0
        ref._obj.value = self.ime[what]
        return 1

    def combos(self):
        return "+".join(k for k, d in self.sent if d == "down")


@pytest.fixture
def kb(monkeypatch, windows):
    return Keyboard(monkeypatch)


def say(text):
    steps = process_voice_command(text)["steps"]
    assert len(steps) == 1
    return steps[0]["logs"][0]


# ---------- B7 非媒體 16 項：一句話 → 路由 → front_action → 按鍵或視窗操作 ----------
CHROME, EDGE, VSCODE, CURSOR, TERMINAL = "Google Chrome", "Microsoft Edge", "Visual Studio Code", "Cursor", "Terminal"
B7 = [
    ("關閉視窗", CHROME, ("close", 70)), ("最小化", VSCODE, ("minimize", 70)),
    ("開新視窗", CHROME, "ctrl+N"), ("開新視窗", VSCODE, "ctrl+shift+N"), ("開新視窗", CURSOR, "ctrl+shift+N"),
    ("全螢幕", CHROME, "F11"), ("離開全螢幕", VSCODE, "F11"), ("全螢幕", TERMINAL, "F11"),
    ("放大", CHROME, "ctrl+="), ("縮小", CURSOR, "ctrl+-"),
    ("上一頁", CHROME, "alt+left"), ("下一頁", EDGE, "alt+right"), ("回到頂端", CHROME, "ctrl+home"),
    ("往下捲", EDGE, "pagedown"), ("往上捲", CHROME, "pageup"),
    ("開終端機", VSCODE, "ctrl+`"), ("關掉終端機", CURSOR, "ctrl+`"), ("側邊欄", VSCODE, "ctrl+B"), ("存檔", CURSOR, "ctrl+S"),
    ("新分頁", TERMINAL, "ctrl+shift+T"), ("清除畫面", TERMINAL, "ctrl+shift+K"),
]


@pytest.mark.parametrize("text, app, want", B7, ids=[f"{t}@{a}" for t, a, _ in B7])
def test_spoken_shortcuts_three_times(kb, text, app, want):
    kb.focus(app)
    for _ in range(3):
        kb.sent.clear()
        kb.log.clear()
        assert say(text).startswith(f"✅ {lexicon.app_label(app)}：")
        if isinstance(want, tuple):
            assert kb.log == [want] and kb.sent == []
        else:
            assert kb.combos() == want and kb.log == []
            keys = [k for k, d in kb.sent if d == "down"]
            assert [k for k, d in kb.sent if d == "up"] == keys[::-1]  # 按下的都放開，順序相反


def test_b7_covers_every_non_media_shortcut(kb):
    media = {"play_pause", "next_track", "prev_track"}
    spoken = {context.SHORTCUT_PHRASES.get(lexicon._compact(t), "terminal_new_tab") for t, _, _ in B7}
    assert spoken == set(context.SHORTCUTS) - media


@pytest.mark.parametrize("text, app", [("全螢幕", "LINE"), ("上一頁", "Finder"), ("存檔", CHROME), ("清除畫面", CHROME)])
def test_unsupported_app_gets_a_warning_and_no_keys(kb, text, app):
    kb.focus(app)
    log = say(text)
    assert log.startswith(f"⚠️ 目前最前面的是 {lexicon.app_label(app)}") and kb.sent == [] and kb.log == []


# ---------- B8 與送鍵前的確認：任何一項不確定都不送，也不回 ✅ ----------
@pytest.mark.parametrize("level", [0x3000, None])
@pytest.mark.parametrize("text", ["往下捲", "關閉視窗", "最小化"])
def test_higher_privilege_window_is_left_alone(kb, text, level):
    kb.focus(CHROME)
    kb.level = level
    assert say(text).startswith("⚠️ Google Chrome 的權限比助手高") and kb.sent == [] and kb.log == []


@pytest.mark.parametrize("pid, window", [(7, 71), (8, 70)])  # 同程序的另一個視窗、另一個程序
@pytest.mark.parametrize("text", ["往下捲", "關閉視窗", "最小化"])
def test_nothing_happens_when_the_front_window_changed(kb, monkeypatch, text, pid, window):
    kb.focus(CHROME)
    first, later = kb.now, context.FrontContext(CHROME, "browser", pid, window)
    reads = iter([first])
    monkeypatch.setattr(os_front, "read_front", lambda: next(reads, later))
    assert say(text).startswith("❌ 最前面的") and kb.sent == [] and kb.log == []


def test_keys_are_never_typed_into_the_own_chat_window(kb, monkeypatch):
    monkeypatch.setattr(front, "read_front", lambda: kb.now)  # 分頁操作直接讀這裡
    kb.focus(CHROME)
    kb.chat_focused = True
    for text in ("往下捲", "上一頁", "重新整理", "開新分頁"):
        assert say(text).startswith("⚠️ 沒辦法把焦點切回 Google Chrome"), text
    assert kb.sent == []
    assert say("最小化").startswith("✅") and say("關閉視窗").startswith("✅")  # 對視窗編號下指令，不需要焦點
    assert kb.log == [("minimize", 70), ("close", 70)] and kb.sent == []


def test_focus_taken_back_by_the_chat_window_at_the_last_moment_blocks_the_key(kb, monkeypatch):
    kb.focus(CHROME)
    monkeypatch.setattr(front, "is_front", lambda h: False)
    assert say("往下捲").startswith("❌ 最前面的") and kb.sent == []


def test_held_modifier_blocks_the_key(kb):
    kb.focus(CHROME)
    kb.held = {0x12}
    assert say("往下捲").startswith("⚠️ 你正按著") and kb.sent == []


@pytest.mark.parametrize("lang, ime, sends", [
    (0x0404, {0x5: 1, 0x1: 1}, False),  # 注音、中文模式
    (0x0404, None, False),              # 注音、讀不到狀態
    (0x0404, {0x5: 1, 0x1: 0}, True),   # 注音鍵盤、英數模式
    (0x0404, {0x5: 0, 0x1: 1}, True),   # 輸入法關著
    (0x0409, None, True),               # 英文鍵盤
])
def test_backtick_is_not_sent_while_the_ime_is_typing_chinese(kb, lang, ime, sends):
    kb.focus(VSCODE)
    kb.lang, kb.ime = lang, ime
    log = say("開終端機")
    assert log.startswith("✅") == sends and bool(kb.sent) == sends and (sends or "注音" in log)
    kb.sent.clear()
    assert say("存檔").startswith("✅") and kb.combos() == "ctrl+S"  # Ctrl＋字母不經過輸入法


@pytest.mark.parametrize("exe", ["", r"C:\tools\WindowsTerminal.exe", WT.replace("1.25.3551", "1.23.10353")])
def test_clear_needs_a_terminal_version_known_to_have_the_shortcut(kb, exe):
    kb.focus(TERMINAL)
    kb.exe = exe
    assert say("清除畫面").startswith("⚠️ 這個版本") and kb.sent == []


def test_partly_accepted_keys_are_released(kb):
    kb.focus(CHROME)
    kb.accept = 1  # 只送進 Ctrl 按下
    assert say("放大").startswith("❌") and ("ctrl", "up") in kb.sent


def test_window_that_stays_open_is_not_reported_as_closed(kb):
    kb.focus("Notes")
    kb.closes = False
    log = say("關閉視窗")
    assert log.startswith("⚠️") and "存檔" in log and kb.log == [("close", 70)]


# ---------- 白名單 ----------
@pytest.mark.parametrize("keys", [
    ["alt", "F4"], ["F4"], ["win", "D"], ["win"], ["delete"], ["ctrl", "delete"], ["ctrl", "Q"], ["ctrl", "shift", "Q"], ["A"], ["shift", "A"], ["`"],
    ["enter"], ["ctrl", "alt", "home"], ["alt", "home"], ["shift", "pagedown"], ["ctrl"], [], ["ctrl", "ctrl", "A"], ["alt", "F11"],
])
def test_keys_outside_the_whitelist_are_never_sent(kb, keys):
    kb.focus(CHROME)
    assert uia.run_binding(kb.now, {"keys": keys}, lambda: True) == ("error", "按鍵") and kb.sent == []


def test_every_windows_binding_in_the_lexicon_is_allowed():
    for entry in SHORTCUTS:
        assert set(entry["windows"]) <= {"bindings", "scope"}, entry["id"]
        for b in entry["windows"]["bindings"]:
            assert b.get("window", "close") in {"close", "minimize"} and ("keys" in b) != ("window" in b), (entry["id"], b)
            assert "keys" not in b or uia._codes(b["keys"]), (entry["id"], b)
