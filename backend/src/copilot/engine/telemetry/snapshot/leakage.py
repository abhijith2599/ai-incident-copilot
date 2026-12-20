"""Guard: a snapshot must never reveal the injected fault, the root cause or the ground-truth file.

Scorer-side checks that need the ground-truth values live in `scripts/check_snapshot_leakage.py`.
"""

import json
import re
from pathlib import Path
from typing import Any, Final

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from copilot.engine.telemetry.limits import INCIDENT_ID_PATTERN
from copilot.engine.telemetry.snapshot.format import MANIFEST_NAME, SOURCE_FILES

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
ALLOWED_FILES: Final = frozenset({MANIFEST_NAME, *SOURCE_FILES.values()})
_ID_RE = re.compile(INCIDENT_ID_PATTERN)
_TMP_SUFFIX = ".tmp"
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_READ_ERRORS = (OSError, ValueError, pa.ArrowException, duckdb.Error)
_MARK_SQL: Final = {
    col: f'SELECT count(*) FROM read_parquet(?) WHERE contains(lower("{col}"), ?)'  # noqa: S608  # fixed column names
    for col in ("message", "attributes", "labels")
}
_JSON_COLUMNS: Final = ("attributes", "labels")
_DISTINCT_SQL: Final = {
    col: f'SELECT DISTINCT "{col}" FROM read_parquet(?) WHERE "{col}" IS NOT NULL'  # noqa: S608  # fixed names
    for col in _JSON_COLUMNS
}


def normalise_key(key: str) -> str:
    """Lower-case snake form of a key, so `rootCause`, `Root-Cause` and `ROOT_CAUSE` compare equal."""
    return _CAMEL_BOUNDARY.sub("_", key).replace("-", "_").lower()


def find_snapshot_leaks(snapshot_dir: Path) -> list[str]:
    """Return `"<file>: <reason>"` for every leak in the snapshot directory (empty when clean)."""
    findings = _check_directory(snapshot_dir)
    for path in sorted(snapshot_dir.rglob("*")):
        name = path.relative_to(snapshot_dir).as_posix()
        findings.extend(_check_path(path, name))
    return findings


def _check_directory(snapshot_dir: Path) -> list[str]:
    findings = []
    if snapshot_dir.is_symlink():
        findings.append(f"{snapshot_dir.name}: snapshot directory is a symlink")
    name = snapshot_dir.name
    base = name.split(".", 1)[0] if name.endswith(_TMP_SUFFIX) else name
    if not _ID_RE.match(base):
        findings.append(f"{name}: directory name is not an opaque incident id")
    return findings


def _check_path(path: Path, name: str) -> list[str]:
    if path.is_symlink():
        return [f"{name}: symlink"]
    if GROUND_TRUTH_MARK in name.lower():
        return [f"{name}: path mentions {GROUND_TRUTH_MARK}"]
    if name not in ALLOWED_FILES:
        return [f"{name}: unexpected file"]
    if path.suffix == ".json":
        return _check_json(path, name)
    if path.suffix == ".parquet":
        return _check_parquet(path, name)
    return []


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
            if normalise_key(str(key)) in FORBIDDEN_KEYS:
                reasons.append(f"forbidden key {key}")
            reasons.extend(_walk(value))
    elif isinstance(node, list):
        for item in node:
            reasons.extend(_walk(item))
    elif isinstance(node, str) and GROUND_TRUTH_MARK in node.lower():
        reasons.append(f"mentions {GROUND_TRUTH_MARK}")
    return reasons


def _check_parquet(path: Path, name: str) -> list[str]:
    try:
        schema = pq.read_schema(path)
        findings = [f"{name}: forbidden column {field}" for field in _field_paths(schema)]
        return findings + _check_parquet_values(path, name, set(schema.names))
    except _READ_ERRORS as exc:
        return [f"{name}: unreadable parquet ({exc.__class__.__name__})"]


def _field_paths(schema: pa.Schema) -> list[str]:
    """Dotted paths of every column or nested struct field whose name is forbidden."""
    hits: list[str] = []
    for field in schema:
        _collect(field.name, field.type, hits)
    return hits


def _collect(path: str, dtype: pa.DataType, hits: list[str]) -> None:
    if normalise_key(path.rsplit(".", 1)[-1]) in FORBIDDEN_KEYS:
        hits.append(path)
    if pa.types.is_struct(dtype):
        for index in range(dtype.num_fields):
            child = dtype.field(index)
            _collect(f"{path}.{child.name}", child.type, hits)
    elif pa.types.is_list(dtype) or pa.types.is_large_list(dtype):
        _collect(path, dtype.value_type, hits)


def _check_parquet_values(path: Path, name: str, columns: set[str]) -> list[str]:
    connection = duckdb.connect(":memory:")
    try:
        findings = [
            f"{name}: {col} mentions {GROUND_TRUTH_MARK}"
            for col, sql in _MARK_SQL.items()
            if col in columns and connection.execute(sql, [str(path), GROUND_TRUTH_MARK]).fetchone()[0]  # type: ignore[index]  # count(*) always returns a row
        ]
        for col in _JSON_COLUMNS:
            if col in columns:
                values = connection.execute(_DISTINCT_SQL[col], [str(path)]).fetchall()
                findings.extend(f"{name}: {col} {reason}" for reason in _json_reasons(values))
        return findings
    finally:
        connection.close()


def _json_reasons(values: list[tuple[Any, ...]]) -> list[str]:
    reasons: set[str] = set()
    for (text,) in values:
        try:
            reasons.update(_walk(json.loads(text)))
        except (TypeError, ValueError):
            reasons.add("holds invalid json")
    return sorted(reasons)
