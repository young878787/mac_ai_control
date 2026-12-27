"""Windows 的檔案搜尋、顯示與開檔（B11、B12）：檔案是暫存資料夾裡真的檔案，Windows Search 與殼層是假的，兩個平台都能跑"""
import contextlib
import os
import re
import sys
import threading
import time
import types
from datetime import datetime, timedelta

import pytest

from mac_ai.router.exec.exec_context import ExecContext
from mac_ai.router.local_tools import answer_tools, find_tools
from mac_ai.router.pipeline import process_voice_command
from mac_ai.router.state import choices
from mac_ai.router.windows import apps, files, front

pytestmark = pytest.mark.usefixtures("windows")


class Records:
    def __init__(self, urls):
        self.urls, self.EOF = urls, not urls

    def GetRows(self):  # noqa: N802  ADO 的名稱
        return (tuple(self.urls),)


class Pc:
    """假的 Windows：indexed＝有進索引的資料夾；index＝ok／off／hang；shown、opened＝顯示與開了什麼；sql＝送出的查詢"""

    def __init__(self, monkeypatch, home):
        self.home, self.docs = home, home / "OneDrive" / "文件"
        self.indexed, self.index, self.shown, self.opened, self.sql = [home], "ok", [], [], []
        self.unindexed, self.release = [home / "Downloads"], threading.Event()
        for d in (self.docs, home / "Downloads", home / "Desktop"):
            d.mkdir(parents=True)
        known = {"Downloads": home / "Downloads", "Desktop": home / "Desktop", "Documents": self.docs, "Home": home}
        monkeypatch.setattr(files, "_known_folder", lambda key: str(known[key]))
        monkeypatch.setattr(front, "com", lambda sta=False: contextlib.nullcontext())
        monkeypatch.setattr(apps, "launch", lambda target, args=None: self.opened.append(target) or (True, ""))
        shell = types.SimpleNamespace(ILCreateFromPathW=lambda p: self.shown.append(p) or 1, SHOpenFolderAndSelectItems=lambda *a: 0, ILFree=lambda i: None)
        monkeypatch.setattr(files, "_shell32", lambda: shell)
        client = types.ModuleType("comtypes.client")
        client.CreateObject = lambda name, dynamic: self
        monkeypatch.setitem(sys.modules, "comtypes", types.ModuleType("comtypes"))
        monkeypatch.setitem(sys.modules, "comtypes.client", client)

    def Open(self, text):  # noqa: N802
        if self.index == "off":
            raise OSError("Windows Search 沒有啟動")

    def Close(self):  # noqa: N802
        pass

    def Execute(self, sql):  # noqa: N802
        """照 SQL 的條件在真的檔案上找，跳脫寫錯就會找不到"""
        self.sql.append(sql)
        if self.index == "hang":
            self.release.wait(5)
        scope = os.path.normpath(re.search(r"SCOPE='file:((?:[^']|'')*)'", sql)[1].replace("''", "'"))
        likes = [t.replace("''", "'") for t in re.findall(r"LIKE '%((?:[^']|'')*)%'", sql)]
        words = [re.sub(r"\[([%_[])\]", r"\1", t).lower() for t in likes]
        exts, folders = re.findall(r"FileExtension = '([^']*)'", sql), "Directory" in sql
        out = []
        for d, dirs, names in os.walk(scope):
            if any(os.path.commonpath([d, u]) == str(u) for u in self.unindexed) or not self.indexed:
                continue
            out += [os.path.join(d, n) for n in names if (not exts and not folders) or os.path.splitext(n)[1].lower() in exts]
            out += [os.path.join(d, n) for n in dirs if folders or not exts]
        out = [p for p in out if all(w in os.path.basename(p).lower() for w in words)]
        return Records(["file:" + p.replace(os.sep, "/") for p in out[:int(re.search(r"TOP (\d+)", sql)[1])]])

    def touch(self, *parts, days_ago=0.0):
        path = self.home.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        t = time.time() - days_ago * 86400
        os.utime(path, (t, t))
        return str(path)

    def names(self, name="", kinds=(), since=None, scope=None):
        found = files.find(str(scope or self.home), name, list(kinds), since)
        assert found.error == "" and found.complete
        return sorted(os.path.relpath(p, self.home).replace(os.sep, "/") for p in found.paths)


