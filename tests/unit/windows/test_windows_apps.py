"""Windows 的 App 清單與身分（開始功能表的假資料，兩個平台都能跑）"""
import json

import pytest

import build_vocab
from mac_ai.config import LEXICON_PATH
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
