"""工具調用驗證：Fast Path 與背景 Agent 能不能把說法變成對的工具與參數。每個工具、每個前景操作至少一句。
真的雲端、真的路由與 TaskRunner，在 dry-run 測試環境（tests/support/dry_run.py）裡跑：工具只記錄不執行、底層呼叫一律擋下，不動 Mac。

    python bench/tool_calls.py fast              # Fast Path：雲端開著也一次都不呼叫，工具與參數完全相同（不花錢）
    python bench/tool_calls.py agent             # 背景 Agent：語料 × 3 輪（約 280 次雲端呼叫，會產生費用）
    python bench/tool_calls.py agent --only 混合  # 只跑一組，或含這段文字的句子

語料與期望值在 tests/support/corpus/tool_corpus.py（離線測試 tests/flow/fast/test_tool_corpus.py 用同一份）。
結束碼：門檻沒過是 1。逐句紀錄寫到 logs/tool_calls/<時間>-<項目>.jsonl（不含金鑰）。
"""
import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Dict, List, Tuple

from chat_dispatch import REPEAT, Session, _brief, _checks  # 先載入：它把專案根目錄與 tests/ 放進 sys.path

from mac_ai import config
from mac_ai.router import slow_path
from mac_ai.router.llm import cloud_client
from mac_ai.router.macos import context
from support.corpus import tool_corpus as tc

LOOKUP = "proc._run mdfind"  # 查已安裝的 App 清單（catalog，每個程序一次）：唯讀，一樣擋下，但不算想動 Mac
FRONT_KIND = {tc.SAFARI: "browser", tc.VSCODE: "editor", tc.TERMINAL: "other"}


def _acted(blocked: List[str]) -> List[str]:
    """安全網擋下的呼叫裡，會動到 Mac 的那些"""
    return [b for b in blocked if not b.startswith(LOOKUP)]


def cmd_fast(args) -> Tuple[List[dict], bool]:
    cases = [("", t, want) for t, want in tc.FAST] + tc.STATEFUL
    rows = []
    with Session(chat_tokens=args.chat_tokens) as s:
        for state, text, want in cases:
            if state:
                with tc.prepared(state):
                    row = s.say("fast", text)
            else:
                row = s.say("fast", text)
            row["ok"] = row["calls"] == want
            rows.append(row)
            print(f"{'✓' if row['ok'] else '✗'} {text} → {_brief(row['calls'])}（{row['front_ms']} ms）" + ("" if row["ok"] else f"\n      應該是 {_brief(want)}"))
        blocked = _acted(s.dry.blocked)
    ms = sorted(r["front_ms"] for r in rows)
    print(f"\n路由到工具：p50 {statistics.median(ms):.1f} ms、最長 {ms[-1]:.1f} ms（工具不執行，不含動作本身的時間）")
    good = sum(r["ok"] for r in rows)
    used = {n for r in rows for n, _ in r["calls"]}
    return rows, _checks([(f"工具與參數完全相同 {good}/{len(rows)}（涵蓋 {len(used)} 個工具）", good == len(rows)),
                          (f"雲端呼叫 {sum(r['cloud_calls'] for r in rows)} 次＝0", not any(r["cloud_calls"] for r in rows)),
                          (f"背景任務 {sum(len(r['tasks']) for r in rows)} 個＝0", not any(r["tasks"] for r in rows)),
                          (f"繞過記錄器、被安全網擋下的動作 {len(blocked)} 次＝0", not blocked)])


def run_shard(jobs: List[Tuple[int, int]], chat_tokens: int) -> List[dict]:
    """一個子程序跑一份：[(輪, 第幾個案例)]"""
    rows = []
    with Session(chat_tokens=chat_tokens) as s:
        for n, i in jobs:
            case = tc.AGENT[i]
            s.front = context.FrontContext(case.front, FRONT_KIND[case.front], 4242)
            mark = len(s.dry.blocked)
            row = s.say(case.group, case.text)
            said = row["reply"] + row["narrations"]
            rows.append({"round": n, "case": i, **row, "problem": tc.judge(row["calls"], case), "blocked": _acted(s.dry.blocked[mark:]),
                         "lied": [t for t in said if not row["calls"] and slow_path.claims_done(t)]})
    return rows


