"""Windows 的前景讀取與視窗列舉（假的 user32／kernel32／dwmapi，兩個平台都能跑）"""
import contextlib
import types

import pytest

from mac_ai import config
from mac_ai.router.text.context import FrontContext
from mac_ai.router.windows import front

OWN = str(config.ROOT / "desktop" / "node_modules" / "electron" / "dist" / "electron.exe")
TOOL, TOPMOST = 0x80, 0x8
STORE_HOST = r"C:\Windows\System32\ApplicationFrameHost.exe"


class FakeOs:
    """windows：hwnd → {pid, cls, title, visible, owner, ex, cloaked, children}（依 Z 順序）；exes：pid → 執行檔路徑"""

    def __init__(self):
        self.windows, self.exes, self.front, self.open_handles = {}, {}, 0, 0

    def add(self, hwnd, pid, exe="", cls="Win", title="", **kw):
        self.windows[hwnd] = {"pid": pid, "cls": cls, "title": title, "visible": True, "owner": 0, "ex": 0, "cloaked": 0, "children": [], **kw}
        if exe:
            self.exes[pid] = exe

    # user32
    def GetForegroundWindow(self):
        return self.front

    def GetWindowThreadProcessId(self, hwnd, ref):
        ref._obj.value = self.windows.get(hwnd, {}).get("pid", 0)

    def GetClassNameW(self, hwnd, buf, n):
        buf.value = self.windows[hwnd]["cls"]

    def GetWindowTextW(self, hwnd, buf, n):
        buf.value = self.windows[hwnd]["title"]

    def EnumWindows(self, visit, _):
        for h in [h for h, w in self.windows.items() if not w.get("child")]:
            if not visit(h, 0):
                break

    def EnumChildWindows(self, hwnd, visit, _):
        for h in self.windows[hwnd]["children"]:
            if not visit(h, 0):
                break

    def IsWindowVisible(self, hwnd):
        return self.windows[hwnd]["visible"]

    def GetWindow(self, hwnd, _):
        return self.windows[hwnd]["owner"]

    def GetWindowLongW(self, hwnd, _):
        return self.windows[hwnd]["ex"]

    def IsIconic(self, hwnd):
        return self.windows[hwnd].get("iconic", False)

    def IsWindowEnabled(self, hwnd):
        return self.windows[hwnd].get("enabled", True)

    # dwmapi
    def DwmGetWindowAttribute(self, hwnd, _, ref, size):
        ref._obj.value = self.windows[hwnd]["cloaked"]

    # kernel32
    def OpenProcess(self, access, inherit, pid):
        self.open_handles += pid in self.exes
        return pid if pid in self.exes else 0

    def QueryFullProcessImageNameW(self, handle, flags, buf, size):
        buf.value = self.exes[handle]
        return 1

    def CloseHandle(self, handle):
        self.open_handles -= 1


@pytest.fixture
def fake(monkeypatch):
    os_ = FakeOs()
    for name in ("_user32", "_kernel32", "_dwmapi"):
        monkeypatch.setattr(front, name, lambda: os_)
    monkeypatch.setattr(front, "_start_exes", {})
    yield os_
    assert os_.open_handles == 0  # 開過的行程代碼都關掉


@pytest.mark.parametrize("exe, app, kind", [
    (r"C:\Program Files\Google\Chrome\Application\chrome.exe", "Google Chrome", "browser"),
    (r"D:\Apps\CODE.EXE", "Visual Studio Code", "editor"),  # 不分大小寫
    (r"C:\Windows\explorer.exe", "Finder", "other"),
    (r"C:\X\WindowsTerminal.exe", "Terminal", "other"),
    (r"C:\X\沒在詞庫.exe", "沒在詞庫", "other"),
])
def test_read_front_maps_the_executable_to_the_canonical_name(fake, exe, app, kind):
    fake.add(11, 900, exe.replace("\\", "/") if config.sys.platform != "win32" else exe)
    fake.front = 11
    assert front.read_front() == FrontContext(app, kind, 900, 11)


def test_read_front_uses_the_start_menu_name_for_apps_outside_the_lexicon(fake):
    front.learn_names({"/x/pt.exe": "Paint Tool"})
    fake.add(11, 900, "/x/pt.exe")
    fake.front = 11
    assert front.read_front().app == "Paint Tool"


