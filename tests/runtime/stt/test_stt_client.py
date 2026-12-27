"""SttClient：WebSocket 協定、重連、端點偵測模式的 flush 與延遲紀錄（假 STT server、假 VAD、注入時鐘）"""
import socket
import threading
import time

import pytest

from mac_ai import config
from mac_ai.stt.client import SttClient
from support.clock import Clock
from support.stt import FakeAudio, FakeSttServer, wait_until

FRAME = b"\x01\x00" * 3200  # 0.2 s、16 kHz、int16
WINDOW = b"\x01\x00" * 512  # 32 ms（一個 VAD 窗）


@pytest.fixture
def server_factory():
    servers = []

    def make(**kw):
        servers.append(FakeSttServer(**kw))
        return servers[-1]

    yield make
    for s in servers:
        s.stop()


@pytest.fixture
def running():
    """啟動客戶端執行緒，測試結束時一定停止"""
    started = []

    def start(client):
        stop = threading.Event()
        thread = threading.Thread(target=client.run, args=(stop,), daemon=True)
        thread.start()
        started.append((stop, thread))
        return stop, thread

    yield start
    for stop, thread in started:
        stop.set()
        thread.join(timeout=5)


def test_sends_config_then_audio_and_delivers_events_in_order(server_factory, running):
    events_from_stt = [
        {"type": "partial", "text": "露醬"},
        {"type": "utterance", "text": "露醬，打開小算盤"},
        {"type": "final", "text": "把音量調到 30", "confidence": 1.0},
    ]
    server = server_factory(events=events_from_stt)
    audio, got = FakeAudio([FRAME, FRAME, FRAME]), []
    running(SttClient(audio, got.append, url=server.url, hints=["露醬", "Chrome"]))

    assert wait_until(lambda: len(server.frames) == 3 and len(got) == 4)
    assert server.configs == [{"type": "config", "lang": "zh-TW", "sample_rate": 16000, "hints": ["露醬", "Chrome"],
                               "multi_utterance": config.STT_MULTI_UTTERANCE,
                               "vad_flush_seconds": config.STT_VAD_FLUSH_S,
                               "flush_pre_delay_seconds": config.STT_FLUSH_PRE_DELAY_S}]
    assert server.frames == [FRAME, FRAME, FRAME]
    assert got == [{"type": "connected"}, *events_from_stt]


def test_stop_closes_politely_and_returns_promptly(server_factory, running):
    server = server_factory()
    got = []
    stop, thread = running(SttClient(FakeAudio([FRAME]), got.append, url=server.url))
    assert wait_until(lambda: {"type": "connected"} in got)
    t = time.monotonic()
    stop.set()
    thread.join(timeout=3)
    assert not thread.is_alive() and time.monotonic() - t < 2
    assert wait_until(lambda: server.closed_by_client)


def test_reconnects_after_server_drops_connection(server_factory, running):
    server = server_factory(drop_first=True)
    audio, got = FakeAudio([FRAME] * 100, pace=0.02), []  # 持續出幀：第一條連線掛掉時還有音訊留給第二條
    running(SttClient(audio, got.append, url=server.url, reconnect_min_s=0.05))

    assert wait_until(lambda: server.connections >= 2 and len(server.frames) >= 1)
    kinds = [e["type"] for e in got]
    assert kinds[:3] == ["connected", "disconnected", "connected"]
    assert audio.drained >= 2  # 每次連上都丟掉累積的舊音訊
    assert len(server.configs) >= 2


def test_unreachable_server_keeps_retrying_and_stop_still_works(running):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    got = []
    stop, thread = running(SttClient(FakeAudio(), got.append, url=f"ws://127.0.0.1:{port}/stream",
                                     reconnect_min_s=0.05, reconnect_max_s=0.1))
    assert wait_until(lambda: sum(e["type"] == "disconnected" for e in got) >= 3, timeout=10)  # Windows 連沒開的埠約 2 秒才回報被拒絕（重送 SYN）
    t = time.monotonic()
    stop.set()
    thread.join(timeout=3)
    assert not thread.is_alive() and time.monotonic() - t < 1


