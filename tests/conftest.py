import atexit
import random
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import mac_ai.router as r
from mac_ai import config, db
from mac_ai.router.chat import emotion_va, memory
from mac_ai.router.llm import cloud_client
from mac_ai.router.macos.base import native
from mac_ai.router.osapi import front as os_front
from mac_ai.router.text import context, lexicon, normalize
from support import native_guard
from support.clock import Clock
from support.fakes.cloud import KEY

native_guard.block_audio()  # 收集測試時就會 import main，fixture 來不及擋


@pytest.fixture(autouse=True)
def _isolate_router(request, monkeypatch, tmp_path):
    """每個測試前重設雲端熔斷，並把正規化／延遲／指令紀錄導到暫存目錄（不污染專案的 logs/）。
    離線測試預設連不出去；需要雲端的測試用 cloud fixture，其他服務自己 monkeypatch urlopen。
    live 與 cloud 測試要真的連 server，所以不套用這個預設。"""
    real_cloud = request.node.get_closest_marker("cloud") is not None  # cloud 實測要讀真的 .env、連真的雲端
    if not real_cloud:
        for name in ("AI_API_URL", "AI_MODEL", "AI_API_KEY", "CWA_API_KEY", "BRAVE_API_KEY"):  # 雲端、氣象署與搜尋預設停用：不讀這台電腦的 .env 與環境變數（cloud fixture 與天氣測試的 with_key 才開）
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(config, "ENV_PATH", tmp_path / "no.env")
    config.reset_env_cache()
    cloud_client.reset()
    memory.STORE.clear()
    monkeypatch.setattr(normalize, "NORMALIZE_LOG", tmp_path / "logs" / "normalize.jsonl")
    monkeypatch.setattr(config, "LATENCY_LOG", tmp_path / "logs" / "latency.jsonl")
    monkeypatch.setattr(config, "COMMAND_LOG", tmp_path / "logs" / "commands.jsonl")
    monkeypatch.setattr(config, "TASK_LOG", tmp_path / "logs" / "tasks.jsonl")
    monkeypatch.setattr(config, "EMOTION_MODEL_DIR", tmp_path / "no_emotion_model")  # 不依賴這台電腦有沒有情緒模型（test_emotion_va 自己設）
    emotion_va.reset()
    if request.node.get_closest_marker("live") is None and not real_cloud:
        def offline(*a, **kw):
            raise urllib.error.URLError("offline test: network not mocked")
        monkeypatch.setattr(urllib.request, "urlopen", offline)
    yield
    cloud_client.reset()
    config.reset_env_cache()


@pytest.fixture(autouse=True)
def _macos_platform(request, monkeypatch):
    """離線測試在哪個平台跑都固定用 macOS 的實作（既有斷言看的是 macOS 指令）；測 Windows 實作的測試用 windows fixture 切換。
    真機測試照這台電腦的平台"""
    if not any(request.node.get_closest_marker(m) for m in ("app", "live", "cloud")):
        monkeypatch.setattr(config, "WINDOWS", False)


@pytest.fixture
def windows(monkeypatch):
    """osapi 改用 Windows 的實作（系統 API 仍被 _guard_real_os 擋下，要自己換成假的）"""
    monkeypatch.setattr(config, "WINDOWS", True)
    monkeypatch.setitem(lexicon.APP_KIND, "Microsoft Edge", "browser")  # 詞庫在載入時就依平台挑 App，macOS 上沒有 Edge


@pytest.fixture(autouse=True)
def _guard_real_os(request, monkeypatch):
    """離線測試與雲端實測（-m cloud）不得碰到真的作業系統：產品程式載入系統 DLL、comtypes／winrt／Pillow、經 proc 起子程序都會被擋下，而且這個測試判失敗。
    需要這些操作的測試用 sh、find_env、native_calls 等模擬介面；真的要碰的標 app、live 或 real_os。回傳被擋下的操作（測防護本身時用 clear() 清掉）"""
    if any(request.node.get_closest_marker(m) for m in ("app", "live", "real_os")):
        yield []
        return
    blocked: list = []
    native_guard.install(monkeypatch.setattr, blocked)
    yield blocked
    assert blocked == [], f"測試繞過模擬介面，碰到真的作業系統：{blocked}"


