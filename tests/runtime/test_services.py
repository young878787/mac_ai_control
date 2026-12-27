"""子程序服務管理：就緒檢查、啟動沿用、STT 授權判斷、SIGINT→SIGTERM→SIGKILL 收尾、指令組裝"""
import io
import json
import socket
import subprocess
import sys
import textwrap
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from mac_ai import config, services
from mac_ai.services import Service, ServiceError, probe, stop_all
from support.real import REAL_URLOPEN


@pytest.fixture(autouse=True)
def real_http(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", REAL_URLOPEN)


@pytest.fixture
def started():
    """收集測試中啟動的子程序，結束時一律收掉"""
    procs = []
    yield procs
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def health_server():
    """回傳 start(body, status=200) → url；/health 回應指定內容"""
    servers = []

    def start(body, status=200):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()  # 收尾不等預設 0.5 s 輪詢
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}/health"

    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def py_service(tmp_path, script, port=None, **kw) -> Service:
    kw.setdefault("health_url", f"http://127.0.0.1:{port or free_port()}/health")
    return Service(name="假服務", cmd=[sys.executable, "-u", "-c", textwrap.dedent(script)], cwd=tmp_path,
                   log_path=tmp_path / "logs" / "fake.log", **kw)


SERVE_HEALTH = """
    import json, socket, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(HEALTH).encode())
        def log_message(self, *a): pass
    socket.getfqdn = lambda host: host  # HTTPServer 啟動時會反查主機名稱，在 macOS 上可能要等很久
    HTTPServer(("127.0.0.1", {port}), H).serve_forever()
"""


# ---------- probe ----------
def test_probe_returns_json_dict(health_server):
    assert probe(health_server({"status": "ok", "auth": "authorized"})) == {"status": "ok", "auth": "authorized"}


def test_probe_non_json_200_is_empty_dict(health_server):
    assert probe(health_server(b"OK")) == {}


def test_probe_error_status_or_unreachable_is_none(health_server):
    assert probe(health_server({"x": 1}, status=503)) is None
    assert probe(f"http://127.0.0.1:{free_port()}/health") is None


@pytest.mark.parametrize("wrap", [lambda e: e, urllib.error.URLError])
def test_probe_asks_again_when_the_connection_is_reset(monkeypatch, wrap):
    """Windows 本機連線偶爾被系統重設：那個埠有人在聽，不能當成沒有服務（會多起一個）；連不上則不重試"""
    replies = [wrap(ConnectionResetError(10054, "reset")), wrap(ConnectionResetError(10054, "reset")), io.BytesIO(b'{"status": "ok"}')]
    calls = []

    def fake(url, timeout):
        calls.append(url)
        if isinstance(replies[0], Exception):
            raise replies.pop(0)
        return replies[0]
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    assert probe("http://127.0.0.1:1/health") == {"status": "ok"} and len(calls) == 3
    calls.clear()
    replies[:] = [wrap(ConnectionResetError(10054, "reset")) for _ in range(9)]
    assert probe("http://127.0.0.1:1/health") is None and len(calls) == 3
    calls.clear()
    replies[:] = [wrap(ConnectionRefusedError(10061, "refused"))]
    assert probe("http://127.0.0.1:1/health") is None and len(calls) == 1


# ---------- 啟動與就緒 ----------
def test_start_wait_ready_and_stop_a_real_child(tmp_path, started):
    port = free_port()
    svc = py_service(tmp_path, SERVE_HEALTH.replace("{port}", str(port)).replace("HEALTH", "{'status': 'ok'}"), port)
    svc.start()
    started.append(svc.proc)
    svc.wait_ready(timeout=10, poll_s=0.05)
    assert svc.alive() and not svc.reused
    t = time.monotonic()
    stop_all([svc])
    assert not svc.alive() and time.monotonic() - t < 3


def test_wait_ready_reports_early_exit_with_log_tail(tmp_path, started):
    svc = py_service(tmp_path, "print('boom: port in use'); raise SystemExit(3)")
    svc.start()
    started.append(svc.proc)
    with pytest.raises(ServiceError, match=r"提前結束（結束碼 3）") as e:
        svc.wait_ready(timeout=10, poll_s=0.05)
    assert "boom: port in use" in str(e.value)


def test_wait_ready_times_out_when_child_never_serves(tmp_path, started):
    svc = py_service(tmp_path, "import time; time.sleep(60)")
    svc.start()
    started.append(svc.proc)
    with pytest.raises(ServiceError, match="0.3s 內未就緒"):
        svc.wait_ready(timeout=0.3, poll_s=0.05)