@pytest.fixture
def pc(monkeypatch, tmp_path):
    home = tmp_path.resolve() / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    machine = Pc(monkeypatch, home)
    yield machine
    machine.release.set()


def link_dir(link, target):
    """資料夾連結：Windows 用 Junction（不用權限），其他平台用符號連結"""
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


# ---------- B12：找得到 ----------
TEN = [("Downloads", "發票一.pdf"), ("Downloads", "舊的", "發票二.PDF"), ("Desktop", "發票三.docx"), ("OneDrive", "文件", "發票四.xlsx"),
       ("OneDrive", "文件", "報稅", "發票五.pdf"), ("專案", "發票六.txt"), ("專案", "a", "b", "發票七.md"), ("Pictures", "發票八.png"),
       ("Music", "發票九.mp3"), ("發票十.csv",)]


@pytest.mark.parametrize("index", ["ok", "off", "hang"])
def test_b12_ten_known_files_are_all_found_in_time(pc, monkeypatch, index):
    """下載不在索引內、文件被搬到 OneDrive；索引停用或卡住時改用直接掃描"""
    monkeypatch.setattr(files, "_INDEX_WAIT_S", 1.0 if index == "ok" else 0.1)
    for parts in TEN:
        pc.touch(*parts)
    pc.index = index
    t = time.monotonic()
    assert pc.names("發票") == sorted("/".join(p) for p in TEN)
    assert time.monotonic() - t < 3


def test_b12_same_names_become_a_list_and_the_picked_one_is_shown(pc):
    paths = {pc.touch("Downloads", "履歷.pdf"), pc.touch("Desktop", "履歷.pdf")}
    ctx = ExecContext()
    ctx.step = {}
    assert find_tools.find_file(name="履歷", ctx=ctx).startswith("✅ 找到 2 筆") and pc.shown == []
    second = choices.STORE.get().paths[1]
    assert second in paths and find_tools.pick_choice(2).startswith("✅ 已在檔案總管中顯示：履歷.pdf") and pc.shown == [second]


def test_b12_links_leaving_home_are_refused(pc, tmp_path):
    outside = tmp_path / "別的地方"
    outside.mkdir()
    (outside / "機密.pdf").write_text("x")
    link_dir(pc.home / "捷徑資料夾", outside)
    path = str(pc.home / "捷徑資料夾" / "機密.pdf")
    assert files._keep([path], str(pc.home), time.monotonic() + 5) == ([], True)
    assert "機密.pdf" not in " ".join(pc.names("機密"))
    for act in (files.reveal, files.open_file):
        ok, reason = act(path)
        assert not ok and "家目錄外" in reason
    assert pc.shown == pc.opened == []


def test_links_inside_home_are_not_walked_in_circles(pc):
    pc.touch("專案", "會議.txt")
    link_dir(pc.home / "專案" / "loop", pc.home / "專案")
    pc.index = "off"
    assert pc.names("會議") == ["專案/會議.txt"]


def test_private_and_generated_folders_are_skipped(pc):
    for parts in (("AppData", "x會議.txt"), (".ssh", "x會議.txt"), ("p", "node_modules", "x會議.txt"), ("p", "~$會議.docx")):
        pc.touch(*parts)
    pc.touch("p", "AppData", "會議.txt")  # 只排除家目錄第一層的 AppData
    for pc.index in ("ok", "off"):
        assert pc.names("會議") == ["p/AppData/會議.txt"]


@pytest.mark.parametrize("name", ["a_b", "100%", "it's", "[草稿]", "x' OR System.FileName LIKE '%"])
def test_user_text_is_only_ever_text(pc, name):
    pc.unindexed = []
    pc.touch("Desktop", "axb 100 its 草稿.txt")
    hit = pc.touch("Desktop", f"會議 {name.replace('%', '％') if 'OR' in name else name}.txt")
    want = [] if "OR" in name else [os.path.relpath(hit, pc.home).replace(os.sep, "/")]
    assert pc.names(name) == want
    assert not re.search(r"LIKE '%[^']*(?<!\[)[%_](?!\])[^']*%'", pc.sql[0])  # 萬用字元都有跳脫
    assert re.sub(r"'(?:[^']|'')*'", "", pc.sql[0]).count("'") == 0  # 引號都成對，沒有多出來的條件


