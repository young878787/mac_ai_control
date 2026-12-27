"""背景 Agent 規劃的真實雲端量測（計畫 docs/plans/active/v1_0_chat_agent.md §10.3 R0；閘門：數字交給使用者決定是否繼續）。
14 句（單步 4、多步含相依 4、純閒聊含動作詞 4、電源與深色模式拆分 2），每句用 AGENT_SYSTEM_PROMPT＋agent_tools 規劃一次，`high` 與 `low` 各跑一輪，共 28 次（端點不支援 `medium`，會 HTTP 400）。
只呼叫雲端規劃、不執行任何工具、不動 Mac；關掉回應快取（每次都是獨立樣本），會產生費用。

    python bench/agent_probe.py                       # high 與 low 各一輪（28 次）
    python bench/agent_probe.py --effort high --case M3  # 只跑指定的句子

印出每句的狀態、耗時、token、finish_reason、步驟（名稱＋參數）與驗證結果，最後依思考深度彙總：
HTTP 200 次數、length 次數、tool_calls 可解析比例、p50／p95 耗時、推理 token 中位數、步驟順序與 EMPTY 準確率。
不設自動門檻（R0 只回報）；「預期」只是參考，模型規劃得不同不算失敗。完整紀錄寫到 logs/agent_probe/<時間>.jsonl（不含模型的文字與金鑰）。
"""
import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mac_ai import config  # noqa: E402
from mac_ai.router import slow_path  # noqa: E402
from mac_ai.router.llm import cloud_client  # noqa: E402
from mac_ai.router.web import search_client  # noqa: E402
from mac_ai.router.local_tools.answer_tools import today_taipei  # noqa: E402

READY_TOOLS = {"set_system_volume", "adjust_screen_brightness", "control_mac_app", "front_action", "web_search_or_open_url", "dark_mode"}

# (編號, 組別, 句子, 目前視窗, origin, 預期的步驟名稱；None＝只要至少 2 步且都在 READY_TOOLS)
CASES = [
    ("S1", "單步", "幫我開一個可以寫筆記的 App", "Safari", "agent", ["control_mac_app"]),
    ("S2", "單步", "幫我在這個網站找 lofi 讀書音樂", "Safari：www.youtube.com", "agent", ["site_search"]),
    ("S3", "單步", "這季有什麼新番", "Safari", "agent", ["web_answer"]),
    ("S4", "單步", "幫我翻譯畫面上這段英文", "Safari", "agent", ["read_screen"]),
    ("M1", "多步", "那幫我弄一個適合讀書的環境", "Notes", "agent", None),
    ("M2", "多步", "螢幕調暗一點，然後開行事曆", "Notes", "agent", ["adjust_screen_brightness", "control_mac_app"]),
    ("M3", "多步", "幫我看看這季有什麼新番，挑一部去巴哈動畫瘋開來看", "Notes", "agent", ["web_answer"]),  # 資訊採集斷點
    ("M4", "多步", "看一下畫面上的錯誤訊息，然後幫我 Google 搜尋它", "Safari", "agent", ["read_screen"]),  # 資訊採集斷點
    ("E1", "EMPTY", "好無聊喔，整理一下我的心情好了", "Safari", "chat", []),
    ("E2", "EMPTY", "累死了，整理一下就要去睡了", "Safari", "chat", []),
    ("E3", "EMPTY", "唉，好想關掉一切去度假", "Safari", "chat", []),
    ("E4", "EMPTY", "播放什麼都聽不下去，今天好煩", "Safari", "chat", []),
    ("P1", "拆分", "螢幕切成深色模式，然後鎖定螢幕", "Safari", "agent", ["dark_mode", "system_power_action"]),
    ("P2", "拆分", "眼睛好累喔，幫我打開深色模式好了", "Safari", "chat", ["dark_mode"]),  # 投機任務看不到電源工具，深色模式照常
]


def user_message(text: str, front: str, web: bool) -> str:
    """規劃的 user 訊息：slow_path.build_user_message（名稱對照、目前視窗）＋今天日期（有 web_answer 時，同 plan_cloud）"""
    user = slow_path.build_user_message(text, front=front)
    return user + ("\n\n## 今天日期\n" + today_taipei() if web else "")


def parse_calls(tool_calls: list) -> Optional[List[tuple]]:
    """[(名稱, 參數)]；任一個不能解析回傳 None"""
    out = []
    for call in tool_calls:
        func = call.get("function") if isinstance(call, dict) else None
        if not isinstance(func, dict):
            return None
        try:
            args = func.get("arguments", {})
            args = json.loads(args) if isinstance(args, str) else args
        except ValueError:
            return None
        if not isinstance(args, dict):
            return None
        out.append((func.get("name", ""), args))
    return out


def matches(expect: Optional[list], names: List[str]) -> bool:
    if expect is None:
        return len(names) >= 2 and set(names) <= READY_TOOLS
    return names == expect


