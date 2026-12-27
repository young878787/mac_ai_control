"""由 vocab/lexicon.json 產生 STT contextualStrings 詞表（每個平台一份）與 Jieba 自訂詞典。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent
LEXICON = ROOT / "vocab" / "lexicon.json"


def _text(entry) -> str:
    """misheard 可以是字串（舊格式）或 {"text", "source"}"""
    return entry["text"] if isinstance(entry, dict) else entry


def _hints(lex: dict, apps: list) -> list:
    hints = []
    for app in apps:
        hints += [app["name"], *app["aliases"]]
    for project in lex.get("projects", []):
        hints += [project["name"], *project.get("aliases", [])]
    hints += lex.get("terms", [])
    hints += lex.get("wake_words", {}).get("names", [])
    return list(dict.fromkeys(h.strip() for h in hints if h.strip()))


def build(lexicon_path: Path = LEXICON, out_dir: Path = LEXICON.parent) -> None:
    lex = json.loads(lexicon_path.read_text(encoding="utf-8"))

    # STT 提示詞：App 與專案的標準名稱 + 別名 + 指令詞（不含 misheard／s2t，避免強化錯誤寫法）
    apps = {name: [a for a in lex["apps"] if name in a.get("platforms", ("macos", "windows"))] for name in ("macos", "windows")}
    (out_dir / "stt_hints_windows.txt").write_text("\n".join(_hints(lex, apps["windows"])) + "\n", encoding="utf-8")
    hints = _hints(lex, apps["macos"])
    (out_dir / "stt_hints.txt").write_text("\n".join(hints) + "\n", encoding="utf-8")

    # Jieba userdict：每行「詞 詞頻 詞性」，含空白的詞無法表示，略過
    words = list(hints)
    for app in apps["macos"]:
        words += [_text(m) for m in app.get("misheard", [])]
    words = [w for w in dict.fromkeys(words) if not any(c.isspace() for c in w)]
    lines = [f"{w} 100000 n" for w in words]
    (out_dir / "userdict.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 導到檔案時預設不是 UTF-8
    build()
    print("已產生 vocab/stt_hints.txt、vocab/stt_hints_windows.txt、vocab/userdict.txt")
