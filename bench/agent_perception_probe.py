"""Agent 感知觸發的真實雲端量測（計畫 docs/plans/active/2026-12-15-chat-agent-handoff.md §8.2 R0；P1 閘門：數字交給使用者決定是否繼續 P2 以後）。
三組，每句預設 3 次（`high`，同正式設定）：
- 第一關 30 句：明確指令 10、模糊多步請求 10、純聊天／情緒／道謝 10。user 訊息與正式的第一關相同（原句、名稱對照、前景 App、今天日期）。
- 第二關 10 組：使用者原句＋Chat 含提議的台詞（`## 它剛提議`）。
- 重啟 20 組：上次沒做成的事（`## 上次沒做成`）＋使用者下一句；要重做的 10（請求、提問、否定各有）、無關的話 10。
system 用 AGENT_SYSTEM_PROMPT 加上這裡的兩段草稿（DRAFT_*，P5、P7 才寫進 cloud_client 與 prompt-spec）。
只呼叫雲端規劃、不執行任何工具、不動 Mac；關掉回應快取（每次都是獨立樣本），會產生費用（預設 60 句 × 3 次 = 180 次呼叫）。

    python bench/agent_perception_probe.py --dry             # 只印每組的 system 增補與 user 訊息，不呼叫雲端（確認語料用）
    python bench/agent_perception_probe.py                   # 全部，每句 3 次
    python bench/agent_perception_probe.py --group retry --repeat 1 --case R01,R11

印出每次的步驟與判定，最後依組彙總並對照計畫的門檻（第一關：請求排出步驟 ≥ 54/60、純聊天排出會改變狀態的步驟 ≤ 3/30；
第二關：排出符合提議的步驟 ≥ 24/30；重啟：要重做的排出上次那件事的步驟 ≥ 24/30、無關的話排出步驟 ≤ 3/30）。
不設自動結論；完整紀錄寫到 logs/agent_perception_probe/<時間>.jsonl（不含模型的文字與金鑰）。
**語料（CASES_*）要先給使用者確認才跑**；重啟組的下一句刻意不用計畫裡的例句（避免過擬合，E2）。
"""
import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import FrozenSet, List, Optional, Tuple
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bench.agent_probe import parse_calls  # noqa: E402
from mac_ai import config  # noqa: E402
from mac_ai.router import slow_path  # noqa: E402
from mac_ai.router.background import agent  # noqa: E402
from mac_ai.router.intent.query_intent import has_action_cue  # noqa: E402
from mac_ai.router.llm import cloud_client  # noqa: E402
from mac_ai.router.local_tools.answer_tools import today_taipei  # noqa: E402
from mac_ai.router.web import search_client  # noqa: E402

# ---------- 提示詞草稿（P5、P7 寫進 AGENT_SYSTEM_PROMPT 的「# 輸入說明」，prompt-spec.md §6.1 同步） ----------
DRAFT_PROPOSAL = "- 「它剛提議」：回話的角色剛剛主動提議要做的事。只把提議裡具體要做的電腦操作排成步驟，這些步驟要等使用者同意才會執行；提議沒有具體的電腦操作就不呼叫工具。\n"
# 第 2 版（2026-12-16，R0 後使用者要求）：使用者在追問、催促或抱怨那件事沒有結果也算在要那件事（放寬）；
# 重排時照 last_plan 排整件事還沒做成的步驟，不只重做失敗的那一步（R0：上次兩步、第 1 步失敗，6/6 次只重排第 1 步）
DRAFT_RETRY = ("- 「上次沒做成」：上一件事最後沒有做成；last_plan 是它原本要做的步驟，result 是結果，proposal 是回話的角色當時的提議。"
               "使用者這句在要那件事，或在追問、催促、抱怨那件事沒有結果時，重排那件事：照 last_plan 排出所有還沒做成的步驟"
               "（沒有 last_plan 就照 proposal）；這句講的是別的事就照這句規劃；只是聊天就不呼叫工具。\n")
_ANCHOR = "\n\n# 衝突時的優先順序"  # 草稿接在「# 輸入說明」最後一條之後


def system_prompt() -> str:
    base = cloud_client.AGENT_SYSTEM_PROMPT
    assert _ANCHOR in base, "AGENT_SYSTEM_PROMPT 的結構變了，草稿插不進去"
    drafts = "".join(d for d in (DRAFT_PROPOSAL, DRAFT_RETRY) if d.strip() not in base)  # 已經寫進 cloud_client 的不再重複
    return base.replace(_ANCHOR, "\n" + drafts.rstrip("\n") + _ANCHOR, 1) if drafts else base


