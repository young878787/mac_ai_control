"""前景 Chat 與旁白提示詞的真實雲端量測（計畫 docs/plans/active/v1_0_chat_agent.md §10.3 R2）。
reply 場景 12 句 × 3 組心情（36 次）＋12 個場景各 3 次（36 次）＋G1 只聊天 10 句各 3 次（30 次），共 102 次；用 CHAT_SYSTEM_PROMPT＋companion.build_user_message，
參數與產品相同（CHAT_MAX_TOKENS、CHAT_SAMPLING、不帶工具、關快取）。只呼叫雲端、不執行任何工具、不動 Mac，會產生費用。

    python bench/chat_prompt.py                 # 全部 102 次
    python bench/chat_prompt.py --only scenes   # 只跑 12 個場景（36 次）
    python bench/chat_prompt.py --only g1       # 只跑 G1 只聊天（30 次，計畫 docs/plans/active/2026-12-11-v1-live-fixes.md §4.2）

通過標準：全部 HTTP 200、finish_reason＝stop、非空、沒有殘留簡體；reply_check／opening／progress／slow／failure／unmet 沒有 claims_done。
G1 組：否定、敘述句被守門擋下、什麼都沒做，user 訊息附 companion.G1_NOTE（同產品）；有沒有說成做好或正在做由人逐則判定，
claims_done 只記錄（產品會換固定句），不算 FAIL。
印出全部回覆與 length 比例；回覆有不有趣不是通過條件，由人看。不寫任何檔案（回覆只印在終端機）。
"""
import argparse
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mac_ai import config  # noqa: E402
from mac_ai.router import slow_path  # noqa: E402
from mac_ai.router.chat import companion  # noqa: E402
from mac_ai.router.llm import cloud_client  # noqa: E402
from mac_ai.router.text import hant  # noqa: E402

REPEAT = 3
CLAIM_CHECKED = ("reply_check", "opening", "progress", "slow", "failure", "unmet")  # 這些場景不能說成已經做好
MOODS: Dict[str, Dict[str, float]] = {
    "中性": dict(config.COMPANION_MOOD),
    "開心": {**config.COMPANION_MOOD, "pleased": 0.7},
    "受傷": {**config.COMPANION_MOOD, "sad_or_hurt": 0.6, "wants_continue_interaction": 0.3},
}
REPLIES = [
    "今天好累喔", "你好可愛", "我考試考砸了", "晚餐要吃什麼好", "你是不是在偷懶", "我好想睡覺",
    "外面在下雨耶", "你喜歡什麼動畫", "謝謝你喔，你好棒", "我被老闆罵了", "週末要不要出去玩", "你今天心情怎樣",
]
# G1 只聊天：像指令的否定句與敘述句（intent_guard 都是 no_action、Fast Path 都不命中）
G1_SENTENCES = [
    "不要關閉視窗", "不要把音樂關掉", "先別鎖螢幕", "不要開 Safari", "別把音量調大",
    "昨天把音量調到50", "我剛剛自己開了 Safari", "我已經關掉小算盤了", "不用幫我查天氣", "先不要調暗螢幕",
]
# 每個場景的範例：build_user_message 的參數（事實句照產品格式：agent.describe 的白話）
SCENE_ARGS: Dict[str, dict] = {
    "reply": {"utterance": "好無聊喔"},
    "reply_check": {"utterance": "好無聊喔，整理一下我的心情好了", "fact": ""},
    "opening": {"utterance": "那幫我弄一個適合讀書的環境"},
    "status": {"utterance": "好了沒", "board": [{"task_id": 1, "intent": "那幫我弄一個適合讀書的環境", "state": "running",
                                                  "step": (1, 3), "elapsed_s": 6.0}]},
    "cancelled": {"utterance": "算了", "fact": "在巴哈姆特站內搜尋了鏈鋸人"},
    "progress": {"fact": "沒能對目前的視窗做「關閉視窗」"},
    "slow": {"n": 12},
    "result": {"fact": "把音量調到 30；把螢幕調暗了；打開了 Music"},
    "failure": {"fact": "沒能對目前的視窗做「關閉視窗」"},
    "empty": {"utterance": "幫我看看今天適合做什麼"},
    "unmet": {"utterance": "好無聊喔，整理一下我的心情好了"},
    "merged": {"items": "「幫我看看這季有什麼新番」做好了：打開了網頁搜尋；「這個視窗我看完了，幫我善後一下」沒成：沒能對目前的視窗做「關閉視窗」"},
}


