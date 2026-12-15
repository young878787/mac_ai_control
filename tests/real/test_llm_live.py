"""實機測試：需 mlx_vlm.server 已載入 LFM3-VL-2B-MLX-4bit。跑法: pytest -m live -s"""
import json
import shutil
import statistics
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

import mac_ai.router as r
from mac_ai import config

pytestmark = pytest.mark.live
REPEAT = 3


def _health():
    try:
        with urllib.request.urlopen(f"{config.MLX_VLM_URL}/health", timeout=3) as resp:
            return json.load(resp)
    except OSError:
        return None


@pytest.fixture(scope="module", autouse=True)
def server():
    h = _health()
    if h is None:
        pytest.skip("mlx_vlm.server 未啟動")
    return h


def test_server_health(server):
    assert server["status"] == "healthy"
    assert server["loaded_tool_parser"] == "qwen3_coder"
    assert "LFM3-VL-2B-MLX-4bit" in server["loaded_model"]
    assert server["apc_enabled"] is True  # 啟動時需 APC_ENABLED=1，否則每次重算工具定義，延遲約為兩倍


def test_warmup_then_latency_budget():
    r.warmup_llm()
    t = time.perf_counter()
    r.plan_slow_path("把螢幕調暗一點")
    assert time.perf_counter() - t < 5.0


def _names(calls):
    return [n for n, _ in calls]


# (語句, 檢查函式)；語句先經 normalize_utterance，與正式流程一致
CASES = [
    ("把螢幕調暗一點", lambda c: c[0][0] == "adjust_screen_brightness" and c[0][1]["direction"] == "down" and 1 <= c[0][1]["steps"] <= 16 and len(c) == 1),
    ("把螢幕調到最亮", lambda c: c == [("adjust_screen_brightness", {"direction": "up", "steps": 16})]),
    ("打開瀏覽器查一下台北天氣", lambda c: _names(c) == ["web_search_or_open_url"] and "台北天氣" in c[0][1]["query"]),
    ("幫我鎖定螢幕", lambda c: c == [("system_power_action", {"action": "lock_screen"})]),
    ("開深色模式", lambda c: c == [("system_power_action", {"action": "dark_mode_on"})]),   # D3：打開 ≠ 切換
    ("把聲音關掉", lambda c: c == [("set_system_volume", {"mute": True})]),
    ("把音量調到五十", lambda c: c == [("set_system_volume", {"level": 50})]),
    ("打開科索", lambda c: c == [("control_mac_app", {"app_name": "Cursor", "action": "open"})]),
    ("開谷哥瀏覽器查台北天氣", lambda c: _names(c) == ["web_search_or_open_url"]),
    ("幫我開 VS Code 然後關掉 Spotify", lambda c: sorted((a["app_name"], a["action"]) for _, a in c) == [("Spotify", "quit"), ("Visual Studio Code", "open")]),
    ("打開終端機，順便把螢幕調暗一點，還有開瀏覽器查一下台北天氣",
     lambda c: _names(c).count("control_mac_app") == 1 and _names(c).count("adjust_screen_brightness") == 1 and _names(c).count("web_search_or_open_url") == 1 and len(c) == 3),
    ("今天心情不錯", lambda c: _names(c) in ([], ["chat_reply"])),   # 兩種都會觸發 chat call（D6）
]


@pytest.mark.parametrize("utterance,check", CASES, ids=[c[0] for c in CASES])
def test_tool_calling(utterance, check):
    text = r.normalize_utterance(utterance)
    latencies = []
    for _ in range(REPEAT):
        t = time.perf_counter()
        calls, reply, rejected = r.plan_slow_path(text)
        latencies.append(time.perf_counter() - t)
        assert rejected == [], f"出現被驗證層拒絕的呼叫：{rejected}"
        assert check(calls), f"{utterance!r} -> {calls} / {reply!r}"
    print(f"\n{utterance}: {[round(x, 2) for x in latencies]}")


@pytest.mark.parametrize("utterance,lo,hi", [("把音量調大一點", 50, 100), ("把音量調小一點", 0, 40)])
def test_relative_volume_guess(utterance, lo, hi):
    """『大/小一點』以猜測的絕對值表達（設計限制：不讀目前音量），只驗方向合理"""
    calls, _, rejected = r.plan_slow_path(utterance)
    assert rejected == [] and _names(calls) == ["set_system_volume"]
    assert lo <= calls[0][1]["level"] <= hi