def test_backoff_doubles_up_to_max(running, monkeypatch):
    """連不上時等待時間 min → 2×min → … 不超過 max；用實際重試間隔檢查。連線換成立刻被拒絕，間隔才只有等待時間（真的埠見上一個測試）"""
    from mac_ai.stt import client

    def refused(*a, **kw):
        raise ConnectionRefusedError("refused")
    monkeypatch.setattr(client, "connect", refused)
    stamps = []
    running(SttClient(FakeAudio(), lambda e: stamps.append(time.perf_counter()), url="ws://127.0.0.1:1/stream",
                      reconnect_min_s=0.1, reconnect_max_s=0.2))
    assert wait_until(lambda: len(stamps) >= 4)
    gaps = [b - a + 0.016 for a, b in zip(stamps, stamps[1:])]  # Windows 的等待以 15.6 ms 為一格，可能早一格醒
    assert gaps[0] >= 0.1 and gaps[1] >= 0.2 and max(gaps) < 0.5  # 第三次起固定 0.2，不再加倍


def test_error_event_is_passed_through(server_factory, running):
    err = {"type": "error", "code": "too_many_sessions", "message": "session limit reached (max=3)"}
    server = server_factory(events=[err])
    got = []
    running(SttClient(FakeAudio(), got.append, url=server.url))
    assert wait_until(lambda: err in got)


class FakeVad:
    """每個 chunk 剛好一窗：依序吐出預設的機率；每吐一個，假時鐘前進 32 ms"""

    def __init__(self, probs, clock):
        self.probs = list(probs)
        self._clock = clock
        self.infer_ms = [0.1]
        self.resets = 0

    def feed(self, pcm):
        self._clock.now += 0.032
        return [self.probs.pop(0) if self.probs else 0.0]

    def reset(self):
        self.resets += 1


def _endpoint_client(server, probs, *, flush, clock=None, chunk=FRAME, **kw):
    from mac_ai.stt.endpoint import EndpointDetector
    clock = clock or Clock(0.0)
    records = []
    audio = FakeAudio([chunk] * 60, pace=0.01)
    detector = EndpointDetector(decide=flush, classifier=lambda t: "complete", silence_complete_s=0.35, partial_stable_s=0.25, no_text_reset_s=9)
    client = SttClient(audio, lambda e: None, url=server.url, vad=FakeVad(probs, clock), endpoint=detector, flush=flush,
                       latency_sink=records.append, clock=clock, **kw)
    return client, records, detector


SPEECH_THEN_SILENCE = [0.9] * 8 + [0.05] * 60
PARTIAL_AT_5 = {5: [{"type": "partial", "text": "打開小算盤"}]}
FINAL = {"type": "final", "text": "打開小算盤", "timing": {"reason": "client_flush", "pre_delay_ms": 100, "finish_ms": 50}}


def test_client_mode_sends_one_flush_after_the_speech_frames_and_records_latency(server_factory, running):
    server = server_factory(after_frames=PARTIAL_AT_5, reply_on_flush=FINAL)
    client, records, _ = _endpoint_client(server, SPEECH_THEN_SILENCE, flush=True, pre_delay_s=0.1, vad_flush_s=3.0)
    running(client)

    assert wait_until(lambda: len(records) == 1)
    time.sleep(0.3)  # 之後不該再有第二次 flush
    assert len(server.flush_at_frame) == 1
    assert server.flush_at_frame[0] >= 8  # flush 排在最後一幀語音之後
    assert server.configs[0]["flush_pre_delay_seconds"] == 0.1 and server.configs[0]["vad_flush_seconds"] == 3.0
    r = records[0]
    assert r["mode"] == "client" and r["reason"] == "complete" and r["partial_at_endpoint"] == "打開小算盤"
    assert r["server"]["pre_delay_ms"] == 100 and r["final_text"] == "打開小算盤"
    # partial 在說完之前就到了（引擎說完後沒再更新）→ 走「未確認」的 0.6 s，不是 0.35 s
    assert r["endpoint_ms"] == pytest.approx(600, abs=70) and r["e2e_ms"] >= r["endpoint_ms"]
    assert r["finalize_ms"] is not None