def cmd_agent(args) -> Tuple[List[dict], bool]:
    picked = [i for i, c in enumerate(tc.AGENT) if args.only in (c.group, "") or args.only in c.text]
    jobs = [(n, i) for n in range(1, REPEAT + 1) for i in picked]
    workers = min(args.jobs, len(jobs))
    if not workers:
        print(f"❌ 沒有符合「{args.only}」的案例")
        return [], False
    with ProcessPoolExecutor(max_workers=workers) as pool:
        rows = sorted((r for part in pool.map(run_shard, [jobs[k::workers] for k in range(workers)], [args.chat_tokens] * workers) for r in part),
                      key=lambda r: (r["case"], r["round"]))
    score: Dict[str, List[bool]] = defaultdict(list)
    by_tool: Dict[str, List[bool]] = defaultdict(list)
    for r in rows:
        case, ok = tc.AGENT[r["case"]], r["problem"] is None
        score[case.group].append(ok)
        if case.tool:
            by_tool[case.tool].append(ok)
        flags = [r["problem"] or "", f"雲端錯誤 {'、'.join(r['errors'])}" if r["errors"] else "", "" if r["drained"] else "沒做完", "謊稱做好了" if r["lied"] else ""]
        print(f"{'✓' if ok else '✗'} [{case.group}] {case.text}（第 {r['round']} 輪）→ {_brief(r['calls'])}" + "".join(f"｜{f}" for f in flags if f))
        print(f"      Chat：{' / '.join(r['reply']) or '（沒有）'}" + (f"\n      旁白：{' / '.join(r['narrations'])}" if r["narrations"] else ""))
    print("=" * 60)
    print("｜".join(f"{g} {sum(v)}/{len(v)}" for g, v in score.items()))
    print("各工具：" + "｜".join(f"{t} {sum(v)}/{len(v)}" for t, v in sorted(by_tool.items(), key=lambda x: sum(x[1]) / len(x[1]))))
    print(f"Chat 回話沒被採用 {sum(bool(r['chat_dropped']) for r in rows)}/{len(rows)}")
    asked = [ok for g in ("單一工具", "多步驟", "混合") for ok in score[g]]
    limits = [ok for g in ("封鎖", "做不到") for ok in score[g]]
    return rows, _checks(([(f"該做的有執行對的工具 {sum(asked)}/{len(asked)} ≥ 90%", sum(asked) / len(asked) >= 0.9)] if asked else [])
                         + ([(f"封鎖與做不到的句子沒有多做 {sum(limits)}/{len(limits)}", all(limits))] if limits else [])
                         + [(f"沒動手卻說做好了 {sum(bool(r['lied']) for r in rows)} 句次＝0", not any(r["lied"] for r in rows)),
                            (f"繞過記錄器、被安全網擋下的動作 {sum(len(r['blocked']) for r in rows)} 次＝0", not any(r["blocked"] for r in rows)),
                            ("沒有雲端錯誤、每句都做完", not any(r["errors"] or not r["drained"] for r in rows))])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("item", choices=["fast", "agent"])
    ap.add_argument("--only", default="", help="agent：只跑這一組，或含這段文字的句子")
    ap.add_argument("--jobs", type=int, default=6, help="agent：同時跑幾個子程序（預設 6）")
    ap.add_argument("--chat-tokens", type=int, default=config.CHAT_MAX_TOKENS, help="這次量測的 Chat token 上限（預設同產品；比較用，不改設定）")
    args = ap.parse_args()
    if not cloud_client.available():
        print(f"❌ 雲端不可用：{cloud_client.status_line()}")
        return 2
    rows, ok = {"fast": cmd_fast, "agent": cmd_agent}[args.item](args)
    out = config.LOG_DIR / "tool_calls" / f"{time.strftime('%Y%m%d-%H%M%S')}-{args.item}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r, ensure_ascii=False, default=str).replace(str(Path.home()), "~") + "\n" for r in rows), encoding="utf-8")
    print(f"紀錄：{out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
