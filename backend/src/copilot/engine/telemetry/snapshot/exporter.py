"""Export the telemetry around one incident from the live sources into a snapshot."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from copilot.core.logging import get_logger
from copilot.engine.telemetry.limits import MIN_STEP_S, SERVICE_NAME_PATTERN
from copilot.engine.telemetry.models import Alert, IncidentId, TimeWindow, UtcDatetime
from copilot.engine.telemetry.snapshot.anchor import hour_of, resolve_start
from copilot.engine.telemetry.snapshot.collectors import (
    CollectScope,
    collect_deploys,
    collect_logs,
    collect_metrics,
    collect_spans,
    read_alerts,
)
from copilot.engine.telemetry.snapshot.errors import (
    ExportFailedError,
    IncompleteExportError,
    SnapshotExistsError,
    StartUnknownError,
)
from copilot.engine.telemetry.snapshot.format import (
    SOURCES,
    SnapshotHeader,
    SnapshotLayout,
    SnapshotTables,
    Source,
)
from copilot.engine.telemetry.snapshot.writer import write_snapshot
from copilot.engine.telemetry.sources import TelemetrySourceError, TelemetrySources, started_in
from copilot.engine.telemetry.sources.timestamps import utc_now

APP_SERVICES: Final = ("gateway", "orders", "payments", "inventory")
DEFAULT_WINDOW_MINUTES: Final = 30
MAX_WINDOW_MINUTES: Final = 60  # either side of the start, so the whole window stays within `MAX_WINDOW`
MAX_WAIT_S: Final = MAX_WINDOW_MINUTES * 60
MIN_AFTER_START: Final = timedelta(minutes=2)

log = get_logger(__name__)
ServiceName = Annotated[str, StringConstraints(pattern=SERVICE_NAME_PATTERN)]


class ExportRequest(BaseModel):
    """Which incident to export and how much around it.

    `since` may be the injection time: it only filters alerts and must never reach the snapshot or a log.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    incident_id: IncidentId
    out_dir: Path
    since: UtcDatetime | None = Field(default=None, repr=False)
    started_at: UtcDatetime | None = None
    window_minutes: int = Field(default=DEFAULT_WINDOW_MINUTES, ge=1, le=MAX_WINDOW_MINUTES)
    wait_after_alert_s: int = Field(default=0, ge=0, le=MAX_WAIT_S)
    require_all: bool = False
    services: tuple[ServiceName, ...] = Field(default=APP_SERVICES, min_length=1)
    step_s: int = Field(default=MIN_STEP_S, ge=MIN_STEP_S)
    exporter_commit: str | None = None

    @field_validator("incident_id")
    @classmethod
    def _check_stamp(cls, value: str) -> str:
        hour_of(value)
        return value


async def export_snapshot(
    request: ExportRequest, sources: TelemetrySources, clock: Callable[[], datetime] = utc_now
) -> SnapshotLayout:
    """Find the incident's start from the alerts, read the other sources and write the snapshot.

    A source that fails, even in one of its queries, is marked `unavailable` in the manifest; it is never
    written as an empty or partial table.

    Raises:
        StartUnknownError: no gateway alert and no explicit start, or the start is in the future.
        StartConflictError: a gateway alert and an explicit start.
        ExportFailedError: metrics, logs, spans and alerts are all unavailable.
        IncompleteExportError: a source is unavailable and `require_all` is set.
        SnapshotExistsError: this incident was exported before.
        SnapshotLeakError: the telemetry carries scorer-only information.
    """
    # Checked before the slow queries; the writer checks again when it publishes.
    if (request.out_dir / request.incident_id).exists():
        raise SnapshotExistsError(f"{request.incident_id} already exists")
    # Read once and early: Alertmanager may drop the alert while the other sources are read.
    alerts = await _or_unavailable("alerts", read_alerts(sources))
    started_at = resolve_start(alerts, request.since or hour_of(request.incident_id), request.started_at)
    await _wait_until(started_at + timedelta(seconds=request.wait_after_alert_s), clock)
    now = clock()
    window, clipped = _window(started_at, request.window_minutes, now)
    scope = CollectScope(request.services, window, request.step_s)
    tables = await _collect(sources, scope, alerts)
    _check_complete(tables, request.require_all)
    header = SnapshotHeader(
        incident_id=request.incident_id,
        started_at=started_at,
        window=window,
        window_truncated=clipped,
        origin="shoplite",
        services=scope.services,
        exported_at=now,
        exporter_commit=request.exporter_commit,
    )
    return await asyncio.to_thread(write_snapshot, request.out_dir, header, tables)


async def _wait_until(moment: datetime, clock: Callable[[], datetime]) -> None:
    seconds = (moment - clock()).total_seconds()
    if seconds > 0:
        log.info("snapshot_waiting", seconds=round(seconds))
        await asyncio.sleep(seconds)


def _window(started_at: datetime, minutes: int, now: datetime) -> tuple[TimeWindow, bool]:
    """The window around the start and whether its end was clipped to `now`."""
    if started_at >= now:
        raise StartUnknownError("The start is in the future; compare the clocks of this host and Docker.")
    window = TimeWindow.around(started_at, minutes)
    clipped = window.end > now
    if clipped:
        window = TimeWindow(start=window.start, end=now)
    if window.end - started_at < MIN_AFTER_START:
        after = round((window.end - started_at).total_seconds())
        log.warning("snapshot_ends_soon_after_start", seconds_after_start=after)
    return window, clipped


async def _collect(
    sources: TelemetrySources, scope: CollectScope, alerts: list[Alert] | None
) -> SnapshotTables:
    metrics, logs, spans, deploys = await asyncio.gather(
        _or_unavailable("metrics", collect_metrics(sources, scope)),
        _or_unavailable("logs", collect_logs(sources, scope)),
        _or_unavailable("spans", collect_spans(sources, scope)),
        _or_unavailable("deploys", collect_deploys(sources, scope)),
    )
    inside = None if alerts is None else started_in(alerts, scope.window)
    return SnapshotTables(metrics=metrics, logs=logs, spans=spans, alerts=inside, deploys=deploys)


def _check_complete(tables: SnapshotTables, require_all: bool) -> None:
    missing = [source for source in SOURCES if getattr(tables, source) is None]
    # Deploys come from a local git repo and show no symptom, so they cannot carry a snapshot alone.
    if set(SOURCES) - {"deploys"} <= set(missing):
        raise ExportFailedError
    if require_all and missing:
        raise IncompleteExportError(f"unavailable: {', '.join(missing)}")


async def _or_unavailable[T](source: Source, data: Awaitable[T]) -> T | None:
    try:
        return await data
    except TelemetrySourceError as exc:
        log.warning("snapshot_source_unavailable", source=source, reason=exc.detail)
        return None