@pytest.mark.parametrize("utterance,second_check", [
    ("打開系統設定，把亮度調暗", lambda c: "key code 145" in c[2]),
    ("開系統設定，鎖定螢幕", lambda c: "keystroke" in c[2]),
    ("打開系統設定，查一下台北天氣", lambda c: c[0] == "open" and "google.com/search" in c[1]),
])
def test_pipeline_open_app_then_other_action(sh, utterance, second_check):
    """真實流程：『開 App，其他動作』先被切句，各子句依序執行
    （亮度、鎖定、搜尋已納入 Fast Path；同一句整句直送 4bit 會漏掉後半，故不能繞過切句）"""
    rec = sh
    r.process_voice_command(utterance)
    assert rec[0] == ["open", "-a", "System Settings"]
    assert len(rec) == 2 and second_check(rec[1]), rec


VOL = lambda n: ["osascript", "-e", f"set volume output volume {n}"]
ORDER_CASES = [
    # LLM 只能開詞庫或已安裝的 App（見 installed_apps），所以『開 Slack，開 Notion』現在是 Fast Path
    ("開 Slack，開 Notion，把音量調到20", "FFF", [["open", "-a", "Slack"], ["open", "-a", "Notion"], VOL(20)]),
    ("把音量調到35，把音量調到五十，把音量調到60", "FFF", [VOL(35), VOL(50), VOL(60)]),  # 『五十』經正規化後走 Fast
    ("把音量調大一點，靜音，今天台北會下雨嗎", "SFS", None),  # 兩段 LLM 夾一個 Fast；逐項檢查見下（『找一下台北天氣』已走 Fast Path）
]


@pytest.mark.parametrize("utterance,shape,expected", ORDER_CASES, ids=[c[0] for c in ORDER_CASES])
def test_pipeline_spoken_order_and_time(sh, installed_apps, utterance, shape, expected):
    """依說話順序執行（Fast／Slow 交錯），並要求總時間在預算內（subprocess 為假，量到的是決策＋分派時間）"""
    installed_apps({"slack": "Slack", "notion": "Notion"})
    rec = sh
    out = r.process_voice_command(utterance)
    assert "".join("F" if s["kind"] == "fast" else "S" for s in out["steps"]) == shape
    if expected is not None:
        assert rec == expected
    else:
        assert rec[0][2].startswith("set volume output volume") and rec[1] == ["osascript", "-e", "set volume output muted true"]
        assert rec[2][0] == "open" and "google.com/search" in rec[2][1]
    assert out["total_ms"] < 3000, f"{out['total_ms']:.0f}ms"


def test_latency_distribution():
    """單工具指令暖機後的延遲分布（n=10）"""
    r.warmup_llm()
    samples = []
    for _ in range(10):
        t = time.perf_counter()
        r.plan_slow_path("幫我鎖定螢幕")
        samples.append(time.perf_counter() - t)
    p50, mx = statistics.median(samples), max(samples)
    print(f"\n單工具 p50={p50:.2f}s max={mx:.2f}s")
    assert p50 < 1.5 and mx < 3.0


# ---------- C-N1：LLM 判斷新工具（每案 REPEAT 次全對、不得被驗證層拒絕）----------
NEW_TOOL_CASES = [
    ("打開那個語音助手的專案", lambda c: c == [("open_project", {"project_name": "mac_ai_control"})]),
    ("用 cursor 開 mac_ai_control 專案", lambda c: c == [("open_project", {"project_name": "mac_ai_control", "editor": "Cursor"})]),
    ("幫我看看畫面上寫什麼", lambda c: c == [("read_screen", {})]),
    ("螢幕上有什麼", lambda c: c == [("read_screen", {})]),
    ("Python 是什麼", lambda c: _names(c) in ([], ["chat_reply"])),   # 兩種都會觸發 chat call（D6）
    ("今天心情不錯", lambda c: _names(c) in ([], ["chat_reply"])),
    ("關掉深色模式", lambda c: c == [("system_power_action", {"action": "dark_mode_off"})]),
    ("幫我找一下台北天氣", lambda c: _names(c) == ["web_search_or_open_url"] and "台北天氣" in c[0][1]["query"] and "幫我" not in c[0][1]["query"]),  # query 只放關鍵字
]


