"""程式檔的兩項上限，版控中的 .py／.js／.mjs／.cjs／.ts（測試檔也算）：
- 單檔超過 MAX_LINES 行即失敗（ADR 0028）。
- 單一資料夾直接底下超過 MAX_FILES_PER_DIR 個程式檔即失敗，逼程式依用途分到子資料夾（ADR 0041）；
  子資料夾不算，`__init__.py`、`conftest.py` 不算，`mac_ai/db/migrations/versions/` 不算。

在 repo 根目錄執行：python3 scripts/check_file_lines.py
"""
import posixpath
import subprocess
import sys
from collections import Counter

MAX_LINES = 800
MAX_FILES_PER_DIR = 9
EXTS = (".py", ".js", ".mjs", ".cjs", ".ts")
SKIP = ("archive/", "macos-stt/", "desktop/vendor/")
DIR_SKIP_NAMES = ("__init__.py", "conftest.py")  # 套件標記與 pytest 設定，不算資料夾裡的程式檔
DIR_SKIP_DIRS = ("mac_ai/db/migrations/versions",)  # Alembic 的 migration 依序累積，不分類


def code_files(paths: list[str]) -> list[str]:
    return [p for p in paths if p.endswith(EXTS) and not p.startswith(SKIP)]


def crowded_dirs(paths: list[str]) -> list[tuple[str, int]]:
    """直接底下的程式檔超過上限的資料夾（依路徑排序）；paths 是 git ls-files 的相對路徑"""
    counts = Counter(posixpath.dirname(p) for p in code_files(paths)
                     if posixpath.basename(p) not in DIR_SKIP_NAMES and posixpath.dirname(p) not in DIR_SKIP_DIRS)
    return sorted((d or ".", n) for d, n in counts.items() if n > MAX_FILES_PER_DIR)


def main() -> int:
    paths = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True, timeout=30).stdout.splitlines()
    long_files = []
    for path in code_files(paths):
        with open(path, encoding="utf-8") as f:
            n = sum(1 for _ in f)
        if n > MAX_LINES:
            long_files.append((path, n))
    for path, n in long_files:
        print(f"❌ {path}: {n} 行 > {MAX_LINES}")
    if long_files:
        print("依職責把程式拆到既有模組；若需要新模組，先向使用者提出計畫（屬於哪一層、名稱、.importlinter 位置），確認後再拆。")
    crowded = crowded_dirs(paths)
    for d, n in crowded:
        print(f"❌ {d}: {n} 個程式檔 > {MAX_FILES_PER_DIR}")
    if crowded:
        print("依用途分到子資料夾；新增 mac_ai/ 子套件要先提計畫（屬於哪一層、名稱、.importlinter 位置），確認後再拆。")
    return 1 if long_files or crowded else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 導到檔案時預設不是 UTF-8
    sys.exit(main())