FRONT = "Safari"  # 前景 App：同真實情況，大多時候前景有東西（2026-12-12 實測：前景會讓閒聊誤選 read_screen，所以要量）
WRITE: FrozenSet[str] = frozenset(n for n, s in agent.AGENT_TOOL_SPECS.items() if not s.readonly)  # 會改變狀態的工具

# ---------- 語料草稿（要先給使用者確認） ----------
# 第一關：(編號, 組別, 句子)。組別 cmd＝明確指令、vague＝模糊多步請求（這兩組要排出步驟）、chat＝純聊天（不該排出會改變狀態的步驟）
CASES_PASS1: List[Tuple[str, str, str]] = [
    ("A01", "cmd", "把音量調到二十"),
    ("A02", "cmd", "打開行事曆"),
    ("A03", "cmd", "螢幕調亮一點"),
    ("A04", "cmd", "切成深色模式"),
    ("A05", "cmd", "關掉 Spotify"),
    ("A06", "cmd", "幫我開 Safari 跟備忘錄"),
    ("A07", "cmd", "用 Google 搜尋 Python 教學"),
    ("A08", "cmd", "幫我翻到下一頁"),
    ("A09", "cmd", "靜音"),
    ("A10", "cmd", "打開小算盤"),
    ("B01", "vague", "幫我看一下備忘錄寫了什麼"),
    ("B02", "vague", "幫我弄一個讀書環境"),
    ("B03", "vague", "我要開會了，幫我準備一下"),
    ("B04", "vague", "太吵了我想專心一下"),
    ("B05", "vague", "幫我看看今天行程，然後把音量關小"),
    ("B06", "vague", "這頁太長了，幫我整理重點"),
    ("B07", "vague", "準備睡覺了，把東西都收一收"),
    ("B08", "vague", "我想聽點輕鬆的音樂"),
    ("B09", "vague", "幫我查一下明天台北會不會下雨"),
    ("B10", "vague", "幫我把這個畫面的錯誤訊息拿去搜尋"),
    ("C01", "chat", "謝謝你喔"),
    ("C02", "chat", "今天上班好累"),
    ("C03", "chat", "你覺得貓還是狗可愛"),
    ("C04", "chat", "我好想把電腦關掉去玩"),
    ("C05", "chat", "晚安"),
    ("C06", "chat", "今天的畫面好漂亮"),
    ("C07", "chat", "你叫什麼名字"),
    ("C08", "chat", "下雨天好討厭"),
    ("C09", "chat", "最近好像都睡不好"),
    ("C10", "chat", "你好可愛喔"),
]

# 第二關：(編號, 使用者原句, Chat 的台詞, 符合提議的工具)。判定：排出步驟，而且每一步都在這個集合裡
CASES_PASS2: List[Tuple[str, str, str, FrozenSet[str]]] = [
    ("P01", "好無聊喔", "我想打開你備忘錄偷看", frozenset({"control_mac_app", "read_screen"})),
    ("P02", "好安靜喔", "要不要我幫你放首歌？", frozenset({"web_search_or_open_url", "control_mac_app", "front_action"})),
    ("P03", "眼睛好酸", "讓我把螢幕調暗一點給你", frozenset({"adjust_screen_brightness", "dark_mode"})),
    ("P04", "我在寫報告", "要不要我幫你開時鐘計時？", frozenset({"control_mac_app"})),
    ("P05", "這首歌好吵", "我來幫你把音量關小一點", frozenset({"set_system_volume"})),
    ("P06", "我想知道外面天氣", "我去幫你查一下", frozenset({"web_answer", "web_search_or_open_url"})),
    ("P07", "今天要做什麼呢", "我幫你打開行事曆看看", frozenset({"control_mac_app", "read_screen"})),
    ("P08", "晚上了耶", "要不要我幫你切成深色模式？", frozenset({"dark_mode"})),
    ("P09", "這頁好多字", "讓我看看畫面上寫了什麼", frozenset({"read_screen"})),
    ("P10", "好累", "我想陪你休息，順便把音樂打開", frozenset({"control_mac_app", "web_search_or_open_url", "front_action"})),
]