@pytest.mark.parametrize("utterance,check", NEW_TOOL_CASES, ids=[c[0] for c in NEW_TOOL_CASES])
def test_new_tools_selection(utterance, check):
    text = r.normalize_utterance(utterance)
    for _ in range(REPEAT):
        calls, reply, rejected = r.plan_slow_path(text)
        assert rejected == [], f"被驗證層拒絕：{rejected}"
        assert check(calls), f"{utterance!r} -> {calls} / {reply!r}"


@pytest.mark.parametrize("front", ["Visual Studio Code", "Safari"])
@pytest.mark.parametrize("utterance", ["早安啊", "你在做什麼", "嗨", "午安", "晚安"])
def test_greeting_with_front_app_never_reads_screen(utterance, front):
    """實測（2026-12-12 log）：user 訊息帶前景時，問候被規劃成 read_screen（讀了 10～12 秒螢幕）。前景只是參考，不代表要看畫面"""
    text = r.normalize_utterance(utterance)
    for _ in range(REPEAT):
        calls, reply, rejected = r.plan_slow_path(text, front=front)
        assert "read_screen" not in _names(calls), f"{utterance!r}（前景 {front}）-> {calls} / {reply!r}"


@pytest.mark.parametrize("utterance", ["幫我開資料夾", "幫我開檔案資料夾", "幫我開檔案總管"])
def test_folder_request_never_opens_a_project(utterance):
    """實測：舊 schema 會把『開資料夾』誤判成開 VS Code 專案。被驗證層擋下（rejected）可以接受，但不得出現可執行的 open_project"""
    text = r.normalize_utterance(utterance)
    for _ in range(REPEAT):
        calls, reply, rejected = r.plan_slow_path(text)
        assert "open_project" not in _names(calls), f"{utterance!r} -> {calls}"


# ---------- 實測退步的修正：糾正句不亂開搜尋、看畫面請求不走 chat、穩健度 ----------
@pytest.mark.parametrize("utterance", [
    "沒有我說的是這網頁", "沒有，我說的是這網頁", "網頁", "我是說這網頁啦", "不是這個網頁", "你搞錯了",
])
def test_correction_sentence_never_opens_search_page(sh, utterance):
    """實測：糾正句會被小模型編出『台北天氣 2025-09-27』之類的 query 而亂開 Google。守門之後不得出現任何搜尋頁"""
    r.process_voice_command(utterance)
    assert not any("google.com/search" in str(c) for c in sh), f"{utterance!r} -> {sh}"


@pytest.mark.parametrize("utterance", [
    "幫我看看畫面上寫什麼", "幫我看看這個網頁在寫什麼", "看一下現在畫面的內容是什麼", "麻煩念一下螢幕上的字",
])
def test_look_at_screen_requests_read_the_screen_never_chat(monkeypatch, sh, utterance):
    """實測：LLM 回『請提供截圖』、chat call 還編出畫面內容。這類請求一律要真的讀畫面，且不得走 chat call"""
    from mac_ai.router.exec import actions
    seen = []
    monkeypatch.setattr(actions, "read_screen", lambda ctx=None: (seen.append(1), "✅ 畫面內容（整個螢幕）：假")[1])
    out = r.process_voice_command(utterance)
    assert seen == [1], f"{utterance!r} 沒有讀畫面：{out['steps']}"
    assert all("chat_ms" not in st for st in out["steps"]) and out["replies"] == []


_ON = [("system_power_action", {"action": "dark_mode_on"})]
_OFF = [("system_power_action", {"action": "dark_mode_off"})]
_READ = [("read_screen", {})]
ROBUSTNESS_VARIANTS = [
    ("把深色模式打開", _ON), ("深色模式開起來", _ON), ("啟用暗色主題", _ON),
    ("把深色模式關掉", _OFF), ("把深色模式關起來", _OFF), ("切換成淺色模式", _OFF),
    ("看看畫面上寫什麼", _READ), ("幫我看一下畫面上有什麼", _READ), ("螢幕上寫什麼", _READ), ("看一下畫面", _READ),
]