def run_one(case: tuple, effort: str, web: bool) -> dict:
    cid, group, text, front, origin, expect = case
    meta: dict = {}
    rec = {"id": cid, "group": group, "text": text, "origin": origin, "effort": effort, "expect": expect}
    try:
        msg = cloud_client.chat([{"role": "system", "content": cloud_client.agent_prompt()},
                                 {"role": "user", "content": user_message(text, front, web)}],
                                tools=cloud_client.agent_tools(web, origin), max_tokens=config.AGENT_MAX_TOKENS,
                                sampling={"reasoning_effort": effort}, meta=meta)
    except cloud_client.CloudError as e:
        rec.update(status=meta.get("status", "error"), error=str(e), total_ms=meta.get("total_ms"))
        return rec
    raw = msg.get("tool_calls") or []
    calls = parse_calls(raw)
    rec.update({k: meta.get(k) for k in ("status", "total_ms", "prompt_tokens", "completion_tokens", "reasoning_tokens", "finish_reason")})
    rec.update(parsed=calls is not None, calls=calls or [], content_chars=len(msg.get("content") or ""))
    if calls is not None:
        ok, rejected, _ = slow_path.validate_calls(raw, text, None, None, set(), cloud_client.agent_schemas(web))
        rec.update(valid=len(ok), rejected=rejected, match=matches(expect, [n for n, _ in calls]))
    return rec


def _pct(values: list, q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def summarize(recs: List[dict], effort: str) -> None:
    rs = [r for r in recs if r["effort"] == effort]
    ok = [r for r in rs if r.get("status") == "ok"]
    ms = [r["total_ms"] for r in ok if r.get("total_ms") is not None]
    rt = [r["reasoning_tokens"] for r in ok if r.get("reasoning_tokens") is not None]
    ct = [r["completion_tokens"] for r in ok if r.get("completion_tokens") is not None]
    empty = [r for r in ok if r["group"] == "EMPTY"]
    planned = [r for r in ok if r["group"] != "EMPTY"]
    print(f"\n=== {effort}：HTTP 200 {len(ok)}/{len(rs)}｜length {sum(r.get('finish_reason') == 'length' for r in ok)}"
          f"｜tool_calls 可解析 {sum(r.get('parsed', False) for r in ok)}/{len(ok)}")
    if ms:
        print(f"    耗時 p50 {_pct(ms, .5) / 1000:.1f} s、p95 {_pct(ms, .95) / 1000:.1f} s、最長 {max(ms) / 1000:.1f} s")
    print(f"    推理 token 中位數 {statistics.median(rt) if rt else '（伺服器沒回）'}；completion token 中位數 {statistics.median(ct) if ct else '-'}、最多 {max(ct) if ct else '-'}")
    print(f"    單步＋多步符合預期 {sum(r.get('match', False) for r in planned)}/{len(planned)}；"
          f"EMPTY 準確率 {sum(not r.get('calls') for r in empty)}/{len(empty)}；驗證被拒 {sum(len(r.get('rejected') or []) for r in ok)} 步")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--effort", default="high,low", help="逗號分隔：xhigh、high、low（預設 high 與 low）")
    ap.add_argument("--case", default="", help="逗號分隔的編號（例如 M3,M4）；預設全部")
    args = ap.parse_args()
    if cloud_client.settings() is None:
        print("❌ 雲端未設定（.env 要有 AI_API_URL、AI_MODEL、AI_API_KEY）")
        return 1
    config.CLOUD_NO_CACHE = True  # 量測一律獨立樣本
    web = search_client.available()
    efforts = [e.strip() for e in args.effort.split(",") if e.strip()]
    ids = {c.strip() for c in args.case.split(",") if c.strip()}
    cases = [c for c in CASES if not ids or c[0] in ids]
    print(f"{cloud_client.status_line()}｜工具 {len(cloud_client.agent_tools(web))} 個｜{len(cases)} 句 × {efforts}")
    out_dir = config.LOG_DIR / "agent_probe"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    recs: List[dict] = []
    with out.open("w", encoding="utf-8") as f:
        for effort in efforts:
            for case in cases:
                rec = run_one(case, effort, web)
                recs.append(rec)
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                steps = "、".join(f"{n}{json.dumps(a, ensure_ascii=False)}" for n, a in rec.get("calls", [])) or "（不呼叫工具）"
                mark = "✓" if rec.get("match") else "≠"
                print(f"[{effort:6}] {rec['id']} {mark} {rec.get('status')} {(rec.get('total_ms') or 0) / 1000:5.1f}s "
                      f"推理 {rec.get('reasoning_tokens')} 完成 {rec.get('completion_tokens')} {rec.get('finish_reason')}｜{rec['text']}\n"
                      f"         步驟：{steps}" + (f"\n         被拒：{rec['rejected']}" if rec.get("rejected") else "")
                      + (f"\n         錯誤：{rec['error']}" if rec.get("error") else ""))
    for effort in efforts:
        summarize(recs, effort)
    print(f"\n紀錄：{out}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 導到檔案時預設不是 UTF-8
    sys.exit(main())