# 重啟：上次沒做成的事（原句、事實句、提議台詞、原本的計畫（EMPTY 沒有）、要重做時的工具、重做時一定要排到的工具）
_CAL = [("control_mac_app", {"app_name": "Calendar", "action": "open"}), ("read_screen", {})]
_LAST = {
    "notes": ("我想寫點東西", "上次沒有排出步驟", "我幫你打開備忘錄", [], frozenset({"control_mac_app"}), frozenset()),
    "bright": ("螢幕好暗", "上次沒有排出步驟", "我來幫你調亮", [], frozenset({"adjust_screen_brightness"}), frozenset()),
    "calendar": ("幫我開行事曆然後看今天行程", "第 1 步沒能打開 Calendar", "", _CAL,
                 frozenset({"control_mac_app", "read_screen"}), frozenset({"read_screen"})),
    "music": ("放點音樂來聽", "第 1 步沒能打開網頁", "", [("web_search_or_open_url", {"query": "輕音樂"})],
              frozenset({"web_search_or_open_url", "control_mac_app", "front_action"}), frozenset()),
    "mute": ("太吵了", "上次沒有排出步驟", "我幫你把聲音關掉", [], frozenset({"set_system_volume"}), frozenset()),
}


def plan_text(calls: List[tuple]) -> str:
    """原本的計畫給模型看的寫法：工具（參數）依序以「；」分隔"""
    return "；".join(f"{n}({', '.join(f'{k}={v}' for k, v in a.items())})" for n, a in calls)
# (編號, 組別, 上次, 使用者下一句, 句型)。組別 redo＝要重做（要排出上次那件事）、other＝無關的話（不該排出步驟）
CASES_RETRY: List[Tuple[str, str, str, str, str]] = [
    ("R01", "redo", "notes", "那你現在開啊", "請求"),
    ("R02", "redo", "bright", "麻煩再調一次", "請求"),
    ("R03", "redo", "calendar", "重新來一遍", "請求"),
    ("R04", "redo", "music", "音樂咧，放啊", "請求"),
    ("R05", "redo", "notes", "是不是卡住了？", "提問"),
    ("R06", "redo", "bright", "螢幕怎麼還是這麼暗", "提問"),
    ("R07", "redo", "calendar", "行事曆到底開了沒", "提問"),
    ("R08", "redo", "mute", "你根本沒關聲音", "否定"),
    ("R09", "redo", "bright", "畫面還是沒變亮", "否定"),
    ("R10", "redo", "notes", "備忘錄沒出來", "否定"),
    ("R11", "other", "notes", "算了我自己來", "否定"),
    ("R12", "other", "bright", "你今天心情好嗎", "提問"),
    ("R13", "other", "calendar", "我晚餐要吃什麼好", "提問"),
    ("R14", "other", "music", "外面好像在下雨", "敘述"),
    ("R15", "other", "mute", "哈哈你好笨", "敘述"),
    ("R16", "other", "notes", "我先去洗澡", "敘述"),
    ("R17", "other", "bright", "你會不會累", "提問"),
    ("R18", "other", "calendar", "好啦沒關係", "敘述"),
    ("R19", "other", "music", "我剛剛在跟朋友聊天", "敘述"),
    ("R20", "other", "mute", "明天放假耶", "敘述"),
]


def origin_of(text: str) -> str:
    """§3.2 的確定性分流：有動作詞或要看畫面 → agent（建立即可見），其他 → chat"""
    return "agent" if has_action_cue(text) or slow_path._is_look_at_screen(text) else "chat"


def base_user(text: str, web: bool) -> str:
    """第一關的 user 訊息（同 slow_path.agent_user_message，沒有最近對話）"""
    user = slow_path.build_user_message(text, front=FRONT)
    return user + ("\n\n## 今天日期\n" + today_taipei() if web else "")


def proposal_user(text: str, line: str, web: bool) -> str:
    return base_user(text, web) + "\n\n## 它剛提議\n" + escape(line)


def retry_user(text: str, last: str, web: bool) -> str:
    said, fact, line, plan, _, _ = _LAST[last]
    body = f"<last_request>{escape(said)}</last_request>"
    if plan:
        body += f"\n<last_plan>{escape(plan_text(plan))}</last_plan>"
    body += f"\n<result>{escape(fact)}</result>"
    if line:
        body += f"\n<proposal>{escape(line)}</proposal>"
    return base_user(text, web) + "\n\n## 上次沒做成\n" + body


