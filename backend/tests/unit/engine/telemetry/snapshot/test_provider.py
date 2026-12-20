import asyncio
import json
from dataclasses import replace
from datetime import UTC, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from copilot.engine.telemetry import LogLevel, LogQuery, MetricName, TelemetryProvider, TimeWindow, TraceQuery
from copilot.engine.telemetry.snapshot.errors import SnapshotFormatError, SnapshotLeakError
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from copilot.engine.telemetry.snapshot.writer import write_snapshot
from tests.fixtures.snapshots.make_fixture import SERVICES, START, header, tables
from tests.unit.engine.telemetry.snapshot.conftest import FIXTURE_DIR

FULL = TimeWindow(start=START, end=START + timedelta(minutes=10))


@pytest.fixture
def provider() -> SnapshotProvider:
    return SnapshotProvider.open(FIXTURE_DIR)


def test_provider_satisfies_protocol(provider: SnapshotProvider) -> None:
    assert isinstance(provider, TelemetryProvider)
    assert provider.manifest.services == SERVICES


async def test_open_rejects_tampered_file(fixture_copy: Path) -> None:
    with (fixture_copy / "logs.parquet").open("ab") as handle:
        handle.write(b"\0")
    with pytest.raises(SnapshotFormatError, match="sha256"):
        SnapshotProvider.open(fixture_copy)


async def test_open_rejects_leaky_snapshot(fixture_copy: Path) -> None:
    path = fixture_copy / "manifest.json"
    path.write_text(
        json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"fault": "cpu"}), encoding="utf-8"
    )
    with pytest.raises(SnapshotLeakError):
        SnapshotProvider.open(fixture_copy)


async def test_metric_range_returns_ordered_utc_points(provider: SnapshotProvider) -> None:
    result = await provider.metric_range("gateway", MetricName.ERROR_RATE, FULL, step_s=15)
    stamps = [p.ts for p in result.items]
    assert (result.status, len(stamps), result.truncated) == ("ok", 40, False)
    assert stamps == sorted(stamps)
    assert all(ts.utcoffset() == timedelta(0) and ts.tzinfo is not None for ts in stamps)
    assert stamps[0] == START.astimezone(UTC)


async def test_metric_range_resamples_to_step(provider: SnapshotProvider) -> None:
    result = await provider.metric_range("gateway", MetricName.ERROR_RATE, FULL, step_s=60)
    values = [p.value for p in result.items]
    assert len(values) == 10
    assert values[0] == pytest.approx(0.01)
    assert values[5] == pytest.approx(0.315)


async def test_metric_step_below_minimum_is_raised(provider: SnapshotProvider) -> None:
    result = await provider.metric_range("gateway", MetricName.ERROR_RATE, FULL, step_s=1)
    assert len(result.items) == 40


async def test_metric_range_unknown_service_is_empty_ok(provider: SnapshotProvider) -> None:
    result = await provider.metric_range("nope", MetricName.ERROR_RATE, FULL)
    assert (result.status, result.items) == ("ok", [])


async def test_window_outside_snapshot_is_empty_ok(provider: SnapshotProvider) -> None:
    later = TimeWindow(start=START + timedelta(hours=1), end=START + timedelta(hours=2))
    assert (await provider.metric_range("gateway", MetricName.ERROR_RATE, later)).items == []
    assert (await provider.search_logs("gateway", later, LogQuery())).items == []
    assert (await provider.traces("gateway", later, TraceQuery())).items == []


async def test_search_logs_filters_level_and_contains(provider: SnapshotProvider) -> None:
    query = LogQuery(level=LogLevel.ERROR, contains="rounding")
    result = await provider.search_logs("payments", FULL, query)
    assert len(result.items) == 3
    assert all(r.level is LogLevel.ERROR and "rounding" in r.message for r in result.items)
    assert [r.ts for r in result.items] == sorted(r.ts for r in result.items)


async def test_search_logs_truncates_at_limit(provider: SnapshotProvider) -> None:
    result = await provider.search_logs("gateway", FULL, LogQuery(limit=5))
    assert (len(result.items), result.truncated) == (5, True)


async def test_search_logs_contains_is_literal_not_sql(provider: SnapshotProvider) -> None:
    result = await provider.search_logs("gateway", FULL, LogQuery(contains="%' OR 1=1 --"))
    assert (result.status, result.items) == ("ok", [])


async def test_traces_errors_only_groups_spans(provider: SnapshotProvider) -> None:
    result = await provider.traces("gateway", FULL, TraceQuery(errors_only=True))
    assert len(result.items) == 1
    trace = result.items[0]
    assert (trace.root_service, trace.error, trace.span_count) == ("gateway", True, 4)
    assert len(trace.spans) == trace.span_count


