"""Tests for the snapshot leakage command."""

import json
import shutil
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scripts.check_snapshot_leakage import FIXTURES_DIR, main

FIXTURE = next(FIXTURES_DIR.glob("inc-*"))


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    return Path(shutil.copytree(FIXTURE, tmp_path / "snapshots" / FIXTURE.name))


def write_ground_truth(tmp_path: Path, **fields: object) -> Path:
    path = tmp_path / "gt.json"
    path.write_text(json.dumps(fields), encoding="utf-8")
    return path


def write_log(snapshot: Path, message: str) -> None:
    row = {"ts": None, "service": "s", "level": "INFO", "message": message, "trace_id": None}
    pq.write_table(pa.Table.from_pylist([row | {"attributes": "{}"}]), snapshot / "logs.parquet")


def test_passes_on_fixtures() -> None:
    assert main([]) == 0


def test_fails_on_leak(snapshot: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (snapshot / "notes.txt").write_text("x", encoding="utf-8")
    assert main([str(snapshot.parent)]) == 1
    assert "snapshot leak:" in capsys.readouterr().out


@pytest.mark.parametrize("field", ["fault_id", "root_cause", "expected_action"])
def test_checks_ground_truth_values(
    snapshot: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], field: str
) -> None:
    write_log(snapshot, "see Secret_Answer here")
    value: object = {"type": "secret_answer"} if field == "expected_action" else "secret_answer"
    truth = write_ground_truth(tmp_path, **{field: value})
    assert main(["--ground-truth", str(truth), str(snapshot)]) == 1
    assert "logs.parquet: contains ground-truth value 'secret_answer'" in capsys.readouterr().out


def test_service_names_are_not_flagged_as_values(snapshot: Path, tmp_path: Path) -> None:
    truth = write_ground_truth(
        tmp_path,
        root_cause_service="payments",
        fault_id="zzz_fault",
        expected_action={"type": "zzz_action", "service": "payments"},
    )
    assert main(["--ground-truth", str(truth), str(snapshot)]) == 0


def test_ground_truth_without_values_fails(snapshot: Path, tmp_path: Path) -> None:
    truth = write_ground_truth(tmp_path, root_cause_service="payments")
    assert main(["--ground-truth", str(truth), str(snapshot)]) == 1


def test_missing_path_fails(tmp_path: Path) -> None:
    assert main([str(tmp_path / "nope")]) == 1


def test_empty_directory_fails(tmp_path: Path) -> None:
    assert main([str(tmp_path)]) == 1
