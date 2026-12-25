import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pyarrow.parquet as pq
import pytest
import respx
from structlog.testing import capture_logs

from copilot.engine.telemetry.limits import MAX_DIFF_BYTES
from copilot.engine.telemetry.models import LogQuery, MetricName, TraceQuery
from copilot.engine.telemetry.snapshot import collectors
from copilot.engine.telemetry.snapshot.errors import ExportFailedError, SnapshotExistsError
from copilot.engine.telemetry.snapshot.exporter import APP_SERVICES, ExportRequest, export_snapshot
from copilot.engine.telemetry.snapshot.format import SnapshotLayout, SnapshotManifest, read_manifest
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from copilot.engine.telemetry.sources import TelemetrySources
from tests.unit.engine.telemetry.fake_stack import CHILD, ROOT, SAMPLES, FakeStack

INCIDENT_ID = "inc-20261228T101500Z-3fa9c1"
STARTED_AT = datetime(2026, 12, 28, 10, 15, tzinfo=UTC)
LATER = STARTED_AT + timedelta(hours=1)
SERIES = len(APP_SERVICES) * len(MetricName) + 2 * 3  # the two databases have three metrics each
ALL_HTTP = {"prometheus", "loki", "jaeger", "alertmanager"}


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[FakeStack]:
    with respx.mock(assert_all_called=False) as router:
        yield FakeStack(STARTED_AT, tmp_path / "deploy-repo", router)


async def export(stack: FakeStack, out_dir: Path, now: datetime = LATER, **options: Any) -> SnapshotLayout:
    request = ExportRequest(incident_id=INCIDENT_ID, started_at=STARTED_AT, out_dir=out_dir, **options)
    async with httpx.AsyncClient(timeout=1) as client:
        return await export_snapshot(request, TelemetrySources.from_settings(stack.settings, client), now)


async def export_manifest(stack: FakeStack, out_dir: Path, **options: Any) -> SnapshotManifest:
    return read_manifest(await export(stack, out_dir, **options))


async def test_export_writes_all_sources(stack: FakeStack, tmp_path: Path) -> None:
    stack.deploy_twice()
    manifest = await export_manifest(stack, tmp_path / "out")
    assert set(manifest.sources.values()) == {"ok"}
    assert {name: entry.rows for name, entry in manifest.files.items()} == {
        "metrics.parquet": SERIES * SAMPLES,
        "logs.parquet": 6,
        "spans.parquet": 2,
        "alerts.json": 1,
        "deploys.json": 2,
    }
    assert manifest.services == [*APP_SERVICES, "shoplite-postgres", "shoplite-redis"]


async def test_export_window_is_plus_minus_30_min(stack: FakeStack, tmp_path: Path) -> None:
    manifest = await export_manifest(stack, tmp_path)
    params = stack.prometheus.calls.last.request.url.params
    assert params["start"] == "2026-12-28T09:45:00.000000Z"
    assert params["end"] == "2026-12-28T10:45:00.000000Z"
    assert manifest.window_truncated is False


async def test_export_clips_future_end_and_flags_truncated(stack: FakeStack, tmp_path: Path) -> None:
    now = STARTED_AT + timedelta(minutes=10)
    manifest = await export_manifest(stack, tmp_path, now=now)
    assert manifest.window.end == now
    assert manifest.window_truncated is True
    assert stack.prometheus.calls.last.request.url.params["end"] == "2026-12-28T10:25:00.000000Z"


async def test_export_rejects_a_start_in_the_future(stack: FakeStack, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="future"):
        await export(stack, tmp_path, now=STARTED_AT)


@pytest.mark.parametrize(
    ("backend", "source"),
    [("prometheus", "metrics"), ("loki", "logs"), ("jaeger", "spans"), ("alertmanager", "alerts")],
)
async def test_export_source_failure_marks_unavailable(
    backend: str, source: str, stack: FakeStack, tmp_path: Path
) -> None:
    stack.down = {backend}
    with capture_logs() as logs:
        manifest = await export_manifest(stack, tmp_path)
    assert [name for name, state in manifest.sources.items() if state == "unavailable"] == [source]
    assert [e["source"] for e in logs if e["event"] == "snapshot_source_unavailable"] == [source]


async def test_export_missing_deploy_repo_marks_deploys_unavailable(stack: FakeStack, tmp_path: Path) -> None:
    stack.settings.deploy_repo = tmp_path / "missing"
    manifest = await export_manifest(stack, tmp_path)
    assert [name for name, state in manifest.sources.items() if state == "unavailable"] == ["deploys"]


async def test_one_failing_metric_makes_metrics_unavailable_and_is_named(
    stack: FakeStack, tmp_path: Path
) -> None:
    stack.failing_series = ("orders", "container_restarts")
    with capture_logs() as logs:
        manifest = await export_manifest(stack, tmp_path)
    assert manifest.sources["metrics"] == "unavailable"
    reason = next(e["reason"] for e in logs if e["event"] == "snapshot_source_unavailable")
    assert reason == f"1 of {SERIES} queries failed: orders/container_restarts"


async def test_export_all_sources_failing_raises(stack: FakeStack, tmp_path: Path) -> None:
    stack.down = ALL_HTTP
    stack.settings.deploy_repo = tmp_path / "missing"
    with pytest.raises(ExportFailedError):
        await export(stack, tmp_path / "out")
    assert not (tmp_path / "out").exists()


