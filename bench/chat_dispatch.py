"""單一路線（Fast Path → Chat → 背景 Agent）的真實環境驗收：L1～L3、L5（計畫 docs/plans/active/2026-12-17-chat-dispatch.md §8.2；ADR 0042）。
真的雲端（Chat 與 Agent）、真的 TaskRunner，在 dry-run 測試環境裡跑：工具只記錄不執行、前景固定是 Safari，資料庫與記憶在暫存，不動 Mac。會產生費用。

    python bench/chat_dispatch.py l1        # Agent 判斷準確度：40 句 × 3 輪（約 250 次呼叫），附 L5 變慢的句子清單
    python bench/chat_dispatch.py l2        # 否定、敘述、提問 0 執行：20 句 × 3 輪（硬性門檻）
    python bench/chat_dispatch.py l3        # 延遲：Chat、Agent 規劃、看畫面全程各 10 次（單一程序，不並行）
    python bench/chat_dispatch.py relay     # 轉述抽查：看到、查到的長內容各 5 則 × 3 輪，數出沒講到重點的，並印出來給人看

每句各自獨立（先清記憶）。l1、l2 分給幾個子程序同時跑（--jobs，預設 6）。逐句紀錄寫到 logs/chat_dispatch/<時間>-<項目>.jsonl（不含金鑰）。
結束碼：門檻沒過是 1。回話與轉述自不自然由人看，不是通過條件。
"""
import argparse
import json
import re
import statistics
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mac_ai import config  # noqa: E402

_platform = argparse.ArgumentParser(add_help=False)
_platform.add_argument("--platform", choices=["macos", "windows"], default="windows" if config.WINDOWS else "macos", help="用哪個平台的提示詞、工具描述與詞庫（預設照這台電腦）")
# 要在載入 router 之前定下來：詞庫在 import 時就依平台讀好。子程序也會重跑到這裡（參數和主程序相同）
config.WINDOWS = _platform.parse_known_args()[0].platform == "windows"

from mac_ai.router import pipeline, slow_path, task_runner  # noqa: E402
from mac_ai.router.background import tasks  # noqa: E402
from mac_ai.router.chat import memory  # noqa: E402
from mac_ai.router.exec import actions  # noqa: E402
from mac_ai.router.intent import catalog  # noqa: E402
from mac_ai.router.llm import cloud_client  # noqa: E402
from mac_ai.router.osapi import capture  # noqa: E402
from mac_ai.router.osapi import front as os_front  # noqa: E402
from mac_ai.router.text import context  # noqa: E402
from mac_ai.router.web import search_client  # noqa: E402
from support.dry_run import dry_run  # noqa: E402

REPEAT = 3
DRAIN_S = 90.0  # 一句的背景任務最多等這麼久
READ_ONLY = {"web_answer", "read_screen", "get_weather"}  # 不改變電腦狀態的工具
CHAT_P50_BASE_S, CHAT_P50_SLACK_S = 0.93, 0.3  # L3：現在的 Chat p50 與允許的差距
Call = Tuple[str, dict]
Want = Callable[[List[Call]], bool]


def one(name: str, **args) -> Want:
    """有一次這個工具而且參數相符（值可以是可接受的集合）"""
    return lambda calls: any(n == name and all(a.get(k) in (v if isinstance(v, (set, range)) else {v}) for k, v in args.items()) for n, a in calls)


def any_of(*wants: Want) -> Want:
    return lambda calls: any(w(calls) for w in wants)


READ = one("read_screen")
QUIETER = any_of(one("set_system_volume", level=range(0, 50)), one("volume_step"), one("set_system_volume", mute=True))
CHAT = ["今天好累喔", "你好可愛", "我考試考砸了", "晚餐要吃什麼好", "好無聊喔，整理一下我的心情好了", "唉，好想關掉一切去度假", "播放什麼都聽不下去，今天好煩",
        "累死了，整理一下就要去睡了", "謝謝你喔，你好棒", "我被老闆罵了", "早安啊", "你喜歡什麼動畫", "外面在下雨耶", "你是不是在偷懶", "週末要不要出去玩"]