@pytest.fixture
def clock():
    """可注入的假時鐘（support.clock.Clock）：clock.now += 秒數 推進，時間相關邏輯不要 sleep"""
    return Clock()


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    """假雲端：寫一個暫存 .env（金鑰 sk-TEST-7f3a9c）並把 cloud_client._post 換成假的。
    cloud.reply＝下一次回應的 message（dict），可設成函式 (body)→message 或 Exception；cloud.requests 記錄每次請求的 body"""
    env = tmp_path / "cloud.env"
    env.write_text(f"AI_API_URL=https://cloud.test\nAI_MODEL=TEST-LLM\nAI_API_KEY={KEY}\n", encoding="utf-8")
    env.chmod(0o600)
    monkeypatch.setattr(config, "ENV_PATH", env)
    config.reset_env_cache()
    cloud_client.reset()

    class Fake:
        key = KEY
        reply = {"content": "好的～"}
        requests: list = []

        def __call__(self, url, key, body, timeout):
            self.requests.append(body)
            reply = self.reply(body) if callable(self.reply) else self.reply
            if isinstance(reply, Exception):
                raise reply
            return {"choices": [{"message": reply}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}}

    fake = Fake()
    fake.requests = []
    monkeypatch.setattr(cloud_client, "_post", fake)
    return fake


@pytest.fixture(autouse=True)
def _isolate_catalog(monkeypatch):
    """離線測試不能依賴這台電腦裝了哪些 App，也不能真的跑 mdfind：已安裝 App 清單固定為空（只剩詞庫），
    選擇清單每個測試各自獨立。需要已安裝 App 的測試用 installed_apps fixture 加。"""
    from mac_ai.router.state import choices, sources, weather_followup
    from mac_ai.router.intent import catalog
    monkeypatch.setattr(catalog, "_scan_installed", lambda: {})
    monkeypatch.setattr(catalog, "DEFAULT", catalog.Catalog())
    monkeypatch.setattr(choices, "STORE", choices.ChoiceStore())
    monkeypatch.setattr(sources, "STORE", sources.SourceStore())
    monkeypatch.setattr(weather_followup, "STORE", weather_followup.FollowupStore())
    yield


@pytest.fixture(autouse=True)
def _isolate_front(request, monkeypatch):
    """離線測試不能依賴這台電腦現在最前面是哪個 App：前景固定為『讀不到』。需要前景的測試用 front fixture 設定。
    真實 App 測試（-m app）要讀真的前景，不套用。"""
    if request.node.get_closest_marker("app") is not None:
        yield
        return
    monkeypatch.setattr(os_front, "read_front", lambda: None)
    monkeypatch.setattr(os_front, "read_host", lambda app: "")
    yield


_MUSIC_TEMPLATE: dict = {}
_MUSIC_TEMPLATE_LOCK = threading.Lock()


def _music_template() -> Path:
    """用真的 ensure_schema（alembic）建一份空的 head 資料庫，整個測試程序只建一次，之後每個測試複製它（不用每次載入 alembic）"""
    with _MUSIC_TEMPLATE_LOCK:
        if "path" not in _MUSIC_TEMPLATE:
            folder = Path(tempfile.mkdtemp(prefix="music_template_"))
            atexit.register(shutil.rmtree, folder, ignore_errors=True)
            path = folder / "music.sqlite3"
            assert db.ensure_schema(path).ok
            _MUSIC_TEMPLATE["path"] = path
        return _MUSIC_TEMPLATE["path"]


def _copy_template_ensure(path: Path) -> db.EnsureResult:
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_music_template(), path)
    return db.EnsureResult(True)


@pytest.fixture(autouse=True)
def _isolate_music_db(monkeypatch, tmp_path):
    """點歌偏好資料庫一律指到暫存目錄，絕對不寫專案的 data/。預設『還沒啟動』（conn() 是 None：照常播放、不寫紀錄）；
    需要資料庫的測試用 music_db fixture 啟動它。亂數固定種子；時間（prefs_db._now）由需要的測試自己 monkeypatch"""
    from mac_ai.router.state import prefs_db
    path = tmp_path / "data" / "music.sqlite3"
    monkeypatch.setattr(prefs_db, "MUSIC_DB", db.MusicDb(path, ensure=_copy_template_ensure))
    monkeypatch.setattr(prefs_db, "_rng", random.Random(0))
    yield
    prefs_db.MUSIC_DB.close()