def ask(user: str) -> Tuple[dict, str]:
    meta: dict = {}
    text = ""
    try:
        message = cloud_client.chat([{"role": "system", "content": cloud_client.CHAT_SYSTEM_PROMPT}, {"role": "user", "content": user}],
                                    max_tokens=config.CHAT_MAX_TOKENS, sampling=config.CHAT_SAMPLING, no_cache=True, meta=meta)
        text = (message.get("content") or "").strip()
    except cloud_client.CloudError as e:
        meta.setdefault("error", str(e))
    return meta, text


def problems_of(scene: str, meta: dict, text: str) -> List[str]:
    out = []
    if meta.get("status") != "ok":
        out.append(f"HTTP／連線：{meta.get('status') or meta.get('error')}")
    if meta.get("finish_reason") != "stop":
        out.append(f"finish_reason={meta.get('finish_reason')}")
    if not text:
        out.append("空字串")
    if text and hant.residual_simplified(text):
        out.append(f"殘留簡體：{hant.residual_simplified(text)}")
    if scene in CLAIM_CHECKED and slow_path.claims_done(text):
        out.append("claims_done（說成已經做好）")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--only", choices=["replies", "scenes", "g1"], help="只跑一組")
    args = ap.parse_args()
    if not cloud_client.available():
        print(f"❌ 雲端不可用：{cloud_client.status_line()}")
        return 2
    print(f"模式：{cloud_client.status_line()}\n")
    jobs: List[Tuple[str, str, str]] = []  # (標籤, 場景, user 訊息)
    if args.only in (None, "replies"):
        for mood_name, mood in MOODS.items():
            for text in REPLIES:
                jobs.append((f"reply｜{mood_name}｜{text}", "reply", companion.build_user_message("reply", utterance=text, mood=mood)))
    if args.only in (None, "scenes"):
        for scene, kw in SCENE_ARGS.items():
            user = companion.build_user_message(scene, mood=config.COMPANION_MOOD, **kw)
            jobs += [(f"{scene}｜第 {i} 次", scene, user) for i in range(1, REPEAT + 1)]
    if args.only in (None, "g1"):
        for text in G1_SENTENCES:
            user = companion.build_user_message("reply", utterance=text, note=companion.G1_NOTE, mood=config.COMPANION_MOOD)
            jobs += [(f"G1｜{text}｜第 {i} 次", "g1", user) for i in range(1, REPEAT + 1)]
    failed = lengths = claimed = 0
    for label, scene, user in jobs:
        cloud_client.reset()  # 每次獨立：前一次的熔斷不連帶影響
        meta, text = ask(user)
        bad = problems_of(scene, meta, text)
        failed += bool(bad)
        lengths += meta.get("finish_reason") == "length"
        print(f"{'PASS' if not bad else 'FAIL'}｜{label}｜{meta.get('total_ms', 0):.0f} ms｜{text or '（空）'}")
        for p in bad:
            print(f"    ✗ {p}")
        if scene == "g1" and text and slow_path.claims_done(text):
            claimed += 1
            print("    ⚠️ claims_done 命中（產品會換固定句）")
    print("=" * 60)
    print(f"共 {len(jobs)} 次｜FAIL {failed}｜length {lengths}（{lengths / max(len(jobs), 1):.0%}）｜G1 claims_done 命中 {claimed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
