import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from copilot.core.config import BACKEND_ROOT
from copilot.engine.telemetry.external.rcaeval import TRIM_RANGE, convert_case
from copilot.engine.telemetry.models import LogLevel, LogQuery, MetricName, TimeWindow, TraceQuery
from copilot.engine.telemetry.snapshot.format import SnapshotTables
from copilot.engine.telemetry.snapshot.leakage import find_snapshot_leaks
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from copilot.engine.telemetry.snapshot.writer import write_snapshot
from scripts.import_rcaeval import LABELS_DIR, ImportDirs, import_case, new_incident_id
from tests.unit.engine.telemetry.external.conftest import CASE, END, INJECT, START, TRIMS

INCIDENT = "inc-20261225T101500Z-3fa9c1"


def _dirs(tmp_path: Path) -> ImportDirs:
    return ImportDirs(tmp_path / "snapshots", tmp_path / "evals" / "ground_truth" / "external" / "rcaeval")


def _decoded(snapshot: Path) -> str:
    """Every file of a snapshot as text, with the Parquet files decompressed."""
    parts = [p.read_text(encoding="utf-8") for p in snapshot.glob("*.json")]
    for path in snapshot.glob("*.parquet"):
        table = pq.read_table(path)
        parts.append(f"{table.schema.names} {table.to_pylist()}")
    assert len(parts) == 4
    return " ".join(parts)


def _span_rows(dirs: ImportDirs, incident_id: str) -> list[object]:
    rows: list[object] = pq.read_table(dirs.snapshots / incident_id / "spans.parquet").to_pylist()
    return rows


def test_convert_uses_opaque_id_and_no_case_name(case_dir: Path, tmp_path: Path) -> None:
    header, tables = convert_case(case_dir, INCIDENT)
    layout = write_snapshot(tmp_path / "out", header, tables)

    assert header.incident_id == INCIDENT
    content = _decoded(layout.root)
    assert CASE not in content
    assert "re3ob" not in content


@pytest.mark.parametrize("inject_text", ["1", None])
def test_convert_never_uses_inject_time(case_dir: Path, inject_text: str | None) -> None:
    header, tables = convert_case(case_dir, INCIDENT, trims=TRIMS)
    if inject_text is None:
        (case_dir / "inject_time.txt").unlink()
    else:
        (case_dir / "inject_time.txt").write_text(inject_text, encoding="utf-8")

    again, again_tables = convert_case(case_dir, INCIDENT, trims=TRIMS)

    assert again.model_copy(update={"exported_at": header.exported_at}) == header
    assert again_tables == tables


def test_window_is_trimmed_by_random_amounts_inside_the_range(case_dir: Path) -> None:
    duration = END - START
    windows = [convert_case(case_dir, INCIDENT)[0].window for _ in range(5)]

    for window in windows:
        head = window.start.timestamp() - START
        tail = END - window.end.timestamp()
        assert all(
            TRIM_RANGE[0] * duration - 1 <= cut <= TRIM_RANGE[1] * duration + 1 for cut in (head, tail)
        )
    assert len({(w.start, w.end) for w in windows}) > 1


def test_traces_are_kept_or_dropped_whole(case_dir: Path) -> None:
    _, tables = convert_case(case_dir, INCIDENT, trims=TRIMS)

    assert tables.spans is not None
    spans = tables.spans.to_pylist()
    ids = {(s["trace_id"], s["span_id"]) for s in spans}
    assert [s for s in spans if s["parent_span_id"] and (s["trace_id"], s["parent_span_id"]) not in ids] == []
    assert sorted({s["trace_id"] for s in spans}) == ["late", "t1"]
    assert sum(s["trace_id"] == "late" for s in spans) == 2


def test_convert_metrics_wide_to_long(case_dir: Path) -> None:
    _, tables = convert_case(case_dir, INCIDENT, trims=TRIMS)

    assert tables.metrics is not None
    rows = tables.metrics.to_pylist()
    # Only the middle sample is inside the trimmed window, and its NaN latency is dropped.
    assert [(r["service"], r["metric"], r["value"]) for r in rows] == [("frontend", "cpu", 2.0)]
    assert json.loads(rows[0]["labels"]) == {"rcaeval_metric": "frontend_cpu"}


def test_convert_marks_alerts_and_deploys_unavailable(case_dir: Path) -> None:
    header, tables = convert_case(case_dir, INCIDENT)

    assert tables == SnapshotTables(tables.metrics, tables.logs, tables.spans, alerts=None, deploys=None)
    assert header.origin == "rcaeval"
    assert header.services == ["cartservice", "emailservice", "frontend"]


async def test_converted_logs_and_spans_read_back(case_dir: Path, tmp_path: Path) -> None:
    header, tables = convert_case(case_dir, INCIDENT, trims=TRIMS)
    provider = SnapshotProvider.open(write_snapshot(tmp_path, header, tables).root)
    window = TimeWindow(start=header.window.start, end=header.window.end)

    logs = await provider.search_logs("cartservice", window, LogQuery())
    traces = await provider.traces("frontend", window, TraceQuery(errors_only=True))

    frontend = await provider.search_logs("frontend", window, LogQuery(min_level=LogLevel.ERROR))
    email = await provider.search_logs("emailservice", window, LogQuery())
    metric = await provider.metric_range("frontend", MetricName.LATENCY_P95, window)

    assert [r.level for r in logs.items] == ["ERROR"]
    assert logs.items[0].ts == datetime.fromtimestamp(INJECT, UTC)
    assert [r.message for r in frontend.items] == ["failed to retrieve ads"]
    assert [r.level for r in email.items] == ["ERROR"]
    assert (metric.status, metric.items) == ("unavailable", [])
    [trace] = [t for t in traces.items if t.trace_id == "t1"]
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
    assert summary == f"{incident_id}: metrics=1 logs=5 spans={len(_span_rows(dirs, incident_id))}"
    label = json.loads((dirs.labels / f"{incident_id}.json").read_text(encoding="utf-8"))
    assert label == {"case": CASE, "root_cause_service": "cartservice", "fault": "f1", "inject_time": INJECT}
    content = _decoded(dirs.snapshots / incident_id)
    assert CASE not in content
    assert re.search(r"\bf1\b", content) is None


def test_labels_dir_is_under_ground_truth() -> None:
    assert LABELS_DIR.relative_to(BACKEND_ROOT.parent).parts[:2] == ("evals", "ground_truth")


def test_bad_inject_time_publishes_nothing(case_dir: Path, tmp_path: Path) -> None:
    (case_dir / "inject_time.txt").write_text("not a number", encoding="utf-8")

    with pytest.raises(ValueError, match="invalid literal"):
        import_case(case_dir, _dirs(tmp_path))

    assert not _dirs(tmp_path).snapshots.exists()
    assert not _dirs(tmp_path).labels.exists()


def test_import_rejects_unexpected_case_name(case_dir: Path, tmp_path: Path) -> None:
    renamed = case_dir.rename(case_dir.with_name("something_else"))

    with pytest.raises(ValueError, match="not an RE3-OB case"):
        import_case(renamed, _dirs(tmp_path))
    assert not _dirs(tmp_path).snapshots.exists()


def test_new_incident_id_is_built_from_import_time() -> None:
    now = datetime(2026, 12, 25, 10, 15, tzinfo=UTC)

    assert new_incident_id(now).startswith("inc-20261225T101500Z-")