def test_kind_and_date_filters(pc):
    now = datetime.now()
    since_midnight = (now - now.replace(hour=0, minute=0, second=0, microsecond=0)) / timedelta(days=1)
    pc.touch("a", "報告今天.pdf")
    pc.touch("a", "報告昨天.pdf", days_ago=since_midnight + 0.5)
    pc.touch("a", "報告上月.pdf", days_ago=40)
    pc.touch("a", "報告今天.exe")
    (pc.home / "報告資料夾").mkdir()
    for pc.index in ("ok", "off"):
        assert pc.names("報告", ["pdf"], "today") == ["a/報告今天.pdf"] and pc.names("報告", ["pdf"], "yesterday") == ["a/報告昨天.pdf"]
        assert pc.names("報告", ["pdf"], "recent") == ["a/報告今天.pdf", "a/報告昨天.pdf"]
        assert pc.names("報告", ["folder"]) == ["報告資料夾"] and len(pc.names("報告")) == 5


def test_location_only_searches_that_folder(pc):
    pc.touch("Downloads", "圖.png"), pc.touch("Desktop", "圖.png")
    ctx = ExecContext()
    find_tools.find_file(name="圖", location="Downloads", ctx=ctx)
    assert pc.shown == [str(pc.home / "Downloads" / "圖.png")]


def test_running_out_of_time_is_not_reported_as_not_found(pc, monkeypatch):
    pc.index = "off"
    pc.touch("Desktop", "履歷.pdf")
    monkeypatch.setattr(files, "FILE_SEARCH_TIMEOUT_S", -1.0)
    ctx = ExecContext()
    out = find_tools.find_file(name="履歷", ctx=ctx)
    assert out.startswith("❌ 檔案搜尋失敗（時間到了") and ctx.escalate is None


def test_hits_found_before_the_time_ran_out_are_kept(pc, monkeypatch):
    """掃描用完時間時，核對位置仍要有時間做完"""
    path, scan = pc.touch("Desktop", "履歷.pdf"), files._scan
    pc.index = "off"

    def slow_disk(root, home, match, deadline):
        found, _ = scan(root, home, match, deadline)
        time.sleep(max(0.0, deadline - time.monotonic()) + 0.01)
        return found, False
    monkeypatch.setattr(files, "_scan", slow_disk)
    monkeypatch.setattr(files, "FILE_SEARCH_TIMEOUT_S", 0.6)
    found = files.find(str(pc.home), "履歷", [], None)
    assert found.paths == [path] and not found.complete and found.error == ""


def test_a_single_hit_from_an_unfinished_search_is_not_opened(pc, monkeypatch):
    path = pc.touch("Desktop", "履歷.pdf")
    monkeypatch.setattr(files, "_scan", lambda *a: ([], False))
    assert find_tools.find_file(name="履歷", action="open", ctx=ExecContext()).startswith("✅ 已在檔案總管中顯示")
    assert pc.shown == [path] and pc.opened == []


# ---------- B11：開檔 ----------
@pytest.mark.parametrize("name", ["試檔.exe", "試檔.bat", "試檔.cmd", "試檔.ps1", "試檔.lnk", "試檔.js", "試檔.vbs", "試檔.msi", "試檔.scr", "試檔.url", "試檔.html", "試檔.py", "試檔.zip",
                                  "試檔.docm", "試檔.pdf.exe", "README", "試檔.EXE"])
def test_b11_anything_that_could_run_is_only_shown(pc, name):
    path = pc.touch("Desktop", name)
    out = find_tools.find_file(name=name.split(".")[0], action="open", ctx=ExecContext())
    assert pc.shown == [path] and pc.opened == [] and "只在檔案總管中顯示" in out
    assert files.open_file(path)[0] is False and pc.opened == []  # 繞過 can_open 直接呼叫也不開


