import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from copilot.core.config import get_settings
from copilot.engine.telemetry.models import LogQuery, MetricName, TimeWindow, TraceQuery
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from scripts.import_rcaeval import DEFAULT_CONFIG, ImportDirs, download_case, import_case, load_cases


def _orphan_spans(spans_file: Path) -> int:
    spans = pq.read_table(spans_file, columns=["trace_id", "span_id", "parent_span_id"]).to_pylist()
    ids = {(s["trace_id"], s["span_id"]) for s in spans}
    return sum(1 for s in spans if s["parent_span_id"] and (s["trace_id"], s["parent_span_id"]) not in ids)


def _mentions(snapshot: Path, text: str) -> bool:
    parts = [p.read_text(encoding="utf-8") for p in snapshot.glob("*.json")]
    parts += [str(pq.read_table(p).to_pylist()) for p in snapshot.glob("*.parquet")]
    return any(text in part for part in parts)


@pytest.mark.integration
async def test_rcaeval_cases_load_through_snapshot_provider(tmp_path: Path) -> None:
    cases = load_cases(DEFAULT_CONFIG)
    dirs = ImportDirs(tmp_path / "snapshots", tmp_path / "labels")
    assert len(cases) >= 2

    for case in cases:
        case_dir = download_case(case, get_settings().rcaeval_cache_dir)
        incident_id = import_case(case_dir, dirs).split(":")[0]
        provider = SnapshotProvider.open(dirs.snapshots / incident_id)
        window: TimeWindow = provider.manifest.window

        logs = await provider.search_logs("frontend", window, LogQuery())
        traces = await provider.traces("frontend", window, TraceQuery())
        alerts = await provider.alerts(window)

        metric = await provider.metric_range("frontend", MetricName.LATENCY_P95, window)

        assert (logs.status, traces.status, alerts.status) == ("ok", "ok", "unavailable")
        assert metric.status == "unavailable"
        assert _orphan_spans(provider.layout.spans) == 0
        assert not _mentions(provider.layout.root, case)
        assert logs.items
        assert traces.items
        label = json.loads((dirs.labels / f"{incident_id}.json").read_text(encoding="utf-8"))
        assert label["case"] == case