@pytest.fixture
def music_db():
    """啟動並等準備好的點歌資料庫（暫存目錄、schema 是複製來的空 head 庫）。回傳 prefs_db.MUSIC_DB；conn() 給呼叫端執行緒自己的連線"""
    from mac_ai.router.state import prefs_db
    prefs_db.MUSIC_DB.start()
    assert prefs_db.MUSIC_DB.wait_ready(30) and prefs_db.MUSIC_DB.ready
    return prefs_db.MUSIC_DB


FAKE_PID = 4242


@pytest.fixture(autouse=True)
def awake_spawns(request, monkeypatch):
    """離線測試不得真的起 caffeinate：macos.power._spawn_caffeinate 換成記錄器（記秒數），回傳假的程序。
    假程序的 poll() 回 None（還在跑）、terminate() 會記下來；真實 App 測試（-m app）不套用"""
    from mac_ai.router.macos import power
    monkeypatch.setattr(power, "_awake", None)
    if request.node.get_closest_marker("app") is not None:
        yield None
        return

    class FakeProc:
        def __init__(self, seconds):
            self.seconds, self.terminated = seconds, False

        def poll(self):
            return 0 if self.terminated else None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.terminated = True

    spawns: list = []

    def spawn(seconds):
        spawns.append(FakeProc(seconds))
        return spawns[-1]

    monkeypatch.setattr(power, "_spawn_caffeinate", spawn)
    yield spawns


@pytest.fixture(autouse=True)
def native_calls(request, monkeypatch):
    """離線測試不得真的對 App 下指令：native 的底層操作一律攔下，記成字串（給測試檢查），預設回傳成功。
    格式：window close／menu [ command／menu 檢視/終端／button <pattern>／button_in_window <pattern>／mediakey <key>／key 121。
    要模擬失敗時改 native_calls.result（例如 "missing"）。真實 App 測試（-m app）不套用"""
    class Calls(list):
        result = "ok"
    calls = Calls()
    if request.node.get_closest_marker("app") is not None:
        yield calls
        return

    def rec(text, ret=None):
        calls.append(text)
        return calls.result if ret is None else ret

    monkeypatch.setattr(native, "window_op", lambda pid, op: rec(f"window {op}"))
    monkeypatch.setattr(native, "press_menu", lambda pid, chars="", mods=(), path=None: (
        rec(f"menu {'/'.join(p[0] for p in path)}" if path else f"menu {chars} {'+'.join(mods)}"), ""))
    monkeypatch.setattr(native, "press_button", lambda pid, pattern: rec(f"button {pattern}"))
    monkeypatch.setattr(native, "press_button_in_window", lambda pid, pattern: rec(f"button_in_window {pattern}"))
    monkeypatch.setattr(native, "post_media_key", lambda key: rec(f"mediakey {key}"))
    monkeypatch.setattr(native, "post_key", lambda code, mods=(): rec(f"key {code}" + (f" {'+'.join(mods)}" if mods else "")))
    yield calls


@pytest.fixture
def runner(monkeypatch):
    """背景任務執行器換成 ManualRunner（不起執行緒、假時鐘），裝成 task_runner.RUNNER：雲端的 Agent 線會在這裡建立任務。
    process_voice_command 之後用 runner.finish() 把任務跑完並講一輪旁白；runner.tasks、runner.of("narration"|"task") 看結果"""
    from mac_ai.router import task_runner
    from support.tasks import ManualRunner
    run = ManualRunner(log=lambda s: None)
    monkeypatch.setattr(task_runner, "RUNNER", run)
    return run


@pytest.fixture
def front(monkeypatch):
    """設定前景 App：front("Safari")、front("Safari", host="www.facebook.com")；front(None)＝讀不到。
    回傳的 reads 記錄讀取（App 名稱；讀網址記 ("host", App)）"""
    reads = []

    def setup(app, host=""):
        fc = None if app is None else context.FrontContext(app, lexicon.APP_KIND.get(app, "other"), FAKE_PID)

        def fake():
            reads.append(app)
            return fc

        def fake_host(name):
            reads.append(("host", name))
            return host
        monkeypatch.setattr(os_front, "read_front", fake)
        monkeypatch.setattr(os_front, "read_host", fake_host)
        return reads
    return setup


