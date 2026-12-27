"""Windows 的截圖：挑視窗、PrintWindow、縮圖與 JPEG，以及 read_screen 整條（假的視窗與畫面，兩個平台都能跑；要有 Pillow）"""
import ctypes
import types

import pytest

from mac_ai import config
from mac_ai.router.exec import exec_context
from mac_ai.router.exec.screen_tools import read_screen
from mac_ai.router.windows import capture, front
from support.fakes.cloud_script import Script

Image = pytest.importorskip("PIL.Image")
Image.init()  # 先載入各格式的外掛：測試防護會擋下之後的 import PIL.*

CHROME, EDGE, CODE = "C:/x/chrome.exe", "C:/x/msedge.exe", "C:/x/Code.exe"
SEEN = "今天是晴天"


def _picture(size=(3840, 2160), middle=(200, 30, 30)):
    image = Image.new("RGB", size, (90, 90, 90))
    image.paste(middle, (0, 60, *size))
    return image


class Desk:
    """假的桌面：windows 由前到後 (hwnd, 執行檔, 標題)；iconic、hung 是 hwnd 集合；prints 記下請哪些視窗畫、grabs 是截整個螢幕的次數"""

    def __init__(self, monkeypatch):
        self.windows, self.iconic, self.hung, self.sizes = [], set(), set(), {}
        self.prints, self.grabs, self.image, self.screen = [], 0, _picture(), _picture()
        monkeypatch.setattr(front, "windows", lambda: [front.Window(h, h, exe, "", title) for h, exe, title in self.windows])
        monkeypatch.setattr(capture, "_user32", lambda: types.SimpleNamespace(
            IsIconic=lambda h: h in self.iconic, IsHungAppWindow=lambda h: h in self.hung))
        monkeypatch.setattr(capture, "_size", lambda h: self.sizes.get(h, (1200, 800)))
        monkeypatch.setattr(capture, "_print_window", self._print)
        monkeypatch.setattr(capture, "_pillow", lambda: (Image, types.SimpleNamespace(grab=self._grab)))

    def _print(self, hwnd):
        self.prints.append(hwnd)
        if isinstance(self.image, Exception):
            raise self.image
        return self.image

    def _grab(self):
        self.grabs += 1
        if isinstance(self.screen, Exception):
            raise self.screen
        return self.screen


@pytest.fixture
def desk(monkeypatch, windows):
    return Desk(monkeypatch)


def look(cloud, text, **ctx):
    cloud.reply = Script(answer=[SEEN])
    ctx = exec_context.ExecContext(utterance=text, step={}, **ctx)
    return read_screen(ctx), ctx.step


# ---------- 挑視窗 ----------
def test_page_takes_the_front_browser_even_when_covered(desk, cloud):
    """前面有別的視窗擋住：還是截瀏覽器，不截整個螢幕"""
    desk.windows = [(1, CODE, "main.py"), (2, EDGE, "天氣  預報"), (3, CHROME, "新分頁")]
    result, step = look(cloud, "這頁在講什麼")
    assert result == f"✅ 畫面內容（Microsoft Edge視窗「天氣 預報」）：{SEEN}"
    assert (desk.prints, desk.grabs) == ([2], 0) and step["capture_target"] == "Microsoft Edge視窗「天氣 預報」"


def test_page_only_looks_at_the_browser_this_task_opened(desk, cloud):
    desk.windows = [(2, EDGE, "a"), (3, CHROME, "b")]
    look(cloud, "這頁在講什麼", last_browser="Google Chrome")
    assert desk.prints == [3]


@pytest.mark.parametrize("text", ["螢幕上有什麼", "看一下畫面寫什麼", "截圖看一下", "桌面上有什麼"])
def test_screen_words_capture_the_main_screen(desk, cloud, text):
    desk.windows = [(2, EDGE, "a")]
    assert look(cloud, text)[0] == f"✅ 畫面內容（整個螢幕）：{SEEN}"
    assert (desk.prints, desk.grabs) == ([], 1)


def test_neither_page_nor_screen_captures_only_the_front_window(desk, cloud):
    """沒有明說螢幕：只看最前面的視窗（名稱用 Windows 的叫法）"""
    desk.windows = [(5, "C:/Windows/notepad.exe", "筆記"), (2, EDGE, "a")]
    assert look(cloud, "這段英文是什麼意思")[0] == f"✅ 畫面內容（記事本視窗「筆記」）：{SEEN}"
    assert (desk.prints, desk.grabs) == ([5], 0)


def test_minimized_tiny_and_own_windows_are_skipped(desk):
    own = str(config.ROOT / "desktop" / "node_modules" / "electron" / "electron.exe")
    desk.windows = [(1, own, "角色"), (2, CHROME, "縮到最小"), (3, CHROME, "通知"), (4, CODE, "x")]
    desk.iconic, desk.sizes = {2}, {3: (300, 120)}
    assert capture.pick("", None)[0].id == 4
    assert capture.pick("page", None) == (None, "找不到 Google Chrome、Microsoft Edge 的視窗（沒開或縮到最小）")


# ---------- 指定的視窗截不到：什麼都不送 ----------
def _nothing_sent(desk, cloud, result, reason):
    assert result.startswith("❌") and reason in result and "螢幕錄製" not in result
    assert desk.grabs == 0 and cloud.requests == []


@pytest.mark.parametrize("windows_, iconic", [([], set()), ([(1, CODE, "x")], set()), ([(2, CHROME, "x")], {2})])
def test_page_without_a_visible_browser_sends_nothing(desk, cloud, windows_, iconic):
    desk.windows, desk.iconic = windows_, iconic
    _nothing_sent(desk, cloud, look(cloud, "這頁在講什麼")[0], "找不到")


