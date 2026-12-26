"""Fail when a snapshot reveals the injected fault or the ground truth.

Usage: python scripts/check_snapshot_leakage.py [--ground-truth FILE] [PATH ...]
A PATH is one snapshot or a directory of snapshots. With none it checks tests/fixtures/snapshots, the recorded
ones below it and the configured snapshot directory. `--ground-truth` also searches every file for that
incident's hidden values; it is for the scorer's side only.
Exit code 1 on findings or when nothing was checked.
"""

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from copilot.core.config import BACKEND_ROOT, get_settings
from copilot.engine.telemetry.snapshot.format import MANIFEST_NAME
from copilot.engine.telemetry.snapshot.leakage import find_snapshot_leaks

FIXTURES_DIR = BACKEND_ROOT / "tests" / "fixtures" / "snapshots"
RECORDED_DIR = FIXTURES_DIR / "recorded"
# Service names are observable in telemetry, so `root_cause_service` and action arguments are not searched.
HIDDEN_FIELDS = ("fault_id", "root_cause", "expected_action")
MIN_VALUE_CHARS = 4


def hidden_values(ground_truth: Path) -> list[str]:
    """Return the case-folded values a snapshot must not contain.

    Raises:
        ValueError: the file yields nothing to search for, so the scan would prove nothing.
    """
    record = json.loads(ground_truth.read_text(encoding="utf-8"))
    values = []
    for field in HIDDEN_FIELDS:
        value = record.get(field)
        if isinstance(value, dict):
            value = value.get("type")
        if isinstance(value, str) and len(value) >= MIN_VALUE_CHARS:
            values.append(value.casefold())
    if not values:
        raise ValueError(f"{ground_truth.name} holds no searchable value")
    return values


def _strings(node: Any) -> Iterator[str]:  # parsed JSON and Arrow rows are untyped by nature
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(key)
            yield from _strings(value)
    elif isinstance(node, list | tuple):
        for item in node:
            yield from _strings(item)


def _file_strings(path: Path) -> Iterator[str]:
    if path.suffix != ".parquet":
        yield path.read_text(encoding="utf-8", errors="replace")
        return
    table = pq.read_table(path)
    yield from table.schema.names
    for batch in table.to_batches():
        yield from _strings(batch.to_pylist())


def find_ground_truth_values(snapshot_dir: Path, ground_truth: Path) -> list[str]:
    """Return `"<file>: <reason>"` for every file holding a hidden value of the incident."""
    values = hidden_values(ground_truth)
    findings = []
    for path in sorted(p for p in snapshot_dir.rglob("*") if p.is_file()):
        name = path.relative_to(snapshot_dir).as_posix()
        try:
            found = {value for text in _file_strings(path) for value in values if value in text.casefold()}
        except (OSError, pa.ArrowException):
            findings.append(f"{name}: unreadable")
            continue
        findings.extend(f"{name}: contains ground-truth value {value!r}" for value in sorted(found))
    return findings


def snapshot_dirs(root: Path) -> list[Path]:
    """Return `root` itself when it is a snapshot, else the snapshot directories inside it."""
    if (root / MANIFEST_NAME).is_file():
        return [root]
    children = (child for child in root.iterdir() if child.is_dir() and child.name != "__pycache__")
    return sorted(child for child in children if child != RECORDED_DIR)


def default_roots() -> list[Path]:
    """Return the committed fixtures and, when present, the configured snapshot directory."""
    configured = get_settings().snapshot_dir
    return [FIXTURES_DIR, *(root for root in (RECORDED_DIR, configured) if root.is_dir())]


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Scan snapshots for ground-truth leaks.")
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--ground-truth", type=Path)
    return parser.parse_args(argv)


def _scan(snapshot: Path, ground_truth: Path | None) -> list[str]:
    findings = find_snapshot_leaks(snapshot)
    if ground_truth:
        findings += find_ground_truth_values(snapshot, ground_truth)
    return [f"{snapshot}: {finding}" for finding in findings]


def main(argv: list[str]) -> int:
    """Run the check from the command line; return the process exit code."""
    args = _parse(argv)
    roots: list[Path] = args.paths or default_roots()
    missing = [root for root in roots if not root.is_dir()]
    if missing:
        print(f"not a directory: {', '.join(map(str, missing))}")
        return 1
    snapshots = [snapshot for root in roots for snapshot in snapshot_dirs(root)]
    if not snapshots:
        print("no snapshots found; nothing was checked")
        return 1
    try:
        findings = [line for snapshot in snapshots for line in _scan(snapshot, args.ground_truth)]
    except (OSError, ValueError) as exc:
        print(f"cannot use ground truth: {exc}")
        return 1
    for finding in findings:
        print(f"snapshot leak: {finding}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