def test_start_reuses_healthy_server_and_never_stops_it(tmp_path, health_server):
    stopped = []
    svc = Service(name="既有", cmd=["/nonexistent/should-not-run"], health_url=health_server({"status": "ok"}),
                  cwd=tmp_path, log_path=tmp_path / "x.log", after_stop=lambda: stopped.append(1))
    svc.start()
    svc.wait_ready(timeout=0.1)
    assert svc.reused and svc.proc is None
    stop_all([svc])
    assert stopped == []


def test_start_failure_to_spawn_is_a_service_error(tmp_path):
    svc = Service(name="壞掉", cmd=["/nonexistent/bin"], health_url=f"http://127.0.0.1:{free_port()}/health",
                  cwd=tmp_path, log_path=tmp_path / "x.log")
    with pytest.raises(ServiceError, match="無法啟動"):
        svc.start()


def test_ready_callable_decides_readiness(tmp_path, started):
    port = free_port()
    script = SERVE_HEALTH.replace("{port}", str(port)).replace("HEALTH", "{'auth': 'not_determined'}")
    svc = py_service(tmp_path, script, port, ready=lambda h: h.get("auth") == "authorized")
    svc.start()
    started.append(svc.proc)
    with pytest.raises(ServiceError, match="未就緒"):
        svc.wait_ready(timeout=0.5, poll_s=0.05)


# ---------- STT 授權判斷 ----------
@pytest.mark.parametrize("health, expected", [
    ({"status": "ok", "auth": "authorized"}, True),
    ({"status": "ok", "auth": "not_determined"}, False),
    ({"status": "starting", "auth": "authorized"}, False),
    ({}, False),
])
def test_stt_ready(health, expected):
    assert services._stt_ready(health) is expected


def test_stt_denied_is_fatal_with_instructions():
    with pytest.raises(ServiceError, match="語音辨識"):
        services._stt_ready({"status": "ok", "auth": "denied"})


# ---------- 結束清理 ----------
IGNORE = """
    import signal, time
    for s in {signals}:
        signal.signal(s, signal.SIG_IGN)
    print("ready", flush=True)
    time.sleep(60)
"""


def wait_for_log(svc, text):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if text in svc._log_tail():
            return
        time.sleep(0.02)
    raise AssertionError(f"log 沒有出現 {text!r}")


@pytest.mark.parametrize("ignored", [["signal.SIGINT"], ["signal.SIGINT", "signal.SIGTERM"]])
def test_stop_all_escalates_when_child_ignores_signals(tmp_path, started, ignored):
    svc = py_service(tmp_path, IGNORE.replace("{signals}", f"[{', '.join(ignored)}]"))
    svc.start()
    started.append(svc.proc)
    wait_for_log(svc, "ready")
    stop_all([svc], sigint_grace=0.2, sigterm_grace=0.2)
    assert not svc.alive()


def test_stop_all_stops_services_in_parallel(tmp_path, started):
    svcs = [py_service(tmp_path, IGNORE.replace("{signals}", "[signal.SIGINT]")) for _ in range(2)]
    for s in svcs:
        s.log_path = tmp_path / "logs" / f"{id(s)}.log"
        s.start()
        started.append(s.proc)
    for s in svcs:
        wait_for_log(s, "ready")
    t = time.monotonic()
    stop_all(svcs, sigint_grace=0.5, sigterm_grace=0.5)
    assert not any(s.alive() for s in svcs)
    assert time.monotonic() - t < 1.5  # 並行：約一個寬限期，而不是兩個


def test_after_stop_runs_for_started_services(tmp_path, started):
    ran = []
    svc = py_service(tmp_path, "import time; time.sleep(60)", after_stop=lambda: ran.append(1))
    svc.start()
    started.append(svc.proc)
    stop_all([svc], sigint_grace=1)
    assert ran == [1]


# ---------- STT 後端清理 ----------
macos_only = pytest.mark.skipif(sys.platform == "win32", reason="只清理 macos-stt 的 .app 後端（用 ps 確認身分）")


def spawn_sleeper(started, marker):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", marker])
    started.append(p)
    return p


@macos_only
def test_kill_stt_backend_kills_macstt_process(tmp_path, started):
    victim = spawn_sleeper(started, "/x/MacSTT.app/Contents/MacOS/macstt")
    pid_file = tmp_path / "pid"
    pid_file.write_text(str(victim.pid))
    services.kill_stt_backend(str(pid_file))
    assert victim.wait(timeout=5) is not None


@macos_only
def test_kill_stt_backend_leaves_unrelated_process_alone(tmp_path, started):
    bystander = spawn_sleeper(started, "unrelated")
    pid_file = tmp_path / "pid"
    pid_file.write_text(str(bystander.pid))  # 過期的 PID 檔剛好指到別的程序
    services.kill_stt_backend(str(pid_file))
    assert bystander.poll() is None


