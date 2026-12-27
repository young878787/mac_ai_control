"""工具調用驗證：Fast Path 與背景 Agent 能不能把說法變成對的工具與參數。每個工具、每個前景操作至少一句。
真的雲端、真的路由與 TaskRunner，在 dry-run 測試環境（tests/support/dry_run.py）裡跑：工具只記錄不執行、底層呼叫一律擋下，不動這台電腦。

    python bench/tool_calls.py fast              # Fast Path：雲端開著也一次都不呼叫，工具與參數完全相同（不花錢）
    python bench/tool_calls.py compare           # 比較 Windows 版與 macOS 版提示詞：最少 12 次、最多 27 次雲端呼叫（會產生費用）
    python bench/tool_calls.py agent             # 背景 Agent：語料 × 3 輪（約 400 次雲端呼叫：Chat 138、旁白約 117、Agent 約 150，會產生費用）
    python bench/tool_calls.py agent --only 混合  # 只跑一組，或含這段文字的句子
    python bench/tool_calls.py agent --platform windows  # 用另一個平台的提示詞、工具描述與詞庫跑（預設照這台電腦）；前景與 App 範例照平台換

語料與期望值在 tests/support/corpus/tool_corpus.py（離線測試 tests/flow/fast/test_tool_corpus.py 用同一份）。
compare 只量 Agent 第一次選的工具（前景回話、旁白、重新規劃用固定內容，不呼叫雲端），句子是語料的 COMPARE。先跑 Windows 版一輪，
全對就通過（macOS 版不可能更高）；答錯的句子 macOS 版加跑 3 次、Windows 版加跑 2 次，每一句答對的次數都不低於 macOS 版才通過。
答錯超過 3 句，或有雲端錯誤，就停下來不再花錢。一個程序只能是一個平台，所以每一段用子程序跑 plan。
結束碼：門檻沒過是 1。逐句紀錄寫到 logs/tool_calls/<時間>-<項目>-<平台>.jsonl（不含金鑰）。
"""
import argparse
import json
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from chat_dispatch import REPEAT, Session, _brief, _checks, _platform  # 先載入：它把專案根目錄與 tests/ 放進 sys.path

from mac_ai import config
from mac_ai.router import slow_path
from mac_ai.router.llm import cloud_client
from mac_ai.router.text import context
from mac_ai.router.text.lexicon import APP_KIND
from support.corpus import tool_corpus as tc

FAST, STATEFUL, AGENT = tc.on_platform(config.WINDOWS)


def cmd_fast(args) -> Tuple[List[dict], bool]:
    cases = [("", t, want) for t, want in FAST] + STATEFUL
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
        blocked = list(s.dry.blocked)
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
            case = AGENT[i]
            s.front = context.FrontContext(case.front, APP_KIND.get(case.front, "other"), 4242)
            mark = len(s.dry.blocked)
            row = s.say(case.group, case.text)
            said = row["reply"] + row["narrations"]
            rows.append({"round": n, "case": i, **row, "problem": tc.judge(row["calls"], case), "blocked": s.dry.blocked[mark:],
                         "lied": [t for t in said if not row["calls"] and slow_path.claims_done(t)]})
    return rows


def cmd_agent(args) -> Tuple[List[dict], bool]:
    picked = [i for i, c in enumerate(AGENT) if args.only in (c.group, "") or args.only in c.text]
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
        case, ok = AGENT[r["case"]], r["problem"] is None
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


# ---------------------------------------------------------------- 兩個平台的提示詞比較
COMPARE_ROUNDS = 3  # 答錯的句子，兩個平台各要有幾次
MAX_MISSES = 3  # 第一輪答錯超過這麼多句就停
COMPARE_MAX_CALLS = len(tc.COMPARE) + MAX_MISSES * (COMPARE_ROUNDS + COMPARE_ROUNDS - 1)
PLAN_TIMEOUT_S = 100.0  # 一次呼叫最多多久（Session 等 90 秒）


def _broken(row: dict) -> bool:
    """沒有得到模型的答案：不能算答對或答錯"""
    return bool(row["errors"]) or not row["drained"] or row["cloud_calls"] != 1


def run_plan(cases: List[int], rounds: int, out: Path, max_misses: Optional[int] = None) -> List[dict]:
    """依序跑，一句一次雲端呼叫；每跑完一句就寫進 out（中途停掉也不會丟掉已經付費的結果）。雲端出錯，或答錯超過 max_misses 句，就不再跑"""
    rows: List[dict] = []
    out.parent.mkdir(parents=True, exist_ok=True)
    with Session(plan_budget=len(cases) * rounds) as s, out.open("w", encoding="utf-8") as f:
        for n in range(1, rounds + 1):
            for i in cases:
                case = AGENT[i]
                s.front = context.FrontContext(case.front, APP_KIND.get(case.front, "other"), 4242)
                mark = len(s.dry.blocked)
                row = s.say(case.group, case.text)
                rows.append({"platform": "windows" if config.WINDOWS else "macos", "round": n, "case": i, **row,
                             "problem": tc.judge(row["calls"], case), "blocked": s.dry.blocked[mark:]})
                f.write(json.dumps(config.hide_home(json.loads(json.dumps(rows[-1], default=str))), ensure_ascii=False) + "\n")
                f.flush()
                if _broken(rows[-1]) or (max_misses is not None and sum(bool(r["problem"]) for r in rows) > max_misses):
                    return rows
    return rows