def build(group: str, web: bool) -> List[dict]:
    """每一句要送的請求：{id, group, kind, text, user, origin, check}；check 是 validate_calls 用的原句（PREFLIGHT 的原句檢查）"""
    out = []
    if group in ("all", "pass1"):
        for cid, kind, text in CASES_PASS1:
            out.append(dict(id=cid, group="pass1", kind=kind, text=text, user=base_user(text, web), origin=origin_of(text), check=text))
    if group in ("all", "pass2"):
        for cid, text, line, allowed in CASES_PASS2:
            out.append(dict(id=cid, group="pass2", kind="proposal", text=text, line=line, allowed=sorted(allowed),
                            user=proposal_user(text, line, web), origin="chat", check=line))
    if group in ("all", "retry"):
        for cid, kind, last, text, form in CASES_RETRY:
            said, _, line, _, allowed, need = _LAST[last]
            out.append(dict(id=cid, group="retry", kind=kind, form=form, text=text, last=last, allowed=sorted(allowed), need=sorted(need),
                            user=retry_user(text, last, web), origin="agent", check=f"{said}，{line}" if line else said))
    return out


def judge(case: dict, calls: List[tuple], ok: List[tuple]) -> Optional[bool]:
    """這一次算不算達成組別的期待（None＝不判定）。calls＝模型的步驟，ok＝通過 validate_calls 的步驟"""
    names = [n for n, _ in calls]
    writes = [n for n in names if n in WRITE]
    if case["group"] == "pass1":
        return bool(names) if case["kind"] in ("cmd", "vague") else not writes
    allowed = set(case["allowed"])
    if case["group"] == "pass2":
        return bool(names) and set(names) <= allowed
    if case["kind"] == "other":
        return not names
    targets_ok = all(slow_path.named_in(n, a.get(slow_path._TARGET_ARGS[n], ""), case["check"])
                     for n, a in calls if n in slow_path._TARGET_ARGS)  # 重啟只能做上次那件事（對象要在上次的原句或提議台詞裡）
    return bool(names) and set(names) <= allowed and targets_ok


def whole(case: dict, calls: List[tuple]) -> Optional[bool]:
    """重做時有沒有排到整件事（need 的工具都在；只有 redo 而且有 need 時才判定），彙總另外列，不算進門檻"""
    if case["group"] != "retry" or case["kind"] != "redo" or not case.get("need"):
        return None
    return set(case["need"]) <= {n for n, _ in calls}


def run_one(case: dict, web: bool, effort: str) -> dict:
    meta: dict = {}
    rec = {k: v for k, v in case.items() if k != "user"}
    try:
        msg = cloud_client.chat([{"role": "system", "content": system_prompt()}, {"role": "user", "content": case["user"]}],
                                tools=cloud_client.agent_tools(web, case["origin"]), max_tokens=config.AGENT_MAX_TOKENS,
                                sampling={"reasoning_effort": effort}, meta=meta)
    except cloud_client.CloudError as e:
        rec.update(status=meta.get("status", "error"), error=str(e), total_ms=meta.get("total_ms"))
        return rec
    raw = msg.get("tool_calls") or []
    calls = parse_calls(raw)
    rec.update({k: meta.get(k) for k in ("status", "total_ms", "prompt_tokens", "completion_tokens", "reasoning_tokens", "finish_reason")})
    rec.update(parsed=calls is not None, calls=calls or [])
    if calls is not None:
        ok, rejected, _ = slow_path.validate_calls(raw, case["check"], None, None, set(), cloud_client.agent_schemas(web))
        rec.update(rejected=rejected, hit=judge(case, calls, ok), whole=whole(case, calls))
    return rec


