import json
from datetime import UTC, datetime
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from copilot.engine.telemetry.external.rcaeval import convert_case
from copilot.engine.telemetry.models import LogQuery, TimeWindow, TraceQuery
from copilot.engine.telemetry.snapshot.format import SnapshotTables
from copilot.engine.telemetry.snapshot.leakage import find_snapshot_leaks
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from copilot.engine.telemetry.snapshot.writer import write_snapshot
from scripts.import_rcaeval import ImportDirs, import_case, new_incident_id
from tests.unit.engine.telemetry.external.conftest import CASE, END, INJECT, START

INCIDENT = "inc-20261225T101500Z-3fa9c1"


def _dirs(tmp_path: Path) -> ImportDirs:
    return ImportDirs(tmp_path / "snapshots", tmp_path / "evals" / "ground_truth" / "external" / "rcaeval")


def _files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()]


def test_convert_uses_opaque_id_and_no_case_name(case_dir: Path, tmp_path: Path) -> None:
    header, tables = convert_case(case_dir, INCIDENT)
    layout = write_snapshot(tmp_path / "out", header, tables)

    assert header.incident_id == INCIDENT
    for path in _files(layout.root):
        data = path.read_bytes()
        if path.suffix == ".parquet":
            data += str(pq.read_table(path).to_pylist()).encode()
        assert CASE.encode() not in data
        assert b"re3ob" not in data


@pytest.mark.parametrize("suffix", ["000000", "3fa9c1", "ffffff", "a1b2c3"])
def test_convert_never_uses_inject_time(case_dir: Path, suffix: str) -> None:
    header, _ = convert_case(case_dir, f"inc-20261225T101500Z-{suffix}")

    inject = datetime.fromtimestamp(INJECT, UTC)
    midpoint = header.window.start + (header.window.end - header.window.start) / 2
    assert header.started_at == header.window.start != inject
    assert abs((midpoint - inject).total_seconds()) >= 20
    assert datetime.fromtimestamp(START, UTC) < header.window.start < inject
    assert inject < header.window.end < datetime.fromtimestamp(END, UTC)


def test_convert_metrics_wide_to_long(case_dir: Path) -> None:
    _, tables = convert_case(case_dir, INCIDENT)

    assert tables.metrics is not None
    rows = tables.metrics.to_pylist()
    # Only the middle sample is inside the trimmed window, and its NaN latency is dropped.
    assert [(r["service"], r["metric"], r["value"]) for r in rows] == [("frontend", "cpu", 2.0)]
    assert json.loads(rows[0]["labels"]) == {"rcaeval_metric": "frontend_cpu"}


def test_convert_marks_alerts_and_deploys_unavailable(case_dir: Path) -> None:
    header, tables = convert_case(case_dir, INCIDENT)

    assert tables == SnapshotTables(tables.metrics, tables.logs, tables.spans, alerts=None, deploys=None)
    assert header.origin == "rcaeval"
    assert header.services == ["cartservice", "frontend"]


async def test_converted_logs_and_spans_read_back(case_dir: Path, tmp_path: Path) -> None:
    header, tables = convert_case(case_dir, INCIDENT)
    provider = SnapshotProvider.open(write_snapshot(tmp_path, header, tables).root)
    window = TimeWindow(start=header.window.start, end=header.window.end)

    logs = await provider.search_logs("cartservice", window, LogQuery())
    traces = await provider.traces("frontend", window, TraceQuery(errors_only=True))

    assert [r.level for r in logs.items] == ["ERROR"]
    assert logs.items[0].ts == datetime.fromtimestamp(INJECT, UTC)
    [trace] = traces.items
    assert (trace.duration_ms, trace.span_count, trace.error) == (57.561, 3, True)
    assert [s.error for s in trace.spans] == [False, True, False]
    assert trace.start == datetime.fromtimestamp(INJECT, UTC).replace(microsecond=5)


def test_converted_snapshot_has_no_leaks(case_dir: Path, tmp_path: Path) -> None:
    header, tables = convert_case(case_dir, INCIDENT)

    assert find_snapshot_leaks(write_snapshot(tmp_path, header, tables).root) == []


def test_labels_written_only_under_ground_truth(case_dir: Path, tmp_path: Path) -> None:
    dirs = _dirs(tmp_path)

    summary = import_case(case_dir, dirs)

    incident_id = summary.split(":")[0]
    assert CASE not in summary
    assert summary == f"{incident_id}: metrics=1 logs=3 spans=3"
    label = json.loads((dirs.labels / f"{incident_id}.json").read_text(encoding="utf-8"))
    assert label == {"case": CASE, "root_cause_service": "cartservice", "fault": "f1", "inject_time": INJECT}
    for path in _files(dirs.snapshots):
        assert b"fault" not in path.read_bytes() or path.suffix == ".parquet"


def test_import_rejects_unexpected_case_name(case_dir: Path, tmp_path: Path) -> None:
    renamed = case_dir.rename(case_dir.with_name("something_else"))

    with pytest.raises(ValueError, match="not an RE3-OB case"):
        import_case(renamed, _dirs(tmp_path))
    assert not _dirs(tmp_path).snapshots.exists()


def test_new_incident_id_is_built_from_import_time() -> None:
    now = datetime(2026, 12, 25, 10, 15, tzinfo=UTC)

    assert new_incident_id(now).startswith("inc-20261225T101500Z-")
