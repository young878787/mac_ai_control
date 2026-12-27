"""Windows 的 App 清單與身分（開始功能表的假資料，兩個平台都能跑）"""
import contextlib
import json

import pytest

import build_vocab
from mac_ai import config
from mac_ai.config import LEXICON_PATH
from mac_ai.router.exec.system_tools import control_mac_app, open_project
from mac_ai.router.pipeline import process_voice_command
from mac_ai.router.text import lexicon
from mac_ai.router.windows import apps, front

ITEMS = [
    apps.StartItem("檔案總管", "Microsoft.Windows.Explorer", ""),
    apps.StartItem("Google Chrome", "Chrome", r"C:\chrome.exe"),
    apps.StartItem("Foo", "foo.1", r"C:\foo.exe"),
    apps.StartItem("Foo", "foo.2", r"C:\other.exe"),
    apps.StartItem("解除安裝 Foo", "u", r"C:\unins.exe"),
    apps.StartItem("Foo Help", "h", r"C:\foo.chm"),
    apps.StartItem("Foo Site", "https://foo.example/", ""),
    apps.StartItem("讀我", "r", r"C:\readme.txt"),
    apps.StartItem("", "x", ""),
]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(apps, "_items", {})
    monkeypatch.setattr(front, "_start_exes", {})


def test_scan_uses_canonical_names_and_skips_uninstallers_and_documents(monkeypatch):
    monkeypatch.setattr(apps, "_read_start_menu", lambda: ITEMS)
    assert apps.scan_installed() == {"finder": "Finder", "檔案總管": "Finder", "googlechrome": "Google Chrome", "foo": "Foo"}
    assert apps._items["Foo"].aumid == "foo.1"  # 同名取第一個
    assert front.app_name(r"C:\foo.exe") == "Foo"  # 前景讀取用同一套名稱


@pytest.mark.parametrize("error", [OSError("x"), ImportError("沒裝 comtypes"), front.COMError(-1, "x", None), None])
def test_failed_scan_returns_none_and_keeps_the_last_result(monkeypatch, error):
    monkeypatch.setattr(apps, "_read_start_menu", lambda: ITEMS)
    apps.scan_installed()
    before = apps._items

    def fail():
        if error is not None:
            raise error
        return []  # 開始功能表不可能是空的：當成失敗
    monkeypatch.setattr(apps, "_read_start_menu", fail)
    assert apps.scan_installed() is None and apps._items is before


# ---------- 開關 App ----------
class Desk:
    """假的桌面：wins＝[(hwnd, 執行檔, pid)]；stuck＝切不到前面、關不掉的視窗；alive＝關閉後還在的行程"""

    def __init__(self, monkeypatch):
        self.wins, self.log, self.stuck, self.alive, self.refuse, self.launch_code = [], [], set(), set(), "", 42
        monkeypatch.setattr(front, "windows", lambda: [front.Window(h, pid, exe, "c", "t") for h, exe, pid in self.wins])
        monkeypatch.setattr(front, "activate", lambda h: self.log.append(("front", h)) or h not in self.stuck)
        monkeypatch.setattr(front, "request_close", self._close)
        monkeypatch.setattr(front, "is_open", lambda h: h in [w[0] for w in self.wins])
        monkeypatch.setattr(front, "exe_path", lambda pid: "x" if pid in self.alive else "")
        monkeypatch.setattr(front, "com", lambda sta=False: contextlib.nullcontext())
        monkeypatch.setattr(apps, "_shell32", lambda: self)
        monkeypatch.setattr(apps, "_read_start_menu", lambda: ITEMS)
        monkeypatch.setattr(apps, "_CLOSE_WAIT_S", 0.0)
        monkeypatch.setattr(apps, "_EXIT_WAIT_S", 0.0)

    def _close(self, h):
        self.log.append(("close", h))
        if h not in self.stuck and not self.refuse:
            self.wins = [w for w in self.wins if w[0] != h]
        return self.refuse

    def ShellExecuteW(self, hwnd, verb, target, args, folder, show):
        self.log.append((verb, target, args))
        return self.launch_code


@pytest.fixture
def desk(monkeypatch):
    return Desk(monkeypatch)


def test_open_launches_by_aumid(desk):
    assert apps.open_app("Google Chrome") == (True, "") and desk.log == [("open", "shell:AppsFolder\\Chrome", None)]


def test_open_brings_the_topmost_existing_window_to_front(desk):
    desk.wins = [(5, "C:/x/chrome.exe", 1), (6, "C:/x/chrome.exe", 1)]
    assert apps.open_app("Google Chrome") == (True, "") and desk.log == [("front", 5)]
    desk.stuck = {5}
    ok, why = apps.open_app("Google Chrome")
    assert not ok and "已經開著" in why  # 切不到前面要如實說


@pytest.mark.parametrize("name", ["Safari", "iTerm", "Cursor", "沒這個"])
def test_open_missing_app_launches_nothing(desk, name):
    assert apps.open_app(name) == (False, "這台電腦沒有安裝") and desk.log == []


def test_launch_failure_is_reported(desk):
    desk.launch_code = 5
    ok, why = apps.open_app("Foo")
    assert not ok and "取消" in why


def test_quit_closes_every_window_of_that_app_only(desk):
    desk.wins = [(5, "C:/x/chrome.exe", 1), (6, "C:/x/notepad.exe", 2), (7, "C:/x/chrome.exe", 1)]
    assert apps.quit_app("Google Chrome") == (True, "")
    assert desk.log == [("close", 5), ("close", 7)] and [w[0] for w in desk.wins] == [6]