@pytest.mark.parametrize("setup, reason", [
    ({"image": OSError("視窗不讓別的程式截圖")}, "不讓別的程式截圖"), ({"hung": {2}}, "沒有回應"), ({"image": _picture(middle=(0, 0, 0))}, "全黑"),
])
def test_window_capture_failure_never_falls_back_to_the_desktop(desk, cloud, tmp_path, monkeypatch, setup, reason):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    desk.windows = [(2, CHROME, "x")]
    for k, v in setup.items():
        setattr(desk, k, v)
    _nothing_sent(desk, cloud, look(cloud, "這頁在講什麼")[0], reason)
    assert desk.prints == ([] if "hung" in setup else [2]) and list(tmp_path.glob("macvoice_*")) == []


def test_screen_capture_failure_is_reported(desk, cloud):
    desk.screen = OSError("screen grab failed")
    result, _ = look(cloud, "螢幕上有什麼")
    assert result == "❌ 截圖失敗（screen grab failed）" and cloud.requests == []


def test_without_cloud_nothing_is_captured(desk):
    desk.windows = [(2, CHROME, "x")]
    for text in ("這頁在講什麼", "螢幕上有什麼"):
        assert read_screen(exec_context.ExecContext(utterance=text)) == "❌ 沒有雲端 AI，看不了畫面"
    assert desk.prints == [] and desk.grabs == 0


def test_windows_waits_a_fixed_time_for_the_page_it_just_opened(desk, cloud, monkeypatch):
    import time
    slept = []
    monkeypatch.setattr(time, "sleep", slept.append)
    desk.windows = [(3, CHROME, "x")]
    look(cloud, "這頁在講什麼", last_browser="Google Chrome", page_pending={"t": time.monotonic()})
    assert len(slept) == 1 and 2.0 < slept[0] <= 2.5


# ---------- 大小 ----------
def test_4k_is_shrunk_and_sent_as_a_small_jpeg(desk, tmp_path):
    raw, small, jpg = tmp_path / "a.png", tmp_path / "b.png", tmp_path / "c.jpg"
    assert capture.take(None, raw) == (True, "", None)
    assert capture.shrink(raw, small, 1280) == (True, "") and capture.to_jpeg(small, jpg, 80)
    with Image.open(jpg) as image:
        assert image.size == (1280, 720) and image.format == "JPEG"
    assert 0 < jpg.stat().st_size <= config.CLOUD_IMAGE_MAX_BYTES


def test_broken_files_are_failures_not_exceptions(desk, tmp_path):
    (tmp_path / "a").write_bytes(b"x")
    assert not capture.shrink(tmp_path / "a", tmp_path / "b", 1280)[0] and not capture.to_jpeg(tmp_path / "a", tmp_path / "b", 80)


# ---------- PrintWindow ----------
class Gdi:
    """假的 user32＋gdi32：2×1 的視窗，左紅右綠；記下建立與釋放、縮放比例的切換"""

    def __init__(self, drawn=1, lines=1, size=(2, 1)):
        self.drawn, self.lines, self.size, self.freed, self.dpi = drawn, lines, size, [], []

    def GetWindowRect(self, hwnd, rect):
        rect._obj.left, rect._obj.top, rect._obj.right, rect._obj.bottom = 10, 10, 10 + self.size[0], 10 + self.size[1]
        return 1

    def SetThreadDpiAwarenessContext(self, value):
        self.dpi.append(value)
        return 77

    def PrintWindow(self, hwnd, dc, flags):
        assert (hwnd, flags) == (9, 2)
        return self.drawn

    def GetDIBits(self, dc, bitmap, start, lines, pixels, info, usage):
        assert (info._obj.width, info._obj.height, info._obj.bits) == (2, -1, 32)
        ctypes.memmove(pixels, bytes([0, 0, 255, 0, 0, 255, 0, 0]), 8)  # BGRX
        return self.lines

    def GetDC(self, hwnd): return 1  # noqa: E704
    def CreateCompatibleDC(self, dc): return 2  # noqa: E704
    def CreateCompatibleBitmap(self, dc, w, h): return 3  # noqa: E704
    def SelectObject(self, dc, obj): return 4  # noqa: E704
    def ReleaseDC(self, hwnd, dc): self.freed.append("screen")  # noqa: E704
    def DeleteDC(self, dc): self.freed.append("memory")  # noqa: E704
    def DeleteObject(self, obj): self.freed.append("bitmap")  # noqa: E704


@pytest.fixture
def gdi(monkeypatch):
    def setup(**kw):
        fake = Gdi(**kw)
        monkeypatch.setattr(capture, "_user32", lambda: fake)
        monkeypatch.setattr(capture, "_gdi32", lambda: fake)
        monkeypatch.setattr(capture, "_pillow", lambda: (Image, None))
        return fake
    return setup


def test_print_window_reads_real_pixels_and_releases_everything(gdi):
    fake = gdi()
    image = capture._print_window(9)
    assert image.size == (2, 1) and [image.getpixel((x, 0)) for x in (0, 1)] == [(255, 0, 0), (0, 255, 0)]
    assert fake.dpi == [-4, 77] and sorted(fake.freed) == ["bitmap", "memory", "screen"]  # 縮放比例設回原本的


@pytest.mark.parametrize("kw", [{"drawn": 0}, {"lines": 0}, {"size": (0, 0)}])
def test_print_window_failure_raises_and_releases(gdi, kw):
    fake = gdi(**kw)
    with pytest.raises(OSError):
        capture._print_window(9)
    assert fake.dpi == [-4, 77] and sorted(fake.freed) == ([] if "size" in kw else ["bitmap", "memory", "screen"])