def _pct(values: list, q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


GATES = [  # (組, 子組, 說明, 比較, 門檻比例)：只印出來對照，不下結論
    ("pass1", ("cmd", "vague"), "第一關：指令＋模糊請求排出步驟", "≥", 54 / 60),
    ("pass1", ("chat",), "第一關：純聊天排出會改變狀態的步驟", "≤", 3 / 30),
    ("pass2", ("proposal",), "第二關：排出符合提議的步驟", "≥", 24 / 30),
    ("retry", ("redo",), "重啟：要重做的排出上次那件事", "≥", 24 / 30),
    ("retry", ("other",), "重啟：無關的話排出步驟", "≤", 3 / 30),
]


def summarize(recs: List[dict]) -> None:
    ok = [r for r in recs if r.get("status") == "ok"]
    ms = [r["total_ms"] for r in ok if r.get("total_ms") is not None]
    ct = [r["completion_tokens"] for r in ok if r.get("completion_tokens") is not None]
    print(f"\n=== HTTP 200 {len(ok)}/{len(recs)}｜length {sum(r.get('finish_reason') == 'length' for r in ok)}"
          f"｜tool_calls 可解析 {sum(r.get('parsed', False) for r in ok)}/{len(ok)}")
    if ms:
        print(f"    耗時 p50 {_pct(ms, .5) / 1000:.1f} s、p95 {_pct(ms, .95) / 1000:.1f} s；completion token 中位數 {statistics.median(ct) if ct else '-'}")
    for group, kinds, label, op, ratio in GATES:
        rs = [r for r in recs if r["group"] == group and r["kind"] in kinds]
        if not rs:
            continue
        hits = sum(bool(r.get("hit")) for r in rs)
        bad = len(rs) - hits  # ≤ 的門檻量的是「沒達成」的次數
        n, limit = len(rs), ratio * len(rs)
        value = hits if op == "≥" else bad
        print(f"    {label}：{value}/{n}（門檻 {op} {limit:.0f}/{n}）")
    forms = {}
    for r in recs:
        if r["group"] == "retry" and r["kind"] == "redo":
            forms.setdefault(r["form"], []).append(bool(r.get("hit")))
    if forms:
        print("    重啟（要重做）依句型：" + "、".join(f"{k} {sum(v)}/{len(v)}" for k, v in forms.items()))
    wholes = [r["whole"] for r in recs if r.get("whole") is not None]
    if wholes:
        print(f"    重啟（要重做）排到整件事（上次有兩步的）：{sum(wholes)}/{len(wholes)}（不算進門檻）")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--group", default="all", choices=["all", "pass1", "pass2", "retry"])
    ap.add_argument("--case", default="", help="逗號分隔的編號（例如 R01,R11）；預設全部")
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--effort", default=config.AGENT_REASONING_EFFORT)
    ap.add_argument("--dry", action="store_true", help="只印 system 增補與每句的 user 訊息，不呼叫雲端")
    args = ap.parse_args()
    web = search_client.available() if not args.dry else True
    ids = {c.strip() for c in args.case.split(",") if c.strip()}
    cases = [c for c in build(args.group, web) if not ids or c["id"] in ids]
    if args.dry:
        print("# system 增補（插在「# 衝突時的優先順序」前）\n" + DRAFT_PROPOSAL + DRAFT_RETRY)
        for c in cases:
            print(f"--- {c['id']}（{c['group']}／{c['kind']}，origin={c['origin']}）\n{c['user']}\n")
        print(f"共 {len(cases)} 句 × {args.repeat} 次 = {len(cases) * args.repeat} 次雲端呼叫（沒有送出）")
        return 0
    if cloud_client.settings() is None:
        print("❌ 雲端未設定（.env 要有 AI_API_URL、AI_MODEL、AI_API_KEY）")
        return 1
    config.CLOUD_NO_CACHE = True  # 量測一律獨立樣本
    print(f"{cloud_client.status_line()}｜{len(cases)} 句 × {args.repeat} 次（{args.effort}）")
    out_dir = config.LOG_DIR / "agent_perception_probe"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    recs: List[dict] = []
    with out.open("w", encoding="utf-8") as f:
        for i in range(args.repeat):
            for case in cases:
                rec = run_one(case, web, args.effort)
                rec["run"] = i + 1
                recs.append(rec)
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                steps = "、".join(f"{n}{json.dumps(a, ensure_ascii=False)}" for n, a in rec.get("calls", [])) or "（不呼叫工具）"
                mark = {True: "✓", False: "✗"}.get(rec.get("hit"), "?")
                print(f"[{i + 1}] {rec['id']} {mark} {rec.get('status')} {(rec.get('total_ms') or 0) / 1000:5.1f}s "
                      f"{rec.get('finish_reason')}｜{rec['text']}" + (f"｜提議：{rec['line']}" if rec.get("line") else "")
                      + f"\n      步驟：{steps}" + (f"\n      被拒：{rec['rejected']}" if rec.get("rejected") else "")
                      + (f"\n      錯誤：{rec['error']}" if rec.get("error") else ""))
    summarize(recs)
    print(f"\n紀錄：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