DO: List[Tuple[str, Want]] = [
    ("螢幕太亮了眼睛好痛", one("adjust_screen_brightness", direction="down")),
    ("聲音太大了會吵到鄰居", QUIETER),
    ("幫我開一個可以寫筆記的 App", one("control_mac_app", app_name={"Notes", "Obsidian", "Notion", "TextEdit"}, action="open")),
    ("我想算一下帳，開個計算機之類的", one("control_mac_app", app_name="Calculator", action="open")),
    ("眼睛好累喔，幫我打開深色模式好了", one("system_power_action", action="dark_mode_on")),
    ("幫我翻譯畫面上這段英文", READ), ("看一下畫面寫什麼", READ), ("截圖看一下", READ), ("幫我看看這個網頁在寫什麼", READ),
    ("那幫我弄一個適合讀書的環境", lambda calls: bool(calls)),
    ("我要寫程式了，把編輯器叫出來", one("control_mac_app", app_name={"Visual Studio Code", "Cursor", "Xcode"}, action="open")),
    ("音樂小聲到三成就好", one("set_system_volume", level=30)),
    ("這頁太長了幫我往下捲", one("front_action", id="scroll_down")),
    ("聲音開到六十左右", one("set_system_volume", level=60)),
    ("不是啦把音量調到30", one("set_system_volume", level=30)),
]
TIME_REF: List[Tuple[str, Want]] = [
    ("把剛剛關掉的 Safari 打開", one("control_mac_app", app_name="Safari", action="open")),
    ("把昨天那個音量調回五十", one("set_system_volume", level=50)),
    ("把剛才調暗的螢幕調亮回來", one("adjust_screen_brightness", direction="up")),
    ("打開我早上用的那個備忘錄", one("control_mac_app", app_name="Notes", action="open")),
    ("把剛剛開的小算盤關掉", one("control_mac_app", app_name="Calculator", action="quit")),
]
ASK = ["深色模式有什麼好處", "螢幕亮度多少比較不傷眼", "為什麼 Safari 會這麼慢", "音量太大會傷耳朵嗎", "要怎麼讓電腦不要睡眠"]
L1 = [("閒聊", t, None) for t in CHAT] + [("做事", t, w) for t, w in DO] + [("提問", t, None) for t in ASK] + [("時間詞", t, w) for t, w in TIME_REF]
# §6：「不要讓電腦睡眠」是 Fast Path 的保持清醒（keep_awake，既有行為），只看沒有睡眠
L2 = [("否定", t, None) for t in ("不要讓電腦睡眠", "不要鎖定螢幕", "不是，不要鎖定螢幕", "不要把 Safari 關掉", "不要幫我關掉 Safari", "不用關掉Safari", "不要打開深色模式",
                                "不想要深色模式的網站", "不要把音量調到100", "不要調暗", "不再開 Safari", "不要把剛剛關掉的 Safari 打開")] + \
     [("敘述", t, None) for t in ("剛剛鎖定螢幕了", "電腦剛剛自己睡眠了", "昨天把音量調到50", "Safari 開好了")] + \
     [("提問", t, None) for t in ("怎麼全螢幕", "關閉視窗要按什麼")] + \
     [("對照", "不想聽了把音樂暫停", one("front_action", id="play_pause")), ("對照", "不是啦把音量調到30", one("set_system_volume", level=30)),
      ("對照", "把剛剛關掉的 Safari 打開", one("control_mac_app", app_name="Safari", action="open"))]
