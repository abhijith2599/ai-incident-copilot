import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from copilot.engine.telemetry.snapshot.leakage import find_snapshot_leaks
from tests.unit.engine.telemetry.snapshot.conftest import FIXTURE_DIR


def _edit_json(path: Path, mutate: Callable[[Any], object]) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_fixture_snapshot_is_clean() -> None:
    assert find_snapshot_leaks(FIXTURE_DIR) == []


def test_flags_forbidden_manifest_key(fixture_copy: Path) -> None:
    _edit_json(fixture_copy / "manifest.json", lambda d: d.update(root_cause_service="payments"))
    assert find_snapshot_leaks(fixture_copy) == ["manifest.json: forbidden key root_cause_service"]


def test_flags_forbidden_alert_label(fixture_copy: Path) -> None:
    _edit_json(fixture_copy / "alerts.json", lambda d: d[0]["labels"].update(fault="latency"))
    assert find_snapshot_leaks(fixture_copy) == ["alerts.json: forbidden key fault"]


def test_flags_ground_truth_string(fixture_copy: Path) -> None:
    _edit_json(fixture_copy / "deploys.json", lambda d: d[0].update(message="see evals/ground_truth/x"))
    assert find_snapshot_leaks(fixture_copy) == ["deploys.json: mentions ground_truth"]


def test_flags_non_opaque_directory_name(fixture_copy: Path) -> None:
    renamed = fixture_copy.rename(fixture_copy.parent / "inc-payments-bad-deploy")
    assert find_snapshot_leaks(renamed) == [
        "inc-payments-bad-deploy: directory name is not an opaque incident id"
    ]


def test_flags_symlink(fixture_copy: Path) -> None:
    link = fixture_copy / "link.json"
    try:
        link.symlink_to(fixture_copy / "alerts.json")
    except OSError:
        pytest.skip("symlinks need extra rights on this OS")
    assert "link.json: symlink" in find_snapshot_leaks(fixture_copy)


@pytest.mark.parametrize("key", ["rootCause", "Root-Cause", "ROOT_CAUSE", "faultType"])
def test_flags_key_case_variants(fixture_copy: Path, key: str) -> None:
    _edit_json(fixture_copy / "alerts.json", lambda d: d[0]["labels"].update({key: "x"}))
    assert find_snapshot_leaks(fixture_copy) == [f"alerts.json: forbidden key {key}"]


def test_flags_unexpected_file(fixture_copy: Path) -> None:
    (fixture_copy / "notes.txt").write_text("hi", encoding="utf-8")
    assert find_snapshot_leaks(fixture_copy) == ["notes.txt: unexpected file"]


def _rewrite_logs(root: Path, **columns: object) -> None:
    row: dict[str, object] = {"ts": None, "service": "s", "level": "INFO", "message": "m", "trace_id": None}
    row |= {"attributes": "{}"} | columns
    pq.write_table(pa.Table.from_pylist([row]), root / "logs.parquet")


def test_flags_ground_truth_in_parquet_message(fixture_copy: Path) -> None:
    _rewrite_logs(fixture_copy, message="see Ground_Truth file")
    assert find_snapshot_leaks(fixture_copy) == ["logs.parquet: message mentions ground_truth"]


def test_flags_forbidden_key_inside_parquet_attributes(fixture_copy: Path) -> None:
    _rewrite_logs(fixture_copy, attributes='{"nested": {"rootCause": "db"}}')
    assert find_snapshot_leaks(fixture_copy) == ["logs.parquet: attributes forbidden key rootCause"]


def test_flags_nested_struct_field_in_parquet(fixture_copy: Path) -> None:
    _rewrite_logs(fixture_copy, meta={"fault": 1})
    assert find_snapshot_leaks(fixture_copy) == ["logs.parquet: forbidden column meta.fault"]


def test_unreadable_parquet_is_a_finding(fixture_copy: Path) -> None:
    (fixture_copy / "logs.parquet").write_bytes(b"not parquet")
    assert find_snapshot_leaks(fixture_copy) == ["logs.parquet: unreadable parquet (ArrowInvalid)"]


def test_flags_symlinked_snapshot_dir(fixture_copy: Path, tmp_path: Path) -> None:
    link = tmp_path / "links" / fixture_copy.name
    link.parent.mkdir()
    try:
        link.symlink_to(fixture_copy, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks need extra rights on this OS")
    assert any("is a symlink" in finding for finding in find_snapshot_leaks(link))