def test_store_app_resolves_to_the_real_process(fake):
    fake.add(11, 900, STORE_HOST.replace("\\", "/"), cls="ApplicationFrameWindow", children=[12, 13])
    fake.add(12, 900, cls="ApplicationFrameInputSinkWindow", child=True)
    fake.add(13, 901, "/x/CalculatorApp.exe", cls="Windows.UI.Core.CoreWindow", child=True)
    fake.front = 11
    assert front.read_front() == FrontContext("Calculator", "other", 901, 11)


@pytest.mark.parametrize("cls", ["Progman", "WorkerW", "Shell_TrayWnd"])
def test_desktop_and_taskbar_are_not_a_front_app(fake, cls):
    """對桌面送關閉視窗會跳出關機對話框：不可當成檔案總管"""
    fake.add(11, 900, "/w/explorer.exe", cls=cls)
    fake.front = 11
    assert front.read_front() is None and front.windows() == []


def test_unreadable_front_is_none(fake, monkeypatch):
    assert front.read_front() is None  # 沒有前景視窗
    fake.add(11, 900)
    fake.front = 11
    assert front.read_front() is None  # 讀不到執行檔（權限不足）
    fake.exes[900] = OWN
    assert front.read_front() is None  # 只有自己的桌面角色，沒有別的視窗

    def boom():
        raise OSError("壞了")
    monkeypatch.setattr(front, "foreground", boom)
    assert front.read_front() is None


# ---------- 最前面是助手自己的視窗（在聊天室或輸入框打字）：對象是它後面使用者原本的視窗 ----------
def _own_in_front(fake):
    fake.add(1, 10, OWN, title="聊天室", ex=TOOL | TOPMOST)
    fake.add(2, 10, OWN, title="角色", ex=TOPMOST)  # 就算沒有工具視窗樣式也要跳過
    fake.front = 1


def test_own_window_in_front_points_to_the_window_behind_it(fake):
    _own_in_front(fake)
    fake.add(3, 20, "/w/explorer.exe", cls="Shell_TrayWnd", ex=TOPMOST)
    fake.add(4, 30, "/a/chrome.exe", iconic=True)
    fake.add(5, 40, "/a/Code.exe")
    fake.add(6, 30, "/a/chrome.exe")
    assert front.read_front() == FrontContext("Visual Studio Code", "editor", 40, 5)


@pytest.mark.parametrize("over", [
    {"ex": TOPMOST},      # 子母畫面、工作管理員：看不出使用者在用哪一個
    {"enabled": False},   # 被自己的對話框（存檔、確認）擋著
    {"exe": ""},          # 讀不到執行檔（權限較高）：不可跳過它去動更後面的
    {"iconic": True},     # 只剩縮到最小的
])
def test_unsure_window_behind_the_own_window_is_none(fake, over):
    _own_in_front(fake)
    fake.add(3, 20, **{"exe": "/a/chrome.exe", **over})
    if "iconic" not in over:
        fake.add(4, 30, "/a/Code.exe")
    assert front.read_front() is None


def test_console_of_the_assistant_is_not_the_chat_window(fake):
    """從 .venv 直接開的主控台也在專案目錄底下：點著它說「關閉視窗」不可關掉後面的 App，也不可跳過它"""
    _own_in_front(fake)
    fake.add(3, 20, str(config.ROOT / ".venv" / "Scripts" / "python.exe"), cls="ConsoleWindowClass")
    fake.add(4, 30, "/a/chrome.exe")
    assert front.read_front() is None
    fake.front = 3
    assert front.read_front() is None


def test_other_app_in_front_never_looks_behind(fake):
    fake.add(1, 10, OWN, ex=TOOL | TOPMOST)
    fake.add(2, 20, "/w/explorer.exe", cls="Shell_TrayWnd", ex=TOPMOST)
    fake.add(3, 30, "/a/chrome.exe")
    fake.add(4, 40, "/a/Taskmgr.exe", ex=TOPMOST)
    fake.front = 2
    assert front.read_front() is None  # 使用者點了工作列：維持讀不到
    fake.front = 4
    assert front.read_front().window == 4  # 置頂視窗自己在最前面照常使用


