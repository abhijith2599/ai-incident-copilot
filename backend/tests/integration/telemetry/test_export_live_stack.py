"""Export from the running stack (`demo` and `observability` compose profiles, with load on the gateway)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from copilot.core.config import get_settings
from copilot.engine.telemetry.models import LogQuery, MetricName, TraceQuery
from copilot.engine.telemetry.snapshot.exporter import ExportRequest
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from scripts.export_snapshot import run_export

pytestmark = pytest.mark.integration


async def test_live_stack_exports_and_opens(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    start = now - timedelta(seconds=1)
    # No incident is needed: `since` hides any gateway alert that is firing, so the explicit start applies.
    # Clipped to now, the window is the last five minutes.
    request = ExportRequest(
        incident_id=f"inc-{now:%Y%m%dT%H}0000Z-000000",
        since=start,
        started_at=start,
        window_minutes=5,
        require_all=True,
        out_dir=tmp_path,
    )
    layout = await run_export(request, get_settings())

    provider = SnapshotProvider.open(layout.root)
    window = provider.manifest.window
    latency = await provider.metric_range("gateway", MetricName.LATENCY_P95, window)
    logs = await provider.search_logs("gateway", window, LogQuery())
    traces = await provider.traces("gateway", window, TraceQuery())
    assert set(provider.manifest.sources.values()) == {"ok"}
    assert latency.items
    assert logs.items
    assert traces.items