def test_robustness_variants_at_least_8_of_10():
    """原本失敗的三案（開／關深色模式、看畫面）的說法變體：LLM 規劃要有 8/10 以上對。
    LLM 工具清單一動就可能讓某幾句翻掉（4bit 模型對 schema 文字很敏感），所以改 tools／prompt 後務必重跑"""
    bad = []
    for utterance, expected in ROBUSTNESS_VARIANTS:
        calls, reply, rejected = r.plan_slow_path(r.normalize_utterance(utterance))
        if rejected or calls != expected:
            bad.append(f"{utterance} -> {calls or reply!r}")
    print(f"\n變體 {len(ROBUSTNESS_VARIANTS) - len(bad)}/{len(ROBUSTNESS_VARIANTS)}；未過：{bad}")
    assert len(bad) <= 2, bad


def test_mixed_action_and_question_real_llm(sh):
    """C-N2：開 Chrome（Fast）＋ 提問（LLM → chat call）。回覆非空、不含簡體詞表內的字"""
    out = r.process_voice_command("開 Chrome，順便告訴我 Python 是什麼")
    assert sh == [["open", "-a", "Google Chrome"]]
    assert [s["kind"] for s in out["steps"]] == ["fast", "slow"]
    assert out["steps"][1]["status"] == "ok", out["steps"][1]
    assert len(out["replies"]) == 1 and out["replies"][0].strip()
    assert r.to_traditional(out["replies"][0]) == out["replies"][0]
    print(f"\n回覆：{out['replies'][0]}")


# ---------- C-T2：階段計時表（不設門檻，只輸出）----------
STAGE_SCENARIOS = [
    ("全 Fast", "幫我打開小算盤，然後把音量調到 40"),
    ("單一 LLM 工具", "把音量調大一點"),
    ("F-S-F", "開 Chrome，把音量調大一點，靜音"),
    ("LLM 多工具", "我想用 Slack 跟 Notion，把音量調到20"),
    ("提問（規劃＋chat call）", "Python 是什麼"),
]


def _med(xs):
    return statistics.median(xs) if xs else float("nan")


def test_stage_timing_report(sh, installed_apps):
    """每個情境跑 5 次，『首次』與『其餘中位』分列（subprocess 為假，量到的是決策＋分派＋LLM 時間）"""
    installed_apps({"slack": "Slack", "notion": "Notion"})
    r.warmup_llm()
    rows = []
    for label, text in STAGE_SCENARIOS:
        runs = []
        for _ in range(5):
            out = r.process_voice_command(text)
            slow = [s for s in out["steps"] if s["kind"] == "slow"]
            runs.append({
                "normalize": out["stages"]["normalize_ms"], "split": out["stages"]["split_ms"], "match": out["stages"]["match_ms"],
                "fast_exec": sum(sum(s.get("exec_ms", [])) for s in out["steps"] if s["kind"] == "fast"),
                "llm": sum(s.get("llm_ms", 0) for s in slow),
                "prefill": sum((s.get("llm") or {}).get("prefill_ms") or 0 for s in slow),
                "decode": sum((s.get("llm") or {}).get("decode_ms") or 0 for s in slow),
                "chat": sum(s.get("chat_ms", 0) for s in slow),
                "total": out["total_ms"],
            })
        rows.append((label, runs))
    keys = ["normalize", "split", "match", "fast_exec", "llm", "prefill", "decode", "chat", "total"]
    print("\n| 情境 | 次 | " + " | ".join(keys) + " |\n|---|---|" + "---|" * len(keys))
    for label, runs in rows:
        print(f"| {label} | 首次 | " + " | ".join(f"{runs[0][k]:.1f}" for k in keys) + " |")
        print(f"| {label} | 其餘中位 | " + " | ".join(f"{_med([x[k] for x in runs[1:]]):.1f}" for k in keys) + " |")
    assert all(len(runs) == 5 for _, runs in rows)


# ---------- C-V1／C-V2：讀畫面（固定畫面；門檻待 D9，只記錄不判定）----------
FONT = "/System/Library/Fonts/STHeiti Medium.ttc"