def test_quit_reports_windows_that_stay_open(desk):
    desk.wins, desk.stuck = [(5, "C:/x/notepad.exe", 1)], {5}
    ok, why = apps.quit_app("Notes")
    assert not ok and "存檔" in why


def test_quit_reports_programs_left_in_the_tray(desk):
    desk.wins, desk.alive = [(5, "C:/x/LINE.exe", 1)], {1}
    assert apps.quit_app("LINE") == (True, "視窗都關了，程式還在背景執行")
    desk.wins = [(6, "C:/Windows/explorer.exe", 1)]
    assert apps.quit_app("Finder") == (True, "")  # 檔案總管的程序就是桌面，本來就不會結束


def test_quit_without_windows_or_permission_is_a_failure(desk):
    assert apps.quit_app("LINE") == (False, "沒有開著的視窗")
    desk.wins, desk.refuse = [(5, "C:/x/LINE.exe", 1)], "沒有權限"
    assert apps.quit_app("LINE") == (False, "沒有權限")


def test_open_with_quotes_the_folder(desk):
    assert apps.open_with("Foo", "D:/my code") == (True, "") and desk.log == [("open", r"C:\foo.exe", '"D:/my code"')]
    assert apps.open_with("Finder", "D:/x") == (False, "這台電腦沒有安裝")  # 沒有執行檔路徑可以帶參數


def test_tool_reports_use_the_windows_names(desk, windows):
    assert control_mac_app("Finder", "open") == "✅ 已開啟應用程式：檔案總管"
    assert control_mac_app("safari", "open") == "❌ 開啟失敗：Safari（這台電腦沒有安裝）"


def test_this_repo_is_the_known_project_on_windows(desk, windows, monkeypatch):
    opened = []
    monkeypatch.setattr(config, "ROOT", config.ROOT.parent / "mac_ai_control")
    monkeypatch.setattr("os.path.isdir", lambda p: True)
    monkeypatch.setattr(apps, "open_with", lambda app, path: opened.append((app, path)) or (True, ""))
    assert open_project("語音助手").startswith("✅") and opened == [("Visual Studio Code", str(config.ROOT))]


# ---------- 黑箱：一句話 → 路由 → 工具 → Windows 實作（只有系統 API 是假的） ----------
APPS = [("小算盤", "Calculator.exe", "Calculator"), ("Chrome", "chrome.exe", "Google Chrome"), ("VS Code", "Code.exe", "Visual Studio Code"),
        ("LINE", "LINE.exe", "LINE"), ("設定", "SystemSettings.exe", "System Settings")]


def say(text):
    return [log for step in process_voice_command(text)["steps"] for log in step["logs"]]


@pytest.mark.parametrize("spoken, exe, name", APPS)
def test_spoken_open_and_quit_three_times(desk, windows, monkeypatch, spoken, exe, name):
    monkeypatch.setattr(apps, "_read_start_menu", lambda: [apps.StartItem(name, f"id.{name}", "")])
    for _ in range(3):
        desk.log.clear()
        assert say(f"打開{spoken}")[0].startswith("✅") and desk.log == [("open", f"shell:AppsFolder\\id.{name}", None)]
        desk.wins = [(5, f"C:/x/{exe}", 1)]
        assert say(f"關閉{spoken}")[0].startswith("✅") and desk.wins == []
    assert say(f"關閉{spoken}")[0].startswith("❌")  # 沒開著就不說關好了


def test_spoken_quit_with_unsaved_text_keeps_the_window(desk, windows):
    desk.wins, desk.stuck = [(5, "C:/x/notepad.exe", 1)], {5}
    logs = say("關閉記事本")
    assert logs[0].startswith("❌") and "存檔" in logs[0]
    assert desk.log == [("close", 5)] and desk.wins  # 只請它關一次，視窗與內容都還在


# ---------- 詞庫的平台欄位 ----------
RAW = json.loads(LEXICON_PATH.read_text(encoding="utf-8"))


def _names(windows):
    return [a["name"] for a in lexicon.load_lexicon(windows=windows)["apps"]]


def test_edge_exists_only_in_the_windows_lexicon():
    assert "Microsoft Edge" in _names(True) and "Microsoft Edge" not in _names(False)
    assert [n for n in _names(True) if n != "Microsoft Edge"] == _names(False)


def test_every_app_declares_its_windows_identity():
    assert all("windows" in a for a in RAW["apps"])
    assert [a["name"] for a in RAW["apps"] if a["windows"] is None] == ["Safari", "iTerm"]  # Windows 沒有，不偷換成別的 App
    owners = [exe.lower() for a in RAW["apps"] if a["windows"] for exe in a["windows"]["exe"]]
    starts = [s.lower() for a in RAW["apps"] if a["windows"] for s in a["windows"].get("start", [a["name"]])]
    assert len(owners) == len(set(owners)) and len(starts) == len(set(starts))


def test_app_label_follows_the_platform(monkeypatch):
    assert lexicon.app_label("Finder") == "Finder"
    monkeypatch.setattr(lexicon.config, "WINDOWS", True)
    assert [lexicon.app_label(n) for n in ("Finder", "Google Chrome", "不在詞庫", "Safari")] == ["檔案總管", "Google Chrome", "不在詞庫", "Safari"]


def test_stt_hints_are_built_per_platform(tmp_path):
    build_vocab.build(build_vocab.LEXICON, tmp_path)
    mac, win = ((tmp_path / n).read_text(encoding="utf-8").splitlines() for n in ("stt_hints.txt", "stt_hints_windows.txt"))
    assert [h for h in win if h not in mac] == ["Microsoft Edge", "edge", "microsoft edge"] and set(mac) <= set(win)