def test_client_mode_numbers_each_final_and_gives_the_same_utt_id_to_event_and_latency_record(server_factory, running):
    server = server_factory(after_frames=PARTIAL_AT_5, reply_on_flush=FINAL)
    client, records, _ = _endpoint_client(server, SPEECH_THEN_SILENCE, flush=True, pre_delay_s=0.1, vad_flush_s=3.0)
    events = []
    client.on_event = events.append
    running(client)

    assert wait_until(lambda: len(records) == 1 and any(e.get("type") == "final" for e in events))
    final = next(e for e in events if e.get("type") == "final")
    assert final["utt_id"] == records[0]["utt_id"] == 1  # 路由器拿到的事件與 latency.jsonl 同一個編號


def test_without_endpoint_detection_events_are_passed_through_untouched(server_factory, running):
    server = server_factory(events=[{"type": "final", "text": "x"}])
    got = []
    running(SttClient(FakeAudio([FRAME]), got.append, url=server.url))
    assert wait_until(lambda: {"type": "final", "text": "x"} in got)  # 沒有端點偵測就不加 utt_id


def test_server_mode_never_sends_flush_but_still_records_server_vad_final(server_factory, running):
    server = server_factory(after_frames={**PARTIAL_AT_5, 40: [FINAL]})
    client, records, _ = _endpoint_client(server, SPEECH_THEN_SILENCE, flush=False)
    running(client)

    assert wait_until(lambda: len(records) == 1)
    assert server.flush_at_frame == []
    assert records[0]["mode"] == "server" and records[0]["reason"] == "server_vad"
    assert records[0]["speech_end"] is not None and records[0]["e2e_ms"] > 0
    assert records[0]["endpoint_ms"] is None and records[0]["finalize_ms"] is None  # 沒有決定／flush 也保留欄位（None）


def test_reconnect_resets_vad_and_detector(server_factory, running):
    server = server_factory(drop_first=True)
    client, _, _ = _endpoint_client(server, [], flush=True, reconnect_min_s=0.05)
    running(client)

    assert wait_until(lambda: server.connections >= 2 and client.vad.resets >= 2)  # 每次連線都重置，不帶上一條連線的狀態


def test_send_bundling_sends_fewer_messages_but_flush_still_follows_all_speech_audio(server_factory, running):
    server = server_factory(after_frames={2: [{"type": "partial", "text": "打開小算盤"}]}, reply_on_flush=FINAL)
    client, records, _ = _endpoint_client(server, SPEECH_THEN_SILENCE, flush=True, send_s=0.096, chunk=WINDOW)
    running(client)

    assert wait_until(lambda: len(records) == 1)
    assert len(server.flush_at_frame) == 1
    sent_before_flush = sum(len(f) for f in server.frames[:server.flush_at_frame[0]])
    assert sent_before_flush >= 8 * len(WINDOW)  # 說話的 8 窗都已送出，flush 才到
    assert len(server.frames) <= 21  # 60 窗每 3 窗一則（20 則），不是每窗一則