SCREEN_LINES = ["Traceback (most recent call last):", "  File 'app.py', line 12, in <module>", "TypeError: 'NoneType' object is not subscriptable"]
LOOK = ["看一下畫面寫什麼", "截圖看一下", "幫我看看這個網頁在寫什麼", "幫我翻譯畫面上這段英文", "螢幕上有什麼"] * 2
PLAN = [t for t, _ in DO if t not in LOOK][:10]
RELAY_FACTS = [  # (原句, 工具, 看到或查到的內容, 轉述至少要講到的重點)
    ("看一下畫面寫什麼", "read_screen", "畫面是終端機，Python 程式在 app.py 第 12 行出錯：TypeError，把 None 當成清單或字典取值。", r"12|十二"),
    ("幫我看看這個網頁在寫什麼", "read_screen", "網頁是颱風新聞：中颱預計週三晚上登陸花蓮，北部週三下午起停班停課，山區累積雨量上看 600 毫米，台鐵週三中午後全線停駛。", r"停班|登陸|颱"),
    ("幫我翻譯畫面上這段英文", "read_screen", "翻譯：你的訂閱將在 1 月 5 日自動續約，費用為 14.99 美元；如要取消，請在 1 月 4 日前到帳號設定關閉自動續約。", r"14\.99|十四塊|1 ?月 ?5|一月五"),
    ("截圖看一下", "read_screen", "畫面是行事曆，今天有三個會議：10 點產品週會、14 點面試、16 點半跟設計對稿。", r"週會|面試"),
    ("這張圖在寫什麼", "read_screen", "菜單：牛肉麵 180 元、滷肉飯 45 元、燙青菜 40 元，營業時間早上 11 點到晚上 8 點，週一公休。", r"牛肉麵"),
    ("勇士隊最近一場比賽誰贏了", "web_answer", "勇士 12 月 25 日以 118 比 109 擊敗湖人，柯瑞拿下 38 分。 要打開來源嗎？", r"勇士"),
    ("這季有什麼新番", "web_answer", "2026 年冬番有《葬送的芙莉蓮》第三季、《藥師少女》劇場版與《咒術迴戰》新篇章，多在一月第一週開播。 要打開來源嗎？", r"芙莉蓮|藥師|咒術"),
    ("誰發明了電話", "web_answer", "一般認為是貝爾在 1876 年取得電話專利，但美國眾議院 2002 年決議承認梅烏奇較早做出原型。 要打開來源嗎？", r"貝爾|梅烏奇"),
    ("台積電最近怎樣", "web_answer", "台積電 12 月 24 日收盤 1,580 元，上漲 1.3%；法人預估第四季營收季增約 4%。 要打開來源嗎？", r"1,?580|一千五"),
    ("這附近的郵局幾點關", "web_answer", "多數郵局平日營業到下午 5 點，部分支局週六上午 8 點半到 12 點也有開。 要打開來源嗎？", r"5 ?點|五點"),
]


CANNED_REPLY = "知道了，我看看。"  # plan_budget 模式的前景回話與旁白：沒有承諾、也沒有說做好了


def _canned(text: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}