@macos_only
def test_kill_stt_backend_ps_timeout_kills_nothing(tmp_path, started, monkeypatch):
    """2026-11-26：ps 逾時就確認不了是不是 MacSTT，不送訊號"""
    victim = spawn_sleeper(started, "/x/MacSTT.app/Contents/MacOS/macstt")
    pid_file = tmp_path / "pid"
    pid_file.write_text(str(victim.pid))

    def hang(cmd, **kw):
        assert kw["timeout"] == 2.0
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(services.subprocess, "run", hang)
    services.kill_stt_backend(str(pid_file))
    assert victim.poll() is None


@macos_only
@pytest.mark.parametrize("content", [None, "", "not-a-pid", "99999999"])
def test_kill_stt_backend_ignores_missing_or_bad_pid_file(tmp_path, content):
    pid_file = tmp_path / "pid"
    if content is not None:
        pid_file.write_text(content)
    services.kill_stt_backend(str(pid_file))


# ---------- 指令組裝 ----------
def test_stt_service_command_uses_its_own_venv_and_vocab(monkeypatch, tmp_path):
    fake_python = tmp_path / "python"
    fake_python.write_text("")
    monkeypatch.setattr(config, "STT_PYTHON", fake_python)
    svc = services.stt_service()
    assert svc.cmd[0] == str(fake_python)
    assert Path(svc.cmd[1]) == config.STT_DIR / "start.py" and svc.cmd[2] == "serve"
    assert svc.cmd[svc.cmd.index("--vocab") + 1] == str(config.STT_HINTS_PATH)
    assert svc.cmd[svc.cmd.index("--port") + 1] == str(config.STT_PORT)
    assert svc.after_stop is services.kill_stt_backend


def test_stt_service_without_its_venv_explains_how_to_fix(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "STT_PYTHON", tmp_path / "missing" / "python")
    with pytest.raises(ServiceError, match="uv sync"):
        services.stt_service()


# ---------- 備用辨識引擎 X-ASR ----------
def make_xasr_dir(tmp_path, missing=()):
    model = tmp_path / "x-asr"
    model.mkdir()
    for name in (*services.XASR_MODEL_FILES, config.XASR_TOKENS):
        if name not in missing:
            (model / name).write_text("")
    return model


def test_xasr_service_runs_the_project_server_with_the_main_python(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "XASR_MODEL_DIR", make_xasr_dir(tmp_path))
    svc = services.xasr_stt_service()
    assert svc.cmd == [sys.executable, "-m", "mac_ai.stt.xasr_server", "--port", str(config.STT_PORT)]
    assert svc.health_url == f"{config.STT_URL}/health" and svc.cwd == config.ROOT
    assert svc.log_path == config.SERVICE_LOG_DIR / "stt.log"


def test_xasr_service_needs_no_macos_authorization_pid_file_or_cleanup(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "XASR_MODEL_DIR", make_xasr_dir(tmp_path))
    svc = services.xasr_stt_service()
    assert svc.after_stop is None and svc.ready is not services._stt_ready


@pytest.mark.parametrize("health, expected", [
    ({"status": "ok", "engine": "xasr", "model": "m"}, True),
    ({"status": "starting", "engine": "xasr"}, False),
    ({"status": "ok", "auth": "authorized"}, False),  # 8765 埠上是 macos-stt 在跑：不能當成 xasr 沿用
    ({}, False),
])
def test_xasr_ready_only_for_the_xasr_engine(health, expected):
    assert services._xasr_ready(health) is expected


def test_macos_stt_is_not_ready_when_xasr_holds_the_port():
    assert services._stt_ready({"status": "ok", "engine": "xasr"}) is False  # 反過來也一樣：沒有授權欄位就不是 macos-stt


def test_xasr_service_without_model_files_lists_them_and_points_to_readme(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "XASR_MODEL_DIR", make_xasr_dir(tmp_path, missing=("encoder.int8.onnx", config.XASR_TOKENS)))
    with pytest.raises(ServiceError) as info:
        services.xasr_stt_service()
    message = str(info.value)
    assert "encoder.int8.onnx" in message and config.XASR_TOKENS in message and "decoder.onnx" not in message
    assert str(config.XASR_MODEL_DIR) in message and "README" in message


def test_xasr_service_without_model_dir_is_a_service_error(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "XASR_MODEL_DIR", tmp_path / "nothing")
    with pytest.raises(ServiceError, match="找不到 X-ASR 模型檔"):
        services.xasr_stt_service()


