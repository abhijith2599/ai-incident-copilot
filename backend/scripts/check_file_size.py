"""Fail when a Python file or function is longer than the coding standard allows.

Usage: python scripts/check_file_size.py [PATH ...]
With no paths it checks backend/src, backend/scripts and backend/tests, from any working directory.
Directories are searched recursively. Exit code 1 if a limit is exceeded, a path is missing, or no file
was checked.

A function's length runs from its `def` line to its last line. Decorators are excluded; docstrings,
comments and nested functions count (a nested function also counts on its own).
"""

import ast
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

MAX_FILE_LINES = 300
MAX_FUNCTION_LINES = 40
SKIPPED_DIRS = frozenset({".venv", "__pycache__", "migrations", "node_modules", ".git"})
BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOTS = tuple(BACKEND_ROOT / name for name in ("src", "scripts", "tests"))


def iter_python_files(paths: Iterable[Path]) -> Iterator[Path]:
    """Yield the .py files in the given files and directories, skipping virtualenvs, caches and migrations."""
    for path in paths:
        if path.is_dir():
            for child in sorted(path.rglob("*.py")):
                if not SKIPPED_DIRS.intersection(child.parts):
                    yield child
        elif path.suffix == ".py":
            yield path


def file_violation(path: Path, source: str) -> str | None:
    """Return a message if the file is over the line limit, else None."""
    line_count = len(source.splitlines())
    if line_count <= MAX_FILE_LINES:
        return None
    return f"{path}: {line_count} lines (max {MAX_FILE_LINES}); split it by use case"


def function_violations(path: Path, source: str) -> list[str]:
    """Return a message for every function or method over the line limit."""
    violations = []
    for node in ast.walk(ast.parse(source, filename=str(path))):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        length = (node.end_lineno or node.lineno) - node.lineno + 1
        if length > MAX_FUNCTION_LINES:
            violations.append(
                f"{path}:{node.lineno}: {node.name}() is {length} lines (max {MAX_FUNCTION_LINES})"
            )
    return violations


def find_violations(paths: Iterable[Path]) -> list[str]:
    """Return every size violation in the given files and directories."""
    violations: list[str] = []
    for path in iter_python_files(paths):
        source = path.read_text(encoding="utf-8")
        whole_file = file_violation(path, source)
        if whole_file:
            violations.append(whole_file)
        violations.extend(function_violations(path, source))
    return violations


def main(argv: list[str]) -> int:
    """Run the check from the command line; return the process exit code."""
    paths = [Path(arg) for arg in argv] or list(DEFAULT_ROOTS)
    missing = [path for path in paths if not path.exists()]
    if missing:
        print(f"path not found: {', '.join(map(str, missing))}")
        return 1
    if not any(iter_python_files(paths)):
        print("no Python files found; nothing was checked")
        return 1
    violations = find_violations(paths)
    for violation in violations:
        print(violation)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