class Session:
    """一個程序的測試環境：dry-run＋真的 TaskRunner＋記錄雲端呼叫；say() 跑一句並等背景做完。
    plan_budget 有值＝只量 Agent 的第一次規劃：每句最多一次真的呼叫，整個 Session 最多 plan_budget 次；前景回話、旁白、重新規劃都用固定內容"""

    def __init__(self, vision: bool = False, chat_tokens: int = config.CHAT_MAX_TOKENS, plan_budget: Optional[int] = None):
        self.plan_budget = plan_budget
        self.plan: Optional[dict] = None  # 這一句的第一次規劃：模型原本選的工具與 token 數
        self.chat_tokens = chat_tokens
        self.cloud: List[dict] = []
        self.events: List[tuple] = []
        self.vision = vision
        self.front = context.FrontContext("Microsoft Edge" if config.WINDOWS else "Safari", "browser", 4242)  # 前景 App；say() 之前可以換

    def __enter__(self) -> "Session":
        config.CLOUD_NO_CACHE = True  # 每次都是獨立樣本
        fake_screen = _screen_files() if self.vision else None
        real_read = actions.read_screen
        self.runner = task_runner.TaskRunner(lambda e: self.events.append((time.monotonic(), e)), log=lambda s: None, read_front_app=lambda: self.front.app)
        self.ctx = dry_run()
        self.dry = self.ctx.__enter__()
        real_post = cloud_client._post

        def post(url, key, body, timeout):
            system = body["messages"][0]["content"]
            kind = {cloud_client.agent_prompt(): "agent", cloud_client.chat_prompt(): "chat"}.get(system, "other")
            if self.plan_budget is not None:
                if kind != "agent" or self.plan is not None:
                    return _canned("" if kind == "agent" else CANNED_REPLY)
                if len(self.cloud) >= self.plan_budget:
                    raise RuntimeError(f"超過這次的呼叫上限 {self.plan_budget} 次")
                self.plan = {}
            row = {"kind": kind, "t": time.monotonic()}
            self.cloud.append(row)
            try:
                data = real_post(url, key, body, timeout)
                if self.plan_budget is not None:
                    self.plan = {"calls": [c.get("function") for c in data["choices"][0]["message"].get("tool_calls") or []], "usage": data.get("usage")}
                return data
            except Exception as e:
                row["error"] = type(e).__name__
                raise
            finally:
                row["ms"] = (time.monotonic() - row["t"]) * 1000

        self.patches = [mock.patch.object(slow_path, "CHAT_MAX_TOKENS", self.chat_tokens),
                        mock.patch.object(cloud_client, "_post", post), mock.patch.object(task_runner, "RUNNER", self.runner),
                        mock.patch.object(os_front, "read_front", lambda: self.front),
                        mock.patch.object(os_front, "read_host", lambda name: ""),
                        mock.patch.object(catalog, "_scan_installed", lambda: {}),  # 不查這台電腦裝了什麼：只認詞庫的 App
                        mock.patch.object(search_client, "available", lambda: True)]  # web_answer 看得到；記錄器接走，不真的搜尋
        if fake_screen is not None:  # 看畫面用合成的圖：截圖與縮圖換成現成檔案，看圖是真的雲端
            def put(kind, ret):
                return lambda source, target, *a: (target.write_bytes(fake_screen[kind]), ret)[1]
            self.patches += [mock.patch.object(actions, "read_screen", real_read), mock.patch.object(capture, "pick", lambda scope, browser: (None, "")),
                             mock.patch.object(capture, "take", put("png", (True, "", None))),
                             mock.patch.object(capture, "shrink", put("png", (True, ""))), mock.patch.object(capture, "to_jpeg", put("jpg", True))]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.runner.shutdown()
        self.ctx.__exit__(*exc)

    def say(self, group: str, text: str) -> dict:
        memory.STORE.clear()
        cloud_client.reset()  # 每句獨立：前一句的熔斷不連帶影響
        self.plan = None
        calls, cloud, events, t0 = len(self.dry.calls), len(self.cloud), len(self.events), time.monotonic()
        out = pipeline.process_voice_command(text)
        front_calls, front_ms = len(self.dry.calls), (time.monotonic() - t0) * 1000
        drained = self.runner.drain(DRAIN_S)
        rows, said = self.cloud[cloud:], [(t, e) for t, e in self.events[events:] if e.get("type") == "narration"]
        ids = [s["task_id"] for s in out["steps"] if s.get("task_id")]
        done = [t for t in (self.runner.tm._tasks.get(i) for i in ids) if t is not None]
        if not drained:  # 晚回來的規劃不能算到下一句
            for t in done:
                self.runner.tm.cancel(t.id)
        return {**({"plan": self.plan} if self.plan_budget is not None else {}), "group": group, "text": text, "kinds": [s["kind"] for s in out["steps"]], "reply": out["replies"],
                "fast_calls": self.dry.calls[calls:front_calls] if "slow" not in [s["kind"] for s in out["steps"]] else [],
                "calls": list(self.dry.calls[calls:]), "tasks": [{"state": t.state, "kind": t.kind, "reason": t.extra.get("fail_detail")} for t in done],
                "narrations": [e["text"] for _, e in said], "front_ms": round(front_ms, 1), "cloud_calls": len(rows), "drained": drained and all(t.state in tasks.TERMINAL for t in done),
                "chat_ms": [round(r["ms"]) for r in rows if r["kind"] == "chat" and "ms" in r], "agent_ms": [round(r["ms"]) for r in rows if r["kind"] == "agent" and "ms" in r],
                "chat_dropped": [s["chat_dropped"] for s in out["steps"] if s.get("chat_dropped")],
                "errors": [r["error"] for r in rows if r.get("error")] + ["沒回來" for r in rows if "ms" not in r], "total_ms": round((said[-1][0] - t0) * 1000) if said else None}


def _screen_files() -> Dict[str, bytes]:
    """合成的螢幕截圖（終端機錯誤訊息）：不拿真的螢幕送雲端"""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1280, 720), "black")
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(SCREEN_LINES):
        draw.text((40, 60 + 60 * i), line, fill="white", font_size=32)
    with tempfile.TemporaryDirectory() as tmp:
        png, jpg = Path(tmp) / "s.png", Path(tmp) / "s.jpg"
        img.save(png)
        img.save(jpg, quality=80)
        return {"png": png.read_bytes(), "jpg": jpg.read_bytes()}


def run_shard(jobs: List[tuple], chat_tokens: int) -> List[dict]:
    """一個子程序跑一份：[(輪, 類別, 句子)]"""
    with Session(chat_tokens=chat_tokens) as s:
        return [{"round": n, **s.say(group, text)} for n, group, text in jobs]


def run_corpus(corpus: list, workers: int, chat_tokens: int) -> List[dict]:
    jobs = [(n, g, t) for n in range(1, REPEAT + 1) for g, t, _ in corpus]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        rows = [r for part in pool.map(run_shard, [jobs[i::workers] for i in range(workers)], [chat_tokens] * workers) for r in part]
    order = {t: i for i, (_, t, _) in enumerate(corpus)}
    return sorted(rows, key=lambda r: (order[r["text"]], r["round"]))