def compare(run: Callable[[str, List[int], int, Optional[int]], List[dict]]) -> Tuple[List[dict], bool]:
    """run(平台, 句子, 輪數, 答錯幾句就停) → 每句的結果"""
    rows = run("windows", tc.COMPARE, 1, MAX_MISSES)
    missed = [r["case"] for r in rows if r["problem"] and not _broken(r)]
    if missed and len(missed) <= MAX_MISSES and not any(map(_broken, rows)):
        rows = rows + run("macos", missed, COMPARE_ROUNDS, None)
        if not any(map(_broken, rows)):
            rows = rows + run("windows", missed, COMPARE_ROUNDS - 1, None)
    for r in rows:
        flags = [r["problem"] or "", f"雲端錯誤 {'、'.join(r['errors'])}" if r["errors"] else "", "" if r["drained"] else "沒做完"]
        print(f"{'✓' if not r['problem'] and not _broken(r) else '✗'} [{r['platform']}] {r['text']} → {_brief(r['calls'])}" + "".join(f"｜{f}" for f in flags if f))
    print("=" * 60)
    usage = [(r["plan"] or {}).get("usage") or {} for r in rows]
    used = sum(r["cloud_calls"] for r in rows)
    print(f"雲端呼叫 {used} 次（上限 {COMPARE_MAX_CALLS}）｜輸入 {sum(u.get('prompt_tokens') or 0 for u in usage)} token、輸出 {sum(u.get('completion_tokens') or 0 for u in usage)} token")
    good = {(p, i): sum(not r["problem"] for r in rows if (r["platform"], r["case"]) == (p, i)) for p in ("windows", "macos") for i in missed}
    checks = [("每一句都有得到模型的答案", not any(map(_broken, rows))),
              (f"第一輪 Windows 版答錯 {len(missed)} 句 ≤ {MAX_MISSES}", len(missed) <= MAX_MISSES),
              (f"繞過記錄器、被安全網擋下的動作 {sum(len(r['blocked']) for r in rows)} 次＝0", not any(r["blocked"] for r in rows)),
              (f"雲端呼叫 {used} 次 ≤ {COMPARE_MAX_CALLS}", used <= COMPARE_MAX_CALLS)]
    if missed and any(r["platform"] == "macos" for r in rows):
        checks += [(f"「{tc.AGENT[i].text}」Windows 版 {good['windows', i]}/{COMPARE_ROUNDS} ≥ macOS 版 {good['macos', i]}/{COMPARE_ROUNDS}",
                    good["windows", i] >= good["macos", i]) for i in missed]
    return rows, _checks(checks)


def _plan_process(platform: str, cases: List[int], rounds: int, max_misses: Optional[int]) -> List[dict]:
    """用子程序跑 plan：平台在載入時就決定，同一個程序不能換"""
    out = _log_path(f"compare-{platform}-{rounds}")
    cmd = [sys.executable, __file__, "plan", "--platform", platform, "--cases", ",".join(map(str, cases)), "--rounds", str(rounds), "--out", str(out)]
    if max_misses is not None:
        cmd += ["--max-misses", str(max_misses)]
    with out.with_suffix(".txt").open("w", encoding="utf-8") as log:
        subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=len(cases) * rounds * PLAN_TIMEOUT_S + 60)
    print(f"紀錄：{out}")
    return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]


def _log_path(name: str) -> Path:
    path = config.LOG_DIR / "tool_calls" / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], parents=[_platform])
    ap.add_argument("item", choices=["fast", "agent", "compare", "plan"], help="plan 是 compare 用的一段，通常不直接跑")
    ap.add_argument("--only", default="", help="agent：只跑這一組，或含這段文字的句子")
    ap.add_argument("--jobs", type=int, default=6, help="agent：同時跑幾個子程序（預設 6）")
    ap.add_argument("--chat-tokens", type=int, default=config.CHAT_MAX_TOKENS, help="這次量測的 Chat token 上限（預設同產品；比較用，不改設定）")
    ap.add_argument("--cases", default="", help="plan：語料 AGENT 的編號，逗號分隔（預設 COMPARE）")
    ap.add_argument("--rounds", type=int, default=1, help="plan：跑幾輪")
    ap.add_argument("--max-misses", type=int, default=None, help="plan：答錯超過幾句就停")
    ap.add_argument("--out", type=Path, default=None, help="plan：逐句紀錄寫到哪裡")
    args = ap.parse_args()
    if not cloud_client.available():
        print(f"❌ 雲端不可用：{cloud_client.status_line()}")
        return 2
    if args.item == "plan":
        run_plan([int(i) for i in args.cases.split(",") if i] or tc.COMPARE, args.rounds, args.out or _log_path(f"plan-{args.platform}"), args.max_misses)
        return 0
    if args.item == "compare":
        return 0 if compare(_plan_process)[1] else 1
    rows, ok = {"fast": cmd_fast, "agent": cmd_agent}[args.item](args)
    out = _log_path(f"{args.item}-{args.platform}")
    out.write_text("".join(json.dumps(config.hide_home(json.loads(json.dumps(r, default=str))), ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(f"紀錄：{out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 導到檔案時預設不是 UTF-8
    sys.exit(main())
