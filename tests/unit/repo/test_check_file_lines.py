"""scripts/check_file_lines.py 的資料夾檔數上限（ADR 0041）：用假的 git ls-files 清單驗證正例、反例與排除清單"""
import importlib.util

from mac_ai import config

_spec = importlib.util.spec_from_file_location("check_file_lines", config.ROOT / "scripts" / "check_file_lines.py")
cfl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cfl)


def _files(folder: str, n: int, ext: str = ".py") -> list:
    return [f"{folder}/m{i}{ext}" for i in range(n)]


def test_limit_is_nine_and_tenth_file_fails():
    assert cfl.MAX_FILES_PER_DIR == 9
    assert cfl.crowded_dirs(_files("pkg", 9)) == []
    assert cfl.crowded_dirs(_files("pkg", 10)) == [("pkg", 10)]


def test_counts_every_code_extension_and_ignores_other_files():
    mixed = ["pkg/a.py", "pkg/b.js", "pkg/c.mjs", "pkg/d.cjs", "pkg/e.ts", *_files("pkg", 5, ".js")[:4], "pkg/f.py"]
    assert cfl.crowded_dirs(mixed) == [("pkg", 10)]
    assert cfl.crowded_dirs(_files("pkg", 9) + ["pkg/README.md", "pkg/data.json", "pkg/x.html"]) == []


def test_subfolders_are_counted_separately():
    paths = _files("pkg", 9) + _files("pkg/sub", 9) + _files("pkg/sub/deeper", 9)
    assert cfl.crowded_dirs(paths) == []
    assert cfl.crowded_dirs(paths + ["pkg/sub/one_more.py"]) == [("pkg/sub", 10)]


def test_init_and_conftest_do_not_count():
    assert cfl.crowded_dirs(_files("tests/unit", 9) + ["tests/unit/__init__.py", "tests/unit/conftest.py"]) == []


def test_skipped_locations_do_not_count():
    assert cfl.crowded_dirs(_files("mac_ai/db/migrations/versions", 30)) == []
    assert cfl.crowded_dirs(_files("archive", 30) + _files("macos-stt/x", 30) + _files("desktop/vendor", 30)) == []
    assert cfl.crowded_dirs(_files("mac_ai/db/migrations", 10)) == [("mac_ai/db/migrations", 10)]  # 只排除 versions/ 本身


def test_repo_root_and_sorting():
    paths = _files("b", 10) + [f"r{i}.py" for i in range(10)] + _files("a", 11)
    assert cfl.crowded_dirs(paths) == [(".", 10), ("a", 11), ("b", 10)]
