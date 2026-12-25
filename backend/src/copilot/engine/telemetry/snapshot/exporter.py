"""Export the telemetry around one incident from the live sources into a snapshot."""

import asyncio
from collections.abc import Awaitable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from copilot.core.logging import get_logger
from copilot.engine.telemetry.limits import MIN_STEP_S, SERVICE_NAME_PATTERN
from copilot.engine.telemetry.models import IncidentId, TimeWindow, UtcDatetime
from copilot.engine.telemetry.snapshot.collectors import (
    CollectScope,
    collect_alerts,
    collect_deploys,
    collect_logs,
    collect_metrics,
    collect_spans,
)
from copilot.engine.telemetry.snapshot.errors import ExportFailedError, SnapshotExistsError
from copilot.engine.telemetry.snapshot.format import SnapshotHeader, SnapshotLayout, SnapshotTables, Source
from copilot.engine.telemetry.snapshot.writer import write_snapshot
from copilot.engine.telemetry.sources import TelemetrySourceError, TelemetrySources

APP_SERVICES: Final = ("gateway", "orders", "payments", "inventory")
DEFAULT_WINDOW_MINUTES: Final = 30
MAX_WINDOW_MINUTES: Final = 60  # either side of the start, so the whole window stays within `MAX_WINDOW`

log = get_logger(__name__)
ServiceName = Annotated[str, StringConstraints(pattern=SERVICE_NAME_PATTERN)]


class ExportRequest(BaseModel):
    """Which incident to export and how much around it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    incident_id: IncidentId
    started_at: UtcDatetime
    out_dir: Path
    window_minutes: int = Field(default=DEFAULT_WINDOW_MINUTES, ge=1, le=MAX_WINDOW_MINUTES)
    services: tuple[ServiceName, ...] = Field(default=APP_SERVICES, min_length=1)
    step_s: int = Field(default=MIN_STEP_S, ge=MIN_STEP_S)
    exporter_commit: str | None = None


def export_window(request: ExportRequest, now: datetime) -> tuple[TimeWindow, bool]:
    """The window around the incident and whether its end was clipped to `now`.

    Raises:
        ValueError: the incident starts in the future.
    """
    if request.started_at >= now:
        raise ValueError("started_at is in the future")
    window = TimeWindow.around(request.started_at, request.window_minutes)
    if window.end <= now:
        return window, False
    return TimeWindow(start=window.start, end=now), True


async def export_snapshot(request: ExportRequest, sources: TelemetrySources, now: datetime) -> SnapshotLayout:
    """Read all five sources concurrently and write `<out_dir>/<incident_id>/`.

    A source that fails, even in one of its queries, is marked `unavailable` in the manifest; it is never
    written as an empty or partial table.

    Raises:
        ValueError: the incident starts in the future.
        ExportFailedError: every source failed; nothing is written.
        SnapshotExistsError: this incident was exported before.
        SnapshotLeakError: the telemetry carries scorer-only information; nothing is written.
    """
    window, clipped = export_window(request, now)
    # Checked before the slow queries; the writer checks again when it publishes.
    if (request.out_dir / request.incident_id).exists():
        raise SnapshotExistsError(f"{request.incident_id} already exists")
    scope = CollectScope(request.services, window, request.step_s)
    tables = await _collect(sources, scope)
    header = SnapshotHeader(
        incident_id=request.incident_id,
        started_at=request.started_at,
        window=window,
        window_truncated=clipped,
        origin="shoplite",
        services=scope.services,
        exported_at=now,
        exporter_commit=request.exporter_commit,
    )
    return await asyncio.to_thread(write_snapshot, request.out_dir, header, tables)


async def _collect(sources: TelemetrySources, scope: CollectScope) -> SnapshotTables:
    metrics, logs, spans, alerts, deploys = await asyncio.gather(
        _or_unavailable("metrics", collect_metrics(sources, scope)),
        _or_unavailable("logs", collect_logs(sources, scope)),
        _or_unavailable("spans", collect_spans(sources, scope)),
        _or_unavailable("alerts", collect_alerts(sources, scope)),
        _or_unavailable("deploys", collect_deploys(sources, scope)),
    )
    if all(data is None for data in (metrics, logs, spans, alerts, deploys)):
        raise ExportFailedError
    return SnapshotTables(metrics=metrics, logs=logs, spans=spans, alerts=alerts, deploys=deploys)


async def _or_unavailable[T](source: Source, data: Awaitable[T]) -> T | None:
    try:
        return await data
    except TelemetrySourceError as exc:
        log.warning("snapshot_source_unavailable", source=source, reason=exc.detail)
        return None
