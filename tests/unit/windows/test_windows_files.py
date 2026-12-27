"""Windows 的系統資料夾（假的 SHGetKnownFolderPath，兩個平台都能跑）"""
import os

import pytest

from mac_ai.router.local_tools import find_tools
from mac_ai.router.windows import apps, files

pytestmark = pytest.mark.usefixtures("windows")


@pytest.fixture
def folders(monkeypatch, tmp_path):
    """folders[key]＝系統回報的位置；opened＝打開了什麼"""
    home = tmp_path / "home"
    (home / "OneDrive" / "文件").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    known = {"Documents": str(home / "OneDrive" / "文件"), "Home": str(home)}
    monkeypatch.setattr(files, "_known_folder", lambda key: known.get(key, ""))
    known["opened"] = opened = []
    monkeypatch.setattr(apps, "launch", lambda target, args=None: opened.append(target) or (True, ""))
    return known


def test_opens_the_folder_the_system_reports(folders):
    """「文件」被 OneDrive 搬走時，不能用 ~/Documents；結尾的分隔讓系統不會開到旁邊同名的 .exe"""
    assert find_tools.open_folder("Documents").startswith("✅ 已開啟資料夾：文件") and folders["opened"] == [folders["Documents"] + os.sep]
    assert find_tools.open_folder("Home").startswith("✅")


def test_applications_opens_the_list_of_apps(folders):
    assert find_tools.open_folder("Applications").startswith("✅") and folders["opened"] == ["shell:AppsFolder"]


def test_folder_moved_outside_home_is_refused(folders, tmp_path):
    outside = tmp_path / "別的磁碟"
    outside.mkdir()
    folders["Documents"] = str(outside)
    assert "家目錄外" in find_tools.open_folder("Documents")
    link = tmp_path / "home" / "link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError:
        link = None  # Windows 沒開開發者模式不能建符號連結；上面那條已經涵蓋一般情形
    if link is not None:
        folders["Documents"] = str(link)
        assert "家目錄外" in find_tools.open_folder("Documents")
    assert folders["opened"] == []


def test_missing_or_unknown_folder_is_a_failure(folders):
    assert find_tools.open_folder("Desktop").startswith("❌ 資料夾不存在") and find_tools.open_folder("NoSuchKey").startswith("❌")
    assert folders["opened"] == []


def test_similar_folder_name_is_not_inside_home(folders, tmp_path):
    (tmp_path / "home2").mkdir()
    assert not files.inside_home(str(tmp_path / "home2")) and files.inside_home(str(tmp_path / "home"))