@pytest.mark.skipif(not (config.XASR_MODEL_DIR / "encoder.int8.onnx").is_file(), reason="沒有 X-ASR 模型檔（下載方式見 README）")
def test_xasr_service_really_starts_and_stops_a_real_server(tmp_path, started, monkeypatch):
    port = free_port()
    monkeypatch.setattr(config, "STT_PORT", port)
    monkeypatch.setattr(config, "STT_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(config, "SERVICE_LOG_DIR", tmp_path)
    svc = services.xasr_stt_service()
    svc.start()
    started.append(svc.proc)
    svc.wait_ready(30)
    health = probe(svc.health_url)
    assert health["engine"] == "xasr" and health["status"] == "ok" and health["sessions_active"] == 0
    stop_all([svc])
    assert not svc.alive() and probe(svc.health_url) is None


def test_stopping_the_xasr_server_runs_its_cleanup(tmp_path, started):
    """2026-12-27：Windows 的收尾訊號是 CTRL_BREAK，沒接的話程序當場結束，每次都在暫存資料夾留下一份熱詞檔"""
    port, closed = free_port(), tmp_path / "closed"
    svc = py_service(tmp_path, f"""
        import sys
        sys.path.insert(0, {str(config.ROOT)!r})
        from pathlib import Path
        from mac_ai.stt import xasr_server
        class Engine:
            model_name, hotwords, hotwords_skipped = "假模型", 0, 0
            def __init__(self, *a): pass
            def close(self): Path({str(closed)!r}).write_text("x")
        xasr_server.SherpaEngine = Engine
        sys.exit(xasr_server.main(["--port", "{port}"]))
    """, port=port)
    svc.start()
    started.append(svc.proc)
    svc.wait_ready(15, poll_s=0.05)
    begin = time.monotonic()
    stop_all([svc], sigint_grace=5.0)
    assert closed.exists() and svc.proc.returncode == 0 and time.monotonic() - begin < 4.0


# ---------- 桌面角色介面（Electron） ----------
def make_ui_dir(tmp_path, electron=True, core=True):
    ui = tmp_path / "desktop"
    (ui / "vendor").mkdir(parents=True)
    if electron:
        (ui / "node_modules" / "electron" / "dist" / "Electron.app" / "Contents" / "MacOS").mkdir(parents=True)
        (ui / "node_modules" / "electron" / "dist" / "Electron.app" / "Contents" / "MacOS" / "Electron").write_text("")
        (ui / "node_modules" / "electron" / "path.txt").write_text("Electron.app/Contents/MacOS/Electron")
    if core:
        (ui / "vendor" / "live2dcubismcore.min.js").write_text("")
    return ui


def test_find_electron_and_readiness_checks(tmp_path, monkeypatch):
    model = tmp_path / "m.model3.json"
    monkeypatch.setattr(config, "UI_MODEL_PATH", model)
    monkeypatch.setattr(config, "UI_DIR", make_ui_dir(tmp_path, electron=False))
    assert services.find_electron() is None
    assert "npm install" in services.check_ui_ready()
    monkeypatch.setattr(config, "UI_DIR", make_ui_dir(tmp_path / "b", core=False))
    assert services.find_electron().name == "Electron"
    assert "Cubism Core" in services.check_ui_ready()
    monkeypatch.setattr(config, "UI_DIR", make_ui_dir(tmp_path / "c"))
    assert "找不到 Live2D 模型" in services.check_ui_ready()
    model.write_text("{}")
    assert services.check_ui_ready() is None


def test_ui_model_argument_overrides_the_default(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "UI_DIR", make_ui_dir(tmp_path))
    monkeypatch.setattr(config, "UI_MODEL_PATH", tmp_path / "default.model3.json")
    other = tmp_path / "other.model3.json"
    assert str(other) in services.check_ui_ready(other)
    other.write_text("{}")
    assert services.check_ui_ready(other) is None
    assert services.ui_service("ws://127.0.0.1:1/?token=t", "http://127.0.0.1:1/health", other).env["MAC_AI_UI_MODEL"] == str(other)


def test_ui_service_is_ready_only_when_a_ui_client_is_connected(tmp_path, monkeypatch):
    monkeypatch.setenv("ELECTRON_RUN_AS_NODE", "1")  # 從 VS Code 終端機啟動時會有；留著 Electron 只會當 Node 跑
    monkeypatch.setattr(config, "UI_DIR", make_ui_dir(tmp_path))
    svc = services.ui_service("ws://127.0.0.1:1/?token=t", "http://127.0.0.1:1/health")
    assert svc.cmd[0].endswith("Electron") and svc.cmd[1] == str(config.UI_DIR)
    assert svc.env["MAC_AI_UI_URL"] == "ws://127.0.0.1:1/?token=t" and svc.env["MAC_AI_UI_MODEL"] == str(config.UI_MODEL_PATH)
    assert "ELECTRON_RUN_AS_NODE" not in svc.env
    assert svc.ready({"status": "ok", "clients": 0}) is False
    assert svc.ready({"status": "ok", "clients": 1}) is True