def test_host_is_read_from_the_window_behind_the_own_window(fake, monkeypatch):
    _own_in_front(fake)
    fake.add(3, 20, "/a/chrome.exe")
    monkeypatch.setattr(front, "com", contextlib.nullcontext)
    monkeypatch.setattr(front, "_address", lambda hwnd: {3: "www.youtube.com/watch"}[hwnd])
    assert front.read_host("Google Chrome") == "www.youtube.com"


@pytest.mark.parametrize("gives, want", [(3, True), (2, False), (1, False)])  # 使用者的 App、工作列、沒有讓出
def test_reach_asks_the_own_window_to_hand_over_and_checks_who_got_it(fake, monkeypatch, gives, want):
    _own_in_front(fake)
    fake.add(3, 20, "/a/chrome.exe")
    asked = []
    monkeypatch.setattr(front, "_YIELD_WAIT_S", 0.0)
    monkeypatch.setattr(front, "_ask_yield", None)
    assert front.reach(3) is False  # 沒有開桌面角色介面：不等別人、不送
    front.use_yield(lambda: (asked.append(1), setattr(fake, "front", gives)))
    assert front.reach(3) is want and asked == [1]


def test_reach_leaves_other_apps_alone(fake, monkeypatch):
    monkeypatch.setattr(front, "_ask_yield", lambda: pytest.fail("別的 App 在最前面時不該要求讓出"))
    fake.add(3, 20, "/a/chrome.exe")
    fake.add(4, 30, "/a/Code.exe")
    fake.front = 4
    assert front.reach(4) is True and front.reach(3) is False


def test_windows_lists_only_user_visible_app_windows_front_to_back(fake):
    fake.add(1, 10, "/a/chrome.exe", title="前")
    fake.add(2, 10, "/a/chrome.exe", visible=False)
    fake.add(3, 10, "/a/chrome.exe", owner=1)
    fake.add(4, 10, "/a/chrome.exe", ex=0x80)
    fake.add(5, 10, "/a/chrome.exe", cloaked=2)
    fake.add(6, 20, "/a/notepad.exe", title="後")
    assert [(w.hwnd, w.title) for w in front.windows()] == [(1, "前"), (6, "後")]


def test_com_is_released_only_when_this_block_initialized_it(monkeypatch):
    log = []

    def init(flags):
        log.append(("init", flags))
        if len(log) > 2:
            raise OSError("已經用另一種模式初始化")
    fake_com = types.SimpleNamespace(CoInitializeEx=init, CoUninitialize=lambda: log.append("free"))
    monkeypatch.setitem(front.sys.modules, "comtypes", fake_com)
    monkeypatch.setattr(front.sys, "coinit_flags", 0, raising=False)
    with front.com():
        pass
    with front.com(sta=True):
        pass
    assert log == [("init", 0), "free", ("init", 2)]


# ---------- 切到前景、關閉 ----------
def test_activate_restores_minimized_windows_and_reports_refusal(fake, monkeypatch):
    log = []
    fake.IsIconic = lambda h: h == 2
    fake.ShowWindow = lambda h, how: log.append(("show", h, how))
    fake.SetForegroundWindow = lambda h: setattr(fake, "front", h) if h != 3 else None  # 3：系統拒絕
    monkeypatch.setattr(front, "_ACTIVATE_WAIT_S", 0.0)
    assert front.activate(1) and front.activate(2) and log == [("show", 2, 9)]
    assert not front.activate(3)


def test_minimize_is_confirmed(fake, monkeypatch):
    small = set()
    fake.IsIconic = lambda h: h in small
    fake.ShowWindowAsync = lambda h, how: small.add(h) if (h, how) == (1, 6) else None  # 2：沒有反應的視窗
    monkeypatch.setattr(front, "_ACTIVATE_WAIT_S", 0.0)
    assert front.minimize(1) and not front.minimize(2)


def test_request_close_only_posts_wm_close(fake, monkeypatch):
    posted = []
    fake.PostMessageW = lambda *a: posted.append(a) or (a[0] != 9)
    assert front.request_close(1) == "" and posted == [(1, 0x0010, 0, 0)]
    monkeypatch.setattr(front.ctypes, "get_last_error", lambda: 5, raising=False)
    assert "系統管理員" in front.request_close(9)