@pytest.mark.parametrize("name", ["試檔.pdf", "試檔.DOCX", "試檔.xlsx", "試檔.pptx", "試檔.png", "試檔.mp4", "試檔.mp3", "試檔.txt", "試檔.md"])
def test_whitelisted_documents_open(pc, name):
    path = pc.touch("Desktop", name)
    assert find_tools.find_file(name="試檔", action="open", ctx=ExecContext()).startswith("✅ 已開啟") and pc.opened == [path] and pc.shown == []


def test_document_link_to_a_program_is_not_opened(pc, monkeypatch):
    path, target = pc.touch("Desktop", "說明.pdf"), pc.touch("Desktop", "x.exe")
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, **kw: target if str(p) == path else real(p, **kw))
    assert not files.can_open(path)


def test_folder_never_runs_the_program_next_to_it(pc):
    (pc.home / "tool").mkdir()
    pc.touch("tool.exe")
    assert files.open_file(str(pc.home / "tool"))[0] and pc.opened == [str(pc.home / "tool") + os.sep]
    (pc.home / "x.{20D04FE0-3AEA-1069-A2D8-08002B30309D}").mkdir()
    assert not files.can_open(str(pc.home / "x.{20D04FE0-3AEA-1069-A2D8-08002B30309D}"))


def test_picked_file_that_disappeared_or_moved_out_is_a_failure(pc):
    a, _ = pc.touch("Desktop", "履歷.pdf"), pc.touch("Downloads", "履歷.pdf")
    ctx = ExecContext()
    ctx.step = {}
    find_tools.find_file(name="履歷", action="open", ctx=ctx)
    n = choices.STORE.get().paths.index(a) + 1
    os.remove(a)
    assert find_tools.pick_choice(n).startswith("❌ 開啟失敗：履歷.pdf（檔案已經不在了") and pc.opened == []


def test_spoken_commands_use_the_windows_search(pc):
    path = pc.touch("Downloads", "履歷.pdf")
    assert process_voice_command("找履歷檔案")["steps"][0]["logs"][0].startswith("✅ 已在檔案總管中顯示：履歷.pdf") and pc.shown == [path]
    out = process_voice_command("找不存在的東西檔案")["steps"][0]["logs"][0]
    assert "家目錄，不含 AppData" in out and "Finder" not in out and "Library" not in out


def test_federated_search_lists_windows_files_and_the_web(pc):
    """沒說範圍的「找 X」：本機用 Windows 的搜尋，網路（測試沒有金鑰）是一筆 Google 搜尋；選到哪個就做哪個"""
    paths = {pc.touch("Downloads", "周杰倫歌單.txt"), pc.touch("Desktop", "周杰倫照片.png")}
    step = process_voice_command("找周杰倫")["steps"][0]
    assert step["federated"]["local"] == 2 and pc.shown == pc.opened == []
    assert find_tools.pick_choice(1).startswith("✅ 已在檔案總管中顯示：周杰倫") and set(pc.shown) < paths and pc.opened == []
    process_voice_command("找周杰倫")
    assert find_tools.pick_choice(3).startswith("✅") and len(pc.opened) == 1 and pc.opened[0].startswith("https://www.google.com/search?q=")


def test_answer_source_opens_in_the_default_browser(pc):
    assert answer_tools.open_source("https://news.example.com/a?b=1") == "✅ 已打開來源：news.example.com"
    assert pc.opened == ["https://news.example.com/a?b=1"]
    assert answer_tools.open_source("file:///C:/x.exe").startswith("❌") and len(pc.opened) == 1


def test_shell_failure_is_reported(pc, monkeypatch):
    path = pc.touch("Desktop", "a.pdf")
    monkeypatch.setattr(files._shell32(), "SHOpenFolderAndSelectItems", lambda *a: -2147467259)
    assert files.reveal(path) == (False, "系統錯誤 0x80004005")
    monkeypatch.setattr(files._shell32(), "ILCreateFromPathW", lambda p: None)
    assert not files.reveal(path)[0]