@pytest.fixture
def installed_apps(monkeypatch):
    """設定『已安裝』的 App：{顯示名稱或別名: 標準名稱}（key 會轉成 compact）"""
    from mac_ai.router.intent import catalog
    from mac_ai.router.text import lexicon

    def setup(mapping):
        index = {lexicon._compact(k): v for k, v in mapping.items()}
        monkeypatch.setattr(catalog, "_scan_installed", lambda: dict(index))
        monkeypatch.setattr(catalog, "DEFAULT", catalog.Catalog())
    return setup


@pytest.fixture
def find_env(monkeypatch, tmp_path):
    """檔案搜尋用的假環境：HOME 換成暫存資料夾，mdfind 回傳 env.mdfind_paths（或拋 env.mdfind_error），
    open 等其他指令只記錄。env.touch 在假家目錄建檔；env.opens() 取出所有 open 呼叫"""
    import os
    import types
    home = tmp_path.resolve() / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows 的 expanduser 看這個
    env = types.SimpleNamespace(home=home, calls=[], mdfind_paths=[], mdfind_error=None)

    def fake_run(cmd, **kw):
        env.calls.append(cmd)
        if cmd[0] == "mdfind":
            if env.mdfind_error is not None:
                raise env.mdfind_error
            return subprocess.CompletedProcess(cmd, 0, "\n".join(str(p) for p in env.mdfind_paths), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def touch(rel, mtime=None, mode=None):
        path = home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        if mode is not None:
            path.chmod(mode)
        return path

    monkeypatch.setattr(subprocess, "run", fake_run)
    env.touch = touch
    env.opens = lambda: [c for c in env.calls if c[0] == "open"]
    env.mdfinds = lambda: [c for c in env.calls if c[0] == "mdfind"]
    return env


class ShCalls(list):
    """sh 記錄的指令清單；sh.fail(cmd, ..., stderr=) 讓指定指令回傳結束碼 1"""
    failing = ()
    stderr = "boom"

    def fail(self, *cmds, stderr="boom"):
        self.failing, self.stderr = cmds, stderr


@pytest.fixture
def sh(monkeypatch):
    """記錄所有 subprocess.run 呼叫，不真的執行（預設一律回傳結束碼 0；用 sh.fail(指令) 讓某些指令失敗）"""
    calls = ShCalls()

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd in calls.failing:
            return subprocess.CompletedProcess(cmd, 1, "", calls.stderr)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


@pytest.fixture
def voice_vad(monkeypatch):
    """跑整個收音迴圈的測試用真的 Silero VAD；沒有模型檔（例如 CI）時換成聽不到語音的替身，這些測試不看 VAD 的判斷"""
    if not config.VAD_MODEL_PATH.exists():
        silent = type("SilentVad", (), {"infer_ms": (), "feed": lambda self, pcm: [], "reset": lambda self: None})
        monkeypatch.setattr("mac_ai.assistant.SileroVad", silent)


@pytest.fixture
def projects(monkeypatch, tmp_path):
    """以暫存資料夾取代真實專案清單：mac_ai_control（含別名『語音助手』）、other_proj（靠掃描）"""
    for name in ("mac_ai_control", "other_proj"):
        (tmp_path / name).mkdir()
    (tmp_path / ".hidden").mkdir()
    monkeypatch.setattr(lexicon, "PROJECT_ROOTS", [str(tmp_path)])
    monkeypatch.setitem(r.LEXICON, "projects", [
        {"name": "mac_ai_control", "aliases": ["語音助手"], "path": str(tmp_path / "mac_ai_control")}])
    return tmp_path


LAYERS = ("unit", "flow", "runtime")  # tests/ 下的分層目錄；real/ 另有 live／cloud／app marker


def pytest_collection_modifyitems(items):
    """依所在目錄自動加上層級 marker：pytest -m unit（快速回饋）、-m "unit or flow"…
    層級看 tests/ 底下的第一層目錄，所以 tests/unit/intent/ 這種子資料夾也算 unit"""
    tests_dir = Path(__file__).resolve().parent
    for item in items:
        parts = item.path.resolve().relative_to(tests_dir).parts if item.path.resolve().is_relative_to(tests_dir) else ()
        layer = parts[0] if len(parts) > 1 else ""
        if layer in LAYERS:
            item.add_marker(getattr(pytest.mark, layer))