async def test_traces_min_duration_filter(provider: SnapshotProvider) -> None:
    slow = await provider.traces("gateway", FULL, TraceQuery(min_duration_ms=1000))
    assert [t.trace_id for t in slow.items] == ["t-err"]
    medium = await provider.traces("gateway", FULL, TraceQuery(min_duration_ms=100))
    assert [t.trace_id for t in medium.items] == ["t-ok1", "t-err"]


async def test_traces_include_traces_that_only_touch_the_service(provider: SnapshotProvider) -> None:
    result = await provider.traces("payments", FULL, TraceQuery())
    assert [t.trace_id for t in result.items] == ["t-err"]


async def test_traces_limit_marks_truncated(provider: SnapshotProvider) -> None:
    result = await provider.traces("gateway", FULL, TraceQuery(limit=1))
    assert (len(result.items), result.truncated) == (1, True)


async def test_alerts_and_deploys_from_json(provider: SnapshotProvider) -> None:
    alerts = await provider.alerts(FULL)
    assert [a.name for a in alerts.items] == ["GatewayHighErrorRate"]
    assert alerts.items[0].status == "firing"
    assert len((await provider.deploys(FULL, service="payments")).items) == 1
    assert (await provider.deploys(FULL, service="orders")).items == []
    assert (await provider.alerts(TimeWindow(start=START, end=START + timedelta(minutes=3)))).items == []


async def test_commit_diff_returns_capped_diff(provider: SnapshotProvider) -> None:
    sha = (await provider.deploys(FULL)).items[0].commit_sha
    result = await provider.commit_diff(sha)
    assert result.status == "ok"
    assert result.items[0].count("\n") == 5
    assert (await provider.commit_diff("deadbeef")).status == "unavailable"


async def test_unavailable_source_reports_reason(tmp_path: Path) -> None:
    layout = write_snapshot(tmp_path, header(), replace(tables(), spans=None))
    provider = SnapshotProvider.open(layout.root)
    result = await provider.traces("gateway", FULL, TraceQuery())
    assert (result.status, result.reason) == ("unavailable", "spans not in snapshot")


async def test_queries_run_off_the_event_loop(
    provider: SnapshotProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real = asyncio.to_thread

    async def spy(func: Any, /, *args: Any, **kwargs: Any) -> Any:  # mirrors asyncio.to_thread
        calls.append(func.__name__)
        return await real(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", spy)
    await provider.search_logs("gateway", FULL, LogQuery())
    assert calls == ["_execute"]


async def test_row_at_window_end_is_excluded(provider: SnapshotProvider) -> None:
    window = TimeWindow(start=START, end=START + timedelta(seconds=45))
    assert len((await provider.metric_range("gateway", MetricName.ERROR_RATE, window, step_s=15)).items) == 3
    assert len((await provider.search_logs("gateway", window, LogQuery())).items) == 3
    at_deploy = TimeWindow(start=START, end=START + timedelta(minutes=5))
    assert (await provider.deploys(at_deploy)).items == []
    from_deploy = TimeWindow(start=START + timedelta(minutes=5), end=START + timedelta(minutes=6))
    assert len((await provider.deploys(from_deploy)).items) == 1


async def test_partially_overlapping_window_is_clipped(provider: SnapshotProvider) -> None:
    window = TimeWindow(start=START - timedelta(minutes=5), end=START + timedelta(minutes=2))
    result = await provider.metric_range("gateway", MetricName.ERROR_RATE, window, step_s=15)
    assert len(result.items) == 8


async def test_level_filter_matches_aliased_spellings(tmp_path: Path) -> None:
    logs = pa.Table.from_pylist(
        [
            {
                "ts": START,
                "service": "gateway",
                "level": "WARNING",
                "message": "slow",
                "trace_id": None,
                "attributes": "{}",
            }
        ]
    )
    layout = write_snapshot(tmp_path, header(), replace(tables(), logs=logs))
    result = await SnapshotProvider.open(layout.root).search_logs(
        "gateway", FULL, LogQuery(level=LogLevel.WARN)
    )
    assert [r.level for r in result.items] == [LogLevel.WARN]


async def test_span_cap_applies_in_sql_and_keeps_true_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("copilot.engine.telemetry.snapshot.provider.MAX_SPANS_PER_TRACE", 3)
    layout = write_snapshot(tmp_path, header(), tables())
    result = await SnapshotProvider.open(layout.root).traces("gateway", FULL, TraceQuery(errors_only=True))
    trace = result.items[0]
    assert (len(trace.spans), trace.span_count, result.truncated) == (3, 4, True)
    assert trace.root_service == "gateway"