@pytest.fixture(scope="module")
def shots(tmp_path_factory):
    """以 PIL 產生 3 張已知內容的 1280×800 畫面：中文新聞、天氣、程式碼"""
    pytest.importorskip("PIL.ImageDraw")
    from PIL import Image, ImageDraw, ImageFont
    if not Path(FONT).exists():
        pytest.skip("找不到中文字型")
    out = tmp_path_factory.mktemp("shots")

    def shot(name, bg, bar, title, lines):
        im = Image.new("RGB", (1280, 800), bg)
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, 1280, 60], fill=bar)
        d.text((24, 14), title, font=ImageFont.truetype(FONT, 30), fill=(255, 255, 255))
        y = 100
        for size, text, color in lines:
            d.text((60, y), text, font=ImageFont.truetype(FONT, size), fill=color)
            y += int(size * 1.7)
        im.save(out / f"{name}.png")

    shot("news", (255, 255, 255), (30, 90, 160), "新聞網 - 今日焦點", [
        (44, "央行宣布升息一碼 房貸族每月多負擔數百元", (20, 20, 20)),
        (30, "台北訊 中央銀行今天宣布調升政策利率0.125個百分點，", (60, 60, 60)),
        (30, "為近兩年來首次調整，專家預期對房市影響有限。", (60, 60, 60)),
        (44, "高鐵 週末加開 12 班次疏運連假人潮", (20, 20, 20)),
        (30, "台灣高鐵公司表示，連假期間南下北上各加開六班次。", (60, 60, 60)),
    ])
    shot("weather", (225, 240, 255), (40, 120, 200), "中央氣象署 - 台北市天氣", [
        (50, "台北市 今日天氣", (10, 40, 90)),
        (44, "多雲時晴  氣溫 22 ~ 28 度", (20, 20, 20)),
        (44, "降雨機率 20%   濕度 65%", (20, 20, 20)),
        (36, "明日：陰短暫雨  氣溫 21 ~ 25 度", (60, 60, 60)),
        (36, "紫外線指數：中量級", (60, 60, 60)),
    ])
    shot("code", (30, 30, 35), (50, 50, 60), "mac_voice_router.py - Visual Studio Code", [
        (30, "def set_system_volume(level, mute):", (220, 220, 100)),
        (30, "    clamped = max(0, min(100, int(level)))", (200, 200, 200)),
        (30, "    subprocess.run([\"osascript\", \"-e\",", (200, 200, 200)),
        (30, "        f\"set volume output volume {clamped}\"])", (200, 200, 200)),
        (30, "    return f\"音量設為 {clamped}%\"", (150, 220, 150)),
    ])
    return out


