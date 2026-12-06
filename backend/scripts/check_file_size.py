"""Fail when a Python file or function is longer than the coding standard allows.

Usage: python scripts/check_file_size.py [PATH ...]
Directories are searched recursively. Exit code 1 if any limit is exceeded.
"""

import ast
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

MAX_FILE_LINES = 300
MAX_FUNCTION_LINES = 40
SKIPPED_DIRS = frozenset({".venv", "__pycache__", "migrations", "node_modules", ".git"})
DEFAULT_ROOTS = ("src", "scripts", "tests")


def iter_python_files(paths: Iterable[Path]) -> Iterator[Path]:
    for path in paths:
        if path.is_dir():
            for child in sorted(path.rglob("*.py")):
                if not SKIPPED_DIRS.intersection(child.parts):
                    yield child
        elif path.suffix == ".py":
            yield path


def file_violation(path: Path, source: str) -> str | None:
    line_count = len(source.splitlines())
    if line_count <= MAX_FILE_LINES:
        return None
    return f"{path}: {line_count} lines (max {MAX_FILE_LINES}); split it by use case"


def function_violations(path: Path, source: str) -> list[str]:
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
    violations: list[str] = []
    for path in iter_python_files(paths):
        source = path.read_text(encoding="utf-8")
        whole_file = file_violation(path, source)
        if whole_file:
            violations.append(whole_file)
        violations.extend(function_violations(path, source))
    return violations


def main(argv: list[str]) -> int:
    paths = [Path(arg) for arg in argv] or [Path(root) for root in DEFAULT_ROOTS]
    violations = find_violations(paths)
    for violation in violations:
        print(violation)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
