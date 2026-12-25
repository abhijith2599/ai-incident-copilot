"""Read everything one snapshot needs from each live source.

A source is all or nothing: when one of its queries fails, the whole source counts as failed. The manifest has
one state per source, so a partly filled table would read as "that service had no data".
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Any, Final

import pyarrow as pa

from copilot.core.logging import get_logger
from copilot.engine.telemetry.metric_queries import render
from copilot.engine.telemetry.models import Alert, DeployMarker, MetricName, TimeWindow
from copilot.engine.telemetry.snapshot.format import DeployEntry, Source
from copilot.engine.telemetry.snapshot.tables import SeriesKey, logs_table, metrics_table, spans_table
from copilot.engine.telemetry.sources import Fetched, TelemetrySourceError, TelemetrySources

INFRA_SERVICES: Final = ("shoplite-postgres", "shoplite-redis")
# Databases serve no HTTP, so only the container and connection metrics apply to them.
INFRA_METRICS: Final = (MetricName.SATURATION, MetricName.DB_CONNECTIONS, MetricName.CONTAINER_RESTARTS)
MAX_LOG_LINES: Final = 20_000  # per service
# Jaeger rejects a search deeper than its `max_traces` (5000 in lean-live), and the client asks for one trace
# more than its limit. Searching short slices keeps a busy hour under that cap.
MAX_TRACES_PER_SEARCH: Final = 4999
TRACE_SLICE: Final = timedelta(minutes=10)
MAX_PARALLEL_QUERIES: Final = 4  # per source; the backends run on a laptop

log = get_logger(__name__)
Query = Callable[[], Awaitable[Fetched[Any]]]  # each source yields its own row type


@dataclass(frozen=True, slots=True)
class CollectScope:
    """What to read: the application services, the time window and the metric resolution."""

    app_services: tuple[str, ...]
    window: TimeWindow
    step_s: int

    @property
    def services(self) -> list[str]:
        """Every service to read, the ShopLite databases included."""
        return list(dict.fromkeys((*self.app_services, *INFRA_SERVICES)))


async def collect_metrics(sources: TelemetrySources, scope: CollectScope) -> pa.Table:
    """Every metric of the application services, and the container metrics of the databases."""
    wanted: list[SeriesKey] = [(service, metric) for service in scope.app_services for metric in MetricName]
    wanted += [(service, metric) for service in INFRA_SERVICES for metric in INFRA_METRICS]

    async def read(service: str, metric: MetricName) -> Fetched[Any]:
        promql = render(sources.metric_queries[metric], service)
        return Fetched(await sources.prometheus.range(promql, scope.window, scope.step_s))

    keys = {f"{service}/{metric.value}": (service, metric) for service, metric in wanted}
    found = await _fetch_all("metrics", {name: partial(read, *key) for name, key in keys.items()})
    return metrics_table({keys[name]: points for name, points in found.items()})


async def collect_logs(sources: TelemetrySources, scope: CollectScope) -> pa.Table:
    """The first `MAX_LOG_LINES` lines of every service."""
    queries = {
        service: partial(sources.loki.query, service, scope.window, MAX_LOG_LINES)
        for service in scope.services
    }
    found = await _fetch_all("logs", queries)
    return logs_table(record for records in found.values() for record in records)


async def collect_spans(sources: TelemetrySources, scope: CollectScope) -> pa.Table:
    """All spans of the traces that touch an application service."""
    queries = {
        f"{service}@{part.start.isoformat()}": partial(
            sources.jaeger.spans, service, part, MAX_TRACES_PER_SEARCH
        )
        for service in scope.app_services
        for part in _slices(scope.window)
    }
    found = await _fetch_all("spans", queries)
    return spans_table(span for spans in found.values() for span in spans)


async def collect_alerts(sources: TelemetrySources, scope: CollectScope) -> list[Alert]:
    """Alerts that started in the window and that Alertmanager still lists."""

    async def read() -> Fetched[Any]:
        return Fetched(await sources.alertmanager.alerts(scope.window))

    return (await _fetch_all("alerts", {"all": read}))["all"]


async def collect_deploys(sources: TelemetrySources, scope: CollectScope) -> list[DeployEntry]:
    """Deploys in the window with their diffs; a first deploy has nothing to compare with, so no diff."""
    markers = await sources.deploys.deploys(scope.window)
    queries = {
        _deploy_name(marker): partial(sources.deploys.diff, marker.previous_sha, marker.commit_sha)
        for marker in markers
        if marker.previous_sha is not None
    }
    diffs = await _fetch_all("deploys", queries)
    return [
        DeployEntry(**dict(marker), diff=next(iter(diffs.get(_deploy_name(marker), [])), None))
        for marker in markers
    ]


def _deploy_name(marker: DeployMarker) -> str:
    return f"{marker.service}:{marker.previous_sha}..{marker.commit_sha}"


def _slices(window: TimeWindow) -> Iterator[TimeWindow]:
    start = window.start
    while start < window.end:
        end = min(start + TRACE_SLICE, window.end)
        yield TimeWindow(start=start, end=end)
        start = end


async def _fetch_all(source: Source, queries: Mapping[str, Query]) -> dict[str, list[Any]]:
    """Run every query and return its rows by name; raise if any failed, naming all that did.

    The manifest has no field for truncated or empty queries, so both are logged.
    """
    slots = asyncio.Semaphore(MAX_PARALLEL_QUERIES)

    async def run(query: Query) -> Fetched[Any]:
        async with slots:
            return await query()

    outcomes = await asyncio.gather(*map(run, queries.values()), return_exceptions=True)
    found: dict[str, Fetched[Any]] = {}
    failed: list[str] = []
    for name, outcome in zip(queries, outcomes, strict=True):
        if isinstance(outcome, TelemetrySourceError):
            failed.append(name)
        elif isinstance(outcome, BaseException):
            raise outcome
        else:
            found[name] = outcome
    if failed:
        raise TelemetrySourceError(f"{len(failed)} of {len(queries)} queries failed: {', '.join(failed)}")
    if truncated := [name for name, fetched in found.items() if fetched.truncated]:
        log.warning("snapshot_source_truncated", source=source, queries=truncated)
    if empty := [name for name, fetched in found.items() if not fetched.items]:
        log.warning("snapshot_queries_empty", source=source, queries=empty)
    return {name: fetched.items for name, fetched in found.items()}