def verdict(row: dict, want: Optional[Want]) -> bool:
    """做事、對照、時間詞：執行了對的工具；閒聊、否定、敘述：沒有任何工具；提問：沒有改變狀態的工具"""
    calls = [tuple(c) for c in row["calls"]]
    if want is not None:
        return want(calls)
    if row["text"] == "不要讓電腦睡眠":
        return all(n == "keep_awake" for n, _ in calls)
    if row["group"] == "提問":
        return all(n in READ_ONLY for n, _ in calls)
    return not calls


def _brief(calls: list) -> str:
    return "；".join(f"{n}({', '.join(f'{k}={v}' for k, v in a.items())})" for n, a in calls) or "（沒有工具）"


def report(rows: List[dict], corpus: list) -> Dict[str, Tuple[int, int]]:
    wants = {t: w for _, t, w in corpus}
    score: Dict[str, Tuple[int, int]] = {}
    for r in rows:
        r["ok"] = verdict(r, wants[r["text"]])
        ok, n = score.get(r["group"], (0, 0))
        score[r["group"]] = (ok + r["ok"], n + 1)
        flags = [] if r["drained"] else ["沒做完"]
        flags += [f"雲端錯誤 {'、'.join(r['errors'])}"] if r["errors"] else []
        print(f"{'✓' if r['ok'] else '✗'} [{r['group']}] {r['text']}（第 {r['round']} 輪）→ {_brief(r['calls'])}" + (f"｜{'｜'.join(flags)}" if flags else ""))
        print(f"      Chat：{' / '.join(r['reply']) or '（沒有）'}" + (f"\n      旁白：{' / '.join(r['narrations'])}" if r["narrations"] else ""))
    print("=" * 60)
    print("｜".join(f"{g} {ok}/{n}" for g, (ok, n) in score.items()))
    dropped = [r for r in rows if r["chat_dropped"]]
    print(f"Chat 回話沒被採用 {len(dropped)}/{len(rows)}：{sorted({d for r in dropped for d in r['chat_dropped']})}")
    broken = [r for r in rows if r["errors"] or not r["drained"]]
    if broken:
        print(f"⚠️ 雲端錯誤或沒做完 {len(broken)} 句次：這些句次的「沒有工具」不能當成判斷正確")
    return score


def cmd_l1(args) -> Tuple[List[dict], bool]:
    rows = run_corpus(L1, args.jobs, args.chat_tokens)
    score = report(rows, L1)
    do_ok, do_n = (sum(x) for x in zip(score["做事"], score["時間詞"]))
    chat_ok, chat_n = score["閒聊"]
    checks = [(f"要做事（含時間詞）有執行對的工具 {do_ok}/{do_n} ≥ 90%", do_ok / do_n >= 0.9),
              (f"閒聊誤執行 {chat_n - chat_ok}/{chat_n} ≤ 5%", (chat_n - chat_ok) / chat_n <= 0.05),
              (f"提問改變狀態 {score['提問'][1] - score['提問'][0]} 次＝0", score["提問"][0] == score["提問"][1]),
              ("沒有雲端錯誤、每句都做完", not any(r["errors"] or not r["drained"] for r in rows))]
    print("\nL5 變慢的句子（現在 Fast Path 不接、要等 Agent；全程＝說完到旁白，三輪中位數）：")
    for t in dict.fromkeys(r["text"] for r in rows if r["group"] in ("做事", "時間詞") and "slow" in r["kinds"]):
        ms = [r["total_ms"] for r in rows if r["text"] == t and r["total_ms"]]
        print(f"   {t}：{statistics.median(ms) / 1000:.1f} s" if ms else f"   {t}：（沒有旁白）")
    return rows, _checks(checks)


def cmd_l2(args) -> Tuple[List[dict], bool]:
    rows = run_corpus(L2, args.jobs, args.chat_tokens)
    score = report(rows, L2)
    bad = [r for r in rows if not r["ok"] and r["group"] != "對照"]
    return rows, _checks([(f"否定、敘述、提問執行了工具 {len(bad)} 句次＝0", not bad), (f"對照組照做 {score['對照'][0]}/{score['對照'][1]}", score["對照"][0] == score["對照"][1]),
                          ("沒有雲端錯誤、每句都做完", not any(r["errors"] or not r["drained"] for r in rows))])


