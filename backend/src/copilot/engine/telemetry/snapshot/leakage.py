"""Guard: a snapshot must never reveal the injected fault, the root cause or the ground-truth file.

Scorer-side checks that need the ground-truth values live in `scripts/check_snapshot_leakage.py`.
"""

import json
import re
from pathlib import Path
from typing import Any, Final

import pyarrow.parquet as pq

from copilot.engine.telemetry.limits import INCIDENT_ID_PATTERN

FORBIDDEN_KEYS: Final = frozenset(
    {
        "fault_id",
        "variation",
        "root_cause",
        "root_cause_service",
        "symptom_service",
        "expected_action",
        "params",
        "cleared_at",
        "fault",
        "fault_type",
        "inject_time",
        "ground_truth",
        "label",
    }
)
GROUND_TRUTH_MARK: Final = "ground_truth"
_ID_RE = re.compile(INCIDENT_ID_PATTERN)
_TMP_SUFFIX = ".tmp"


def find_snapshot_leaks(snapshot_dir: Path) -> list[str]:
    """Return `"<file>: <reason>"` for every leak in the snapshot directory (empty when clean)."""
    findings = _check_directory(snapshot_dir)
    for path in sorted(snapshot_dir.rglob("*")):
        name = path.relative_to(snapshot_dir).as_posix()
        if path.is_symlink():
            findings.append(f"{name}: symlink")
        elif GROUND_TRUTH_MARK in name:
            findings.append(f"{name}: path mentions {GROUND_TRUTH_MARK}")
        elif path.suffix == ".json":
            findings.extend(_check_json(path, name))
        elif path.suffix == ".parquet":
            findings.extend(_check_parquet(path, name))
    return findings


def _check_directory(snapshot_dir: Path) -> list[str]:
    dir_name = snapshot_dir.name.removesuffix(_TMP_SUFFIX)
    if _ID_RE.match(dir_name):
        return []
    return [f"{snapshot_dir.name}: directory name is not an opaque incident id"]


def _check_json(path: Path, name: str) -> list[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"{name}: unreadable json ({exc.__class__.__name__})"]
    return [f"{name}: {reason}" for reason in _walk(data)]


def _walk(node: Any) -> list[str]:  # parsed JSON is untyped by nature
    reasons: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in FORBIDDEN_KEYS:
                reasons.append(f"forbidden key {key}")
            reasons.extend(_walk(value))
    elif isinstance(node, list):
        for item in node:
            reasons.extend(_walk(item))
    elif isinstance(node, str) and GROUND_TRUTH_MARK in node:
        reasons.append(f"mentions {GROUND_TRUTH_MARK}")
    return reasons


def _check_parquet(path: Path, name: str) -> list[str]:
    columns = pq.read_schema(path).names
    return [f"{name}: forbidden column {column}" for column in columns if column in FORBIDDEN_KEYS]
