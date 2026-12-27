"""前景視窗上下文：lsappinfo／瀏覽器 host 的解析與讀取（不經完整路由）"""
import pytest

import mac_ai.router as r
from mac_ai import config
from mac_ai.router.macos import front as mac_front
from mac_ai.router.text import context
from support.expect import URL, VSCODE


def _info(path):
    return f'"Code" ASN:0x0-0x1459458: (in front) \n    bundle path="{path}"\n'


def _runner(front_ok=True, info_ok=True, asn="ASN:0x0-0x1459458:", info=_info("/Applications/Safari.app")):  # noqa: B008
    calls = []

    def run(cmd, timeout=None):
        calls.append((cmd, timeout))
        if cmd[:2] == ["lsappinfo", "front"]:
            return front_ok, asn if front_ok else "逾時"
        return info_ok, info if info_ok else "err"
    return run, calls


# ---------- A1：讀取前景 ----------
@pytest.mark.parametrize("path,app,kind", [
    ("/Applications/Safari.app", "Safari", "browser"),
    ("/System/Volumes/Preboot/Cryptexes/App/System/Applications/Safari.app", "Safari", "browser"),
    ("/Applications/Visual Studio Code.app", VSCODE, "editor"),  # lsappinfo 的 name 是 "Code"，要用 bundle 檔名
    ("/System/Applications/Utilities/Terminal.app", "Terminal", "other"),
    ("/Applications/沒在詞庫.app", "沒在詞庫", "other"),
])
def test_parse_front_uses_bundle_filename(path, app, kind):
    assert mac_front.parse_front(_info(path)) == context.FrontContext(app, kind)


def test_parse_front_ignores_own_desktop_character():
    own = config.ROOT / "desktop" / "node_modules" / "electron" / "dist" / "Electron.app"
    assert mac_front.parse_front(_info(str(own))) is None


@pytest.mark.parametrize("info", ["", '"Code" ASN:0x0-0x1: \n    bundle path=[ NULL ] \n'])
def test_parse_front_without_bundle_path(info):
    assert mac_front.parse_front(info) is None


def test_read_front_calls_lsappinfo_with_timeout():
    run, calls = _runner()
    assert mac_front.read_front(run) == context.FrontContext("Safari", "browser", 0)
    assert calls == [
        (["lsappinfo", "front"], config.CONTEXT_TIMEOUT_S),
        (["lsappinfo", "info", "-only", "bundlepath", "-only", "pid", "ASN:0x0-0x1459458:"], config.CONTEXT_TIMEOUT_S),
    ]


def test_parse_front_reads_pid():
    info = '"Code" ASN:0x0-0x1: (in front) \n    bundle path="/Applications/Safari.app"\n    pid = 90352 !cgsConnection\n'
    assert mac_front.parse_front(info) == context.FrontContext("Safari", "browser", 90352)


@pytest.mark.parametrize("kw", [{"front_ok": False}, {"asn": "  "}, {"info_ok": False}, {"info": ""}])
def test_read_front_failure_is_none(kw):
    run, _ = _runner(**kw)
    assert mac_front.read_front(run) is None


def test_default_front_is_unreadable_in_offline_tests(sh):
    """conftest：沒有用 front fixture 時讀不到前景，而且不會真的跑 lsappinfo"""
    r.process_voice_command("搜尋貓咪")  # 聯合搜尋（U6）：本機 mdfind、沒有 Brave 金鑰 → 開 Google；兩者都不讀前景
    assert [c[0] for c in sh] == ["mdfind", "open"] and sh[-1] == ["open", URL("貓咪")]


# ---------- A1（網址）：只留 host ----------
@pytest.mark.parametrize("url,host", [
    ("https://m.facebook.com/x?y=1", "m.facebook.com"),
    ("https://WWW.YouTube.com:443/watch?v=abc", "www.youtube.com"),
    ("http://github.com", "github.com"),
    ("file:///Users/me/a.html", ""), ("favorites://", ""), ("", ""), ("missing value", ""),
])
def test_parse_host(url, host):
    assert context.parse_host(url) == host


@pytest.mark.parametrize("host,site", [
    ("m.facebook.com", "Facebook"), ("www.facebook.com", "Facebook"), ("facebook.com", "Facebook"),
    ("www.youtube.com", "YouTube"), ("github.com", "GitHub"), ("gist.github.com", "GitHub"),
    ("www.google.com", "Google"), ("www.google.com.tw", "Google"),
    ("mail.google.com", "Gmail"), ("www.tiktok.com", "TikTok"), ("www.instagram.com", "Instagram"), ("www.netflix.com", "Netflix"),  # 2026-12-03 fastpath-coverage E3：Gmail 要排在 Google 前面，不然 mail.google.com 會歸給 Google
    ("notfacebook.com", None), ("facebook.com.evil.example", None), ("example.com", None), ("", None),
])
def test_site_for(host, site):
    hit = context.site_for(host)
    assert (hit["name"] if hit else None) == site


def test_read_host_only_for_supported_browsers():
    calls = []

    def run(cmd, timeout=None):
        calls.append((cmd, timeout))
        return True, "https://www.facebook.com/groups/1?ref=x"
    assert mac_front.read_host("Safari", run) == "www.facebook.com"
    assert calls[0][0][0] == "osascript" and calls[0][1] == config.CONTEXT_TIMEOUT_S
    assert mac_front.read_host("Arc", run) == "" and len(calls) == 1  # 不支援的瀏覽器：不問
    assert mac_front.read_host("Safari", lambda cmd, timeout=None: (False, "逾時")) == ""