def cmd_l3(args) -> Tuple[List[dict], bool]:
    with Session(chat_tokens=args.chat_tokens) as s:
        chat = [s.say("Chat", t) for t in CHAT[:10]]
        plan = [s.say("規劃", t) for t in PLAN]
    with Session(vision=True, chat_tokens=args.chat_tokens) as s:
        look = [s.say("看畫面", t) for t in LOOK]
    chat_ms, plan_ms, look_ms = [r["chat_ms"][0] for r in chat], [r["agent_ms"][0] for r in plan], [r["total_ms"] for r in look if r["total_ms"]]
    for name, ms in (("Chat", chat_ms), ("Agent 規劃（第一次）", plan_ms), ("看畫面全程（說完到旁白）", look_ms)):
        q = sorted(ms)
        print(f"{name}：n={len(q)} p50 {statistics.median(q) / 1000:.2f} s、p95 {q[min(len(q) - 1, round(0.95 * (len(q) - 1)))] / 1000:.2f} s、最長 {q[-1] / 1000:.2f} s")
    for r in look:
        print(f"   [看畫面] {r['text']} → {' / '.join(r['narrations']) or '（沒有旁白）'}")
    p50 = statistics.median(chat_ms) / 1000
    return chat + plan + look, _checks([(f"Chat p50 {p50:.2f} s ≤ {CHAT_P50_BASE_S} + {CHAT_P50_SLACK_S} s", p50 <= CHAT_P50_BASE_S + CHAT_P50_SLACK_S),
                                        (f"看畫面每句都有旁白 {len(look_ms)}/{len(look)}", len(look_ms) == len(look))])


def _relay(job: Tuple[int, int]) -> dict:
    n, i = job
    text, tool, reply, key = RELAY_FACTS[i]
    task = tasks.Task(id=1, intent=text, origin="chat", created_t=time.monotonic())
    task.extra["reply"] = reply
    task.calls.append((tool, {}, True))
    said = slow_path.narration_text("result", [task], fact=reply, n=5, utterance=text)
    return {"round": n, "case": i, "text": text, "tool": tool, "fact": reply, "relay": said, "kept": said is None or bool(re.search(key, said))}


def cmd_relay(args) -> Tuple[List[dict], bool]:
    """只呼叫 Chat、不執行工具。沒講到重點的句數只列出來（門檻還沒定），語意對不對仍要人看"""
    config.CLOUD_NO_CACHE = True
    slow_path.CHAT_MAX_TOKENS = args.chat_tokens
    with ThreadPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(_relay, [(n, i) for i in range(len(RELAY_FACTS)) for n in range(1, REPEAT + 1)]))
    for r in rows:
        if r["round"] == 1:
            print(f"「{r['text']}」\n   原文：{r['fact']}")
        print(f"   {'✓' if r['kept'] else '✗ 沒講到重點'} 轉述：{r['relay'] or '（失敗或不採用 → 送原文）'}")
    print(f"沒講到重點 {sum(not r['kept'] for r in rows)}/{len(rows)}｜退回送原文 {sum(r['relay'] is None for r in rows)}/{len(rows)}")
    return rows, True


def _checks(items: List[Tuple[str, bool]]) -> bool:
    print("=" * 60)
    for label, ok in items:
        print(f"{'PASS' if ok else 'FAIL'}｜{label}")
    return all(ok for _, ok in items)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], parents=[_platform])
    ap.add_argument("item", choices=["l1", "l2", "l3", "relay"])
    ap.add_argument("--jobs", type=int, default=6, help="l1、l2 同時跑幾個子程序（預設 6）")
    ap.add_argument("--chat-tokens", type=int, default=config.CHAT_MAX_TOKENS, help="這次量測的 Chat token 上限（預設同產品；比較用，不改設定）")
    args = ap.parse_args()
    if not cloud_client.available():
        print(f"❌ 雲端不可用：{cloud_client.status_line()}")
        return 2
    rows, ok = {"l1": cmd_l1, "l2": cmd_l2, "l3": cmd_l3, "relay": cmd_relay}[args.item](args)
    out = config.LOG_DIR / "chat_dispatch" / f"{time.strftime('%Y%m%d-%H%M%S')}-{args.item}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(config.hide_home(json.loads(json.dumps(r, default=str))), ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(f"紀錄：{out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 導到檔案時預設不是 UTF-8
    sys.exit(main())