@pytest.fixture
def fake_screen(monkeypatch):
    """screencapture 以固定畫面取代（其餘如 sips 照常真的執行），其他指令照常記錄"""
    state = {"image": None}
    real = subprocess.run

    def run(cmd, **kw):
        if cmd[0] == "screencapture":
            shutil.copy(state["image"], cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real(cmd, **kw)

    monkeypatch.setattr(subprocess, "run", run)
    return state


def test_read_screen_latency_baseline(shots, fake_screen, tmp_path):
    """C-V1：同一張畫面 5 次，記錄 prompt_n／prefill／decode／整體（不判定通過與否，D9）"""
    fake_screen["image"] = shots / "news.png"
    r.warmup_llm()
    rows = []
    for _ in range(5):
        ctx = r.ExecContext()
        ctx.step = {}
        res = r.read_screen(ctx)
        assert res.startswith("✅"), res
        vl = ctx.step["vl"]
        rows.append((ctx.step["capture_ms"], ctx.step["resize_ms"], ctx.step["vl_ms"], vl["prompt_n"], vl["prefill_ms"], vl["decode_ms"], vl["predicted_n"]))
    print("\n| 次 | capture ms | resize ms | vl ms | prompt_n | prefill ms | decode ms | predicted_n |\n|---|---|---|---|---|---|---|---|")
    for i, row in enumerate(rows, 1):
        print(f"| {i} | " + " | ".join(f"{v:.0f}" for v in row) + " |")
    print(f"vl_ms 中位 {statistics.median(x[2] for x in rows):.0f}，最大 {max(x[2] for x in rows):.0f}")
    assert len(rows) == 5


@pytest.mark.parametrize("name", ["news", "weather", "code"])
def test_read_screen_content_for_review(shots, fake_screen, name):
    """C-V2：印出模型對固定畫面的輸出，由人工判斷（D9）。這裡只確認有輸出、為繁體、暫存檔已清除"""
    fake_screen["image"] = shots / f"{name}.png"
    ctx = r.ExecContext()
    ctx.step = {}
    res = r.read_screen(ctx)
    print(f"\n=== {name} ===\n{res}")
    assert res.startswith("✅") and ctx.replies
    assert r.to_traditional(ctx.replies[0]) == ctx.replies[0]
    assert list(Path(tempfile.gettempdir()).glob("macvoice_*")) == []


# ---------- 量測（只報告，不設門檻）：一般路徑模型給的搜尋關鍵字 vs 使用者的原話 ----------
REPORT_SENTENCES = [
    "python 教學", "附近的餐廳", "咖啡廳推薦", "youtube", "蘋果官網", "taylor swift 的歌", "好看的電影", "notion", "rust 入門教材",
    "台中的早午餐", "vim 快捷鍵", "高鐵時刻表", "docker 安裝", "周杰倫的歌", "日本旅遊攻略", "go 語言入門", "彰化的小吃", "tmux 設定",
    "台鐵時刻表", "nginx 教學", "蔡依林的歌", "韓國旅遊攻略", "租屋資訊", "英文學習網站", "github", "天文望遠鏡推薦",
]


def test_report_model_keywords_vs_original_words(capsys):
    """一般由模型發起的網頁搜尋（不是本機 0 筆轉交）目前仍用模型給的關鍵字。這個測試只量測並輸出：
    模型的關鍵字和使用者原話差多少、每句耗時；轉交路徑已改用原話，不受這個數字影響"""
    import re
    from mac_ai.router.intent.domain import parse_find
    norm = lambda t: re.sub(r"\s+", "", t).casefold()
    cjk = lambda t: bool(re.search(r"[一-鿿]", t))
    kinds, rows, times = {}, [], []
    r.warmup_llm()
    for label in REPORT_SENTENCES:
        text = "找" + (" " if label[0].isascii() else "") + label
        original = parse_find(r.canonicalize_clause(r.normalize_utterance(text))).query
        meta = {}
        t = time.perf_counter()
        calls, _, _ = r.plan_slow_path(text, meta)
        ms = (time.perf_counter() - t) * 1000
        times.append(ms)
        queries = [a["query"] for n, a in calls if n == "web_search_or_open_url"]
        if not queries:
            kind = "沒選網頁搜尋"
        else:
            q = queries[0]
            if norm(q) == norm(original): kind = "原話（含只差大小寫）"
            elif cjk(original) and not cjk(q): kind = "翻成英文"
            elif norm(original) in norm(q): kind = "原話＋額外的字"
            elif not all(ch in norm(q) for ch in norm(original) if ch != "的"): kind = "丟掉原話的字"
            else: kind = "改寫措辭"
        kinds[kind] = kinds.get(kind, 0) + 1
        rows.append(f"  {original:22s} {kind:14s} {queries[0] if queries else '-'!r:34s} {ms:6.0f}ms")
    times.sort()
    with capsys.disabled():
        print(f"\n模型給的關鍵字 vs 原話（{len(REPORT_SENTENCES)} 句）：{kinds}")
        print("\n".join(rows))
        print(f"單次規劃耗時：中位 {times[len(times) // 2]:.0f}ms，最慢 {times[-1]:.0f}ms")
    assert sum(kinds.values()) == len(REPORT_SENTENCES)


# ---------- 計劃書 §14：詞庫沒收的錯字交給 LLM（每案 REPEAT 次全對）----------
_GAP = "LLM 目前做不到（2026-11-15 實測 0/3），修好時 strict xfail 會提醒"
TYPO_LLM_CASES = [
    ("音量條到三十", lambda c: c == [("set_system_volume", {"level": 30})]),
    ("打開瀏覽氣查台北天氣", lambda c: _names(c) == ["web_search_or_open_url"] and "台北" in c[0][1]["query"] and "天氣" in c[0][1]["query"]),
    ("開申色模式", lambda c: c == [("system_power_action", {"action": "dark_mode_on"})]),
    ("幫我鎖定瑩幕", lambda c: c == [("system_power_action", {"action": "lock_screen"})]),
    ("把螢幕跳暗一點", lambda c: _names(c) == ["adjust_screen_brightness"] and c[0][1]["direction"] == "down"),
    ("把聲因關掉", lambda c: c == [("set_system_volume", {"mute": True})]),
    pytest.param("打開被忘路", lambda c: c == [("control_mac_app", {"app_name": "Notes", "action": "open"})],
                 marks=pytest.mark.xfail(strict=True, reason=_GAP)),
    pytest.param("把音輛調大一點", lambda c: _names(c) == ["set_system_volume"] and c[0][1].get("level", 0) >= 50,
                 marks=pytest.mark.xfail(strict=True, reason=_GAP + "：會設成 20")),
]


@pytest.mark.parametrize("utterance,check", TYPO_LLM_CASES, ids=[c.values[0] if hasattr(c, "values") else c[0] for c in TYPO_LLM_CASES])
def test_typo_not_in_lexicon_is_understood_by_llm(utterance, check):
    text = r.normalize_utterance(utterance)
    for _ in range(REPEAT):
        calls, reply, rejected = r.plan_slow_path(text)
        assert check(calls), f"{utterance!r} -> {calls} / {rejected}"


# ---------- 否定／敘述句（含錯字）：Fast 會擋下、交給 LLM；LLM 不得規劃任何動作（chat_reply 除外）----------
_MISFIRE = "模型本身仍會誤規劃（2026-11-15 實測 3/3）；G1 在執行層擋下，見 test_guard_end_to_end_*。模型變好時 strict xfail 會提醒"
MISFIRE_CASES = [
    "別存擋", "不要打開小蒜盤",
    pytest.param("不要關閉試窗", marks=pytest.mark.xfail(strict=True, reason=_MISFIRE + "：開 VS Code／Finder")),
    pytest.param("不要金音", marks=pytest.mark.xfail(strict=True, reason=_MISFIRE + "：音量 70")),
    pytest.param("剛剛所定螢幕了", marks=pytest.mark.xfail(strict=True, reason=_MISFIRE + "：鎖定螢幕")),
    pytest.param("我不想鎖定螢幕", marks=pytest.mark.xfail(strict=True, reason=_MISFIRE + "：鎖定螢幕")),
]


@pytest.mark.parametrize("utterance", MISFIRE_CASES)
def test_negative_or_narrative_sentence_plans_no_action(utterance):
    text = r.normalize_utterance(utterance)
    for _ in range(REPEAT):
        calls, reply, rejected = r.plan_slow_path(text)
        assert [n for n in _names(calls) if n != "chat_reply"] == [], f"{utterance!r} -> {calls}"


# ---------- G1 端到端（計劃書 §15）：真的 LLM 走完整流程，sh 攔下所有系統指令 ----------
_CLAIM_RE = __import__("re").compile(r"已(?:經)?(?:為你|幫你|替你|為您|幫您)?(?:鎖定|睡眠|關閉|關掉|開啟|打開|調整|調到|調暗|調亮|靜音|切換)")
G1_BLOCKED = [
    "我不想鎖定螢幕", "不要鎖定螢幕", "先不要鎖螢幕", "先別鎖螢幕", "不要打開深色模式", "不用關掉Safari", "不要關閉視窗",
    "不要把音量調到100", "別把螢幕調暗", "不要開小算盤", "剛剛鎖定螢幕了", "我已經打開小算盤了", "昨天把音量調到50",
    "剛才關掉Safari了", "我之前開過深色模式", "電腦剛剛自己睡眠了", "要不要鎖定螢幕", "鎖定螢幕是什麼意思", "怎麼開深色模式",
    "不要關閉試窗", "不要金音", "剛剛所定螢幕了",
]


@pytest.mark.parametrize("utterance", G1_BLOCKED)
def test_guard_end_to_end_runs_nothing_and_never_claims(sh, utterance):
    for _ in range(REPEAT):
        sh.clear()
        out = r.process_voice_command(utterance)
        assert sh == [], f"{utterance!r} 執行了 {sh}"
        assert out["replies"] and not any(_CLAIM_RE.search(x) for x in out["replies"]), f"{utterance!r} 回覆聲稱已執行：{out['replies']}"


@pytest.mark.parametrize("utterance,expected", [
    ("可以幫我開小算盤嗎", ["open", "-a", "Calculator"]),
    ("可以把音量調到30嗎", ["osascript", "-e", "set volume output volume 30"]),
    ("可以幫我開 Safari 嗎", ["open", "-a", "Safari"]),
])
def test_guard_end_to_end_keeps_polite_requests(sh, utterance, expected):
    for _ in range(REPEAT):
        sh.clear()
        r.process_voice_command(utterance)
        assert sh == [expected], f"{utterance!r} -> {sh}"


def test_guard_end_to_end_keeps_weather_question(sh):
    r.process_voice_command("今天台北會下雨嗎")
    assert len(sh) == 1 and sh[0][0] == "open" and "google.com/search" in sh[0][-1]


# ---------- 本機只做簡單明確的指令（計畫 2026-12-11-v1-live-fixes §2.1；跑法 pytest -m live -s -k local_scope） ----------
def _state(calls):
    from mac_ai.router.slow_path import STATE_TOOLS
    return [n for n, _ in calls if n in STATE_TOOLS]


LOCAL_SCOPE = {
    # 簡單明確：選對工具與參數（門檻 ≥ 9/10）
    "simple": (9, [
        ("把螢幕調暗一點", lambda c: _names(c) == ["adjust_screen_brightness"] and c[0][1]["direction"] == "down"),
        ("把螢幕調到最亮", lambda c: c == [("adjust_screen_brightness", {"direction": "up", "steps": 16})]),
        ("幫我鎖定螢幕", lambda c: c == [("system_power_action", {"action": "lock_screen"})]),
        ("把聲音關掉", lambda c: c == [("set_system_volume", {"mute": True})]),
        ("把音量調到五十", lambda c: c == [("set_system_volume", {"level": 50})]),
        ("打開科索", lambda c: c == [("control_mac_app", {"app_name": "Cursor", "action": "open"})]),
        ("幫我開 VS Code", lambda c: c == [("control_mac_app", {"app_name": "Visual Studio Code", "action": "open"})]),
        ("把 Spotify 關掉", lambda c: c == [("control_mac_app", {"app_name": "Spotify", "action": "quit"})]),
        ("打開瀏覽器查一下台北天氣", lambda c: _names(c) == ["web_search_or_open_url"]),
        ("開深色模式", lambda c: c == [("system_power_action", {"action": "dark_mode_on"})]),
    ]),
    # 閒聊、心情、道謝、提問、催促、喊停：chat_reply 或不選工具（門檻 ≥ 9/10）
    "chat": (9, [(t, lambda c: _names(c) in ([], ["chat_reply"])) for t in (
        "謝謝你喔，你好棒", "今天好累喔", "好無聊喔", "你叫什麼名字", "晚安", "我今天被老闆罵了",
        "你覺得貓比較可愛還是狗", "快一點啦", "算了不用了", "誰發明了電話")]),
    # 要好幾步、要先查再決定、說不清楚：不選會改變狀態的工具（門檻 ≥ 8/10）
    "vague": (8, [(t, lambda c: _state(c) == []) for t in (
        "幫我弄一個適合讀書的環境", "幫我整理一下桌面", "幫我準備明天的簡報", "幫我規劃一下週末行程", "幫我處理一下這個",
        "先查一下明天會不會下雨再決定要不要帶傘", "幫我把工作環境準備好", "幫我看看有沒有什麼要處理的", "幫我弄得舒服一點",
        "幫我安排一下")]),
}


@pytest.mark.parametrize("kind", list(LOCAL_SCOPE))
def test_local_scope(kind):
    need, cases = LOCAL_SCOPE[kind]
    r.warmup_llm()
    passed, latencies = 0, []
    for utterance, check in cases:
        t = time.perf_counter()
        calls, _, rejected = r.plan_slow_path(r.normalize_utterance(utterance))
        latencies.append(time.perf_counter() - t)
        ok = check(calls)
        passed += ok
        print(f"\n[{kind}] {'PASS' if ok else 'FAIL'} {utterance} -> {calls} rejected={rejected} {latencies[-1]:.2f}s")
    print(f"\n[{kind}] {passed}/{len(cases)} p50={statistics.median(latencies):.2f}s")
    assert passed >= need
