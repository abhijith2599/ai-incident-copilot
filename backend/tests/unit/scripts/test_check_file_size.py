from pathlib import Path

import pytest

from scripts.check_file_size import DEFAULT_ROOTS, MAX_FILE_LINES, MAX_FUNCTION_LINES, find_violations, main


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def function_source(body_lines: int) -> str:
    body = "".join(f"    x{i} = {i}\n" for i in range(body_lines))
    return f"def f() -> None:\n{body}"


def test_file_at_limit_passes(tmp_path: Path) -> None:
    path = write(tmp_path, "ok.py", "x = 1\n" * MAX_FILE_LINES)
    assert find_violations([path]) == []


def test_file_over_limit_is_reported(tmp_path: Path) -> None:
    path = write(tmp_path, "big.py", "x = 1\n" * (MAX_FILE_LINES + 1))
    violations = find_violations([path])
    assert len(violations) == 1
    assert "big.py" in violations[0]
    assert str(MAX_FILE_LINES + 1) in violations[0]


def test_function_at_limit_passes(tmp_path: Path) -> None:
    path = write(tmp_path, "fn.py", function_source(MAX_FUNCTION_LINES - 1))
    assert find_violations([path]) == []


def test_long_function_is_reported_with_name_and_line(tmp_path: Path) -> None:
    path = write(tmp_path, "fn.py", "import os\n\n" + function_source(MAX_FUNCTION_LINES))
    violations = find_violations([path])
    assert len(violations) == 1
    assert "fn.py:3" in violations[0]
    assert "f()" in violations[0]


def test_async_and_nested_methods_are_checked(tmp_path: Path) -> None:
    body = "".join(f"        y{i} = {i}\n" for i in range(MAX_FUNCTION_LINES))
    source = f"class C:\n    async def run(self) -> None:\n{body}"
    path = write(tmp_path, "cls.py", source)
    assert any("run()" in v for v in find_violations([path]))


def test_non_python_files_are_ignored(tmp_path: Path) -> None:
    path = write(tmp_path, "notes.md", "line\n" * (MAX_FILE_LINES + 50))
    assert find_violations([path]) == []


def test_main_checks_backend_from_any_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    assert all(root.is_dir() for root in DEFAULT_ROOTS)
    assert main([]) == 0


def test_main_fails_on_missing_path(tmp_path: Path) -> None:
    assert main([str(tmp_path / "nope")]) == 1


def test_main_fails_when_nothing_was_checked(tmp_path: Path) -> None:
    write(tmp_path, "notes.md", "text\n")
    assert main([str(tmp_path)]) == 1