def test_t8_music_terms_correction_and_maintenance_do_not_touch_stt_hints(server_factory, running, tmp_path):
    """計畫 §7.1 T8：跑完拼音矯正與一次定時整理，SttClient 送出的 hints 仍和 vocab/stt_hints.txt 逐條相同、沒有被要求重連"""
    from mac_ai import db
    from mac_ai.router.state import music_prefs as mp

    hints_file = config.STT_HINTS_PATH
    file_bytes = hints_file.read_bytes()
    hints = hints_file.read_text(encoding="utf-8").splitlines()  # 和 main.py 讀的方式相同
    assert hints

    path = tmp_path / "m.sqlite3"
    assert db.ensure_schema(path).ok
    conn = db.connect(path)
    server = server_factory()
    audio, got = FakeAudio([FRAME] * 40, pace=0.01), []
    running(SttClient(audio, got.append, url=server.url, hints=hints))
    assert wait_until(lambda: len(server.frames) >= 1)

    now = 1_800_000_000.0
    for i, (title, artist) in enumerate([("稻香", "周杰倫"), ("晴天", "周杰倫"), ("光年之外", "鄧紫棋")] * 3):
        mp.upsert_video(conn, f"vid{i:08d}", title, artist, None, now)
        mp.learn_play(conn, query=title, source="ytm", title=title, channel=artist, artists=[artist], now=now + i,
                      video_id=f"vid{i:08d}")
    assert [mp.correct(conn, q, now + 100) for q in ("到香", "周杰論的情天", "光念之外")] == ["稻香", "周杰倫的晴天", "光年之外"]
    mp.maintain(conn, now + 7 * 86400)
    conn.close()

    assert wait_until(lambda: len(server.frames) == 40)
    assert server.connections == 1 and len(server.configs) == 1          # 沒有被要求重連
    assert server.configs[0]["hints"] == hints                           # 逐條相同
    assert [e["type"] for e in got if e["type"] in ("connected", "disconnected")] == ["connected"]
    assert hints_file.read_bytes() == file_bytes                         # 提示詞檔案也沒有被寫過


class FakeTurnModel:
    """假的 smart-turn：記下收到的音訊長度，回固定機率"""

    def __init__(self, prob):
        self.prob, self.sizes, self.infer_ms = prob, [], []

    def predict(self, pcm):
        self.sizes.append(len(pcm))
        self.infer_ms.append(1.2)
        return self.prob


def test_smart_turn_flush_gets_the_whole_turn_audio_and_is_recorded(server_factory, running):
    from mac_ai.stt.endpoint import EndpointDetector
    from mac_ai.stt.smart_turn import TurnProbe
    clock, records, model = Clock(0.0), [], FakeTurnModel(0.9)
    probe = TurnProbe(model)
    detector = EndpointDetector(classifier=lambda t: "unknown", partial_stable_s=0.1, no_text_reset_s=9, turn_probe=probe)
    server = server_factory(after_frames={12: [{"type": "partial", "text": "幫我想一下晚餐"}]}, reply_on_flush=FINAL)
    client = SttClient(FakeAudio([WINDOW] * 80, pace=0.01), lambda e: None, url=server.url, vad=FakeVad(SPEECH_THEN_SILENCE, clock),
                       endpoint=detector, flush=True, latency_sink=records.append, clock=clock, send_s=0.0, turn_probe=probe)
    running(client)

    assert wait_until(lambda: len(records) == 1)
    r = records[0]
    assert r["reason"] == "smart_turn" and r["smart_turn_prob"] == 0.9 and r["smart_turn_ms"] == 1.2
    assert len(model.sizes) == 1 and 0.5 * 32000 <= model.sizes[0] <= 60 * 1024  # 整輪（含開口前一點）：不為空、不超過收到的全部音訊
    assert len(server.flush_at_frame) == 1


def test_smart_turn_state_is_reset_on_each_connection(server_factory, running):
    from mac_ai.stt.endpoint import EndpointDetector
    from mac_ai.stt.smart_turn import TurnProbe
    clock = Clock(0.0)
    probe = TurnProbe(FakeTurnModel(0.9))
    probe.feed(WINDOW * 4, 1.0)
    detector = EndpointDetector(classifier=lambda t: "unknown", turn_probe=probe)
    server = server_factory()
    running(SttClient(FakeAudio(), lambda e: None, url=server.url, vad=FakeVad([], clock), endpoint=detector, flush=True,
                      clock=clock, turn_probe=probe))
    assert wait_until(lambda: server.connections >= 1 and len(probe._buf) == 0)  # 連線時丟掉上一條連線留下的音訊