async def test_existing_snapshot_is_refused_before_any_request(stack: FakeStack, tmp_path: Path) -> None:
    (tmp_path / INCIDENT_ID).mkdir()
    with pytest.raises(SnapshotExistsError):
        await export(stack, tmp_path)
    assert not stack.prometheus.called


async def test_unexpected_errors_are_not_reported_as_unavailable(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collectors, "MAX_LOG_LINES", 0)
    with pytest.raises(ValueError, match="max_lines"):
        await export(stack, tmp_path)


async def test_spans_shared_by_services_are_stored_once(stack: FakeStack, tmp_path: Path) -> None:
    layout = await export(stack, tmp_path)
    spans = pq.read_table(layout.spans).to_pylist()
    # Both services return the trace, and it sits on the edge of two slices of the window.
    returned = [call for call in stack.jaeger.calls if call.response.status_code == 200]
    assert len(returned) > 1
    assert sorted(span["span_id"] for span in spans) == sorted([ROOT, CHILD])


async def test_trace_searches_cover_the_window_within_the_lean_depth(
    stack: FakeStack, tmp_path: Path
) -> None:
    await export(stack, tmp_path)
    params = [call.request.url.params for call in stack.jaeger.calls]
    ranges = sorted(
        (p["query.startTimeMin"], p["query.startTimeMax"])
        for p in params
        if p["query.serviceName"] == "gateway"
    )
    assert ranges[0][0] == "2026-12-28T09:45:00.000000Z"
    assert ranges[-1][1] == "2026-12-28T10:45:00.000000Z"
    assert [end for _, end in ranges[:-1]] == [start for start, _ in ranges[1:]]
    assert {p["query.searchDepth"] for p in params} == {"5000"}


async def test_truncated_logs_are_reported(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collectors, "MAX_LOG_LINES", 1)
    stack.loki.entries *= 2
    with capture_logs() as logs:
        manifest = await export_manifest(stack, tmp_path, services=("gateway",))
    assert manifest.sources["logs"] == "ok"
    event = next(e for e in logs if e["event"] == "snapshot_source_truncated")
    assert event["queries"] == ["gateway", "shoplite-postgres", "shoplite-redis"]


async def test_queries_without_rows_are_reported(stack: FakeStack, tmp_path: Path) -> None:
    stack.loki.entries.clear()
    with capture_logs() as logs:
        manifest = await export_manifest(stack, tmp_path, services=("gateway",))
    assert manifest.sources["logs"] == "ok"
    event = next(e for e in logs if e["event"] == "snapshot_queries_empty" and e["source"] == "logs")
    assert event["queries"] == ["gateway", "shoplite-postgres", "shoplite-redis"]


async def test_first_deploy_has_no_diff(stack: FakeStack, tmp_path: Path) -> None:
    first, second = stack.deploy_twice()
    layout = await export(stack, tmp_path)
    provider = SnapshotProvider.open(layout.root)
    assert (await provider.commit_diff(first)).status == "unavailable"
    assert "+rate = 2" in (await provider.commit_diff(second)).items[0]


async def test_oversized_diff_is_capped_and_reported(stack: FakeStack, tmp_path: Path) -> None:
    first = stack.repo.commit("a = 1\n", "release: baseline")
    second = stack.repo.commit("b = 1\n" * MAX_DIFF_BYTES, "update price table")
    stack.repo.deploy("payments/1", second, first, STARTED_AT)
    with capture_logs() as logs:
        manifest = await export_manifest(stack, tmp_path)
    assert manifest.sources["deploys"] == "ok"
    assert [e["source"] for e in logs if e["event"] == "snapshot_source_truncated"] == ["deploys"]


async def test_failed_diff_makes_deploys_unavailable(stack: FakeStack, tmp_path: Path) -> None:
    sha = stack.repo.commit("a = 1\n", "release: baseline")
    stack.repo.deploy("payments/1", sha, "f" * 40, STARTED_AT)
    assert (await export_manifest(stack, tmp_path)).sources["deploys"] == "unavailable"


async def test_exported_snapshot_opens_in_provider(stack: FakeStack, tmp_path: Path) -> None:
    layout = await export(stack, tmp_path)
    provider = SnapshotProvider.open(layout.root)
    window = provider.manifest.window
    metric = await provider.metric_range("gateway", MetricName.ERROR_RATE, window)
    logs = await provider.search_logs("orders", window, LogQuery(contains="CHECKOUT"))
    traces = await provider.traces("orders", window, TraceQuery(errors_only=True))
    alerts = await provider.alerts(window)
    assert [point.value for point in metric.items] == [0.5, 0.5]
    assert [record.level for record in logs.items] == ["ERROR"]
    assert [(t.root_service, t.span_count) for t in traces.items] == [("gateway", 2)]
    assert [alert.name for alert in alerts.items] == ["GatewayHighErrorRate"]


_opened: list[str] | None = None


def _record_access(event: str, args: tuple[Any, ...]) -> None:
    if _opened is not None and event in ("open", "os.listdir", "os.scandir", "subprocess.Popen"):
        _opened.append(str(args))


async def test_export_never_reads_ground_truth(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.deploy_twice()
    accessed: list[str] = []
    sys.addaudithook(_record_access)  # sees every file Python opens and every command it starts
    monkeypatch.setattr(sys.modules[__name__], "_opened", accessed)
    await export(stack, tmp_path)
    assert any("manifest.json" in entry for entry in accessed)
    assert any("deploy-repo" in entry for entry in accessed)
    assert not [entry for entry in accessed if "ground_truth" in entry or "evals" in entry]
