"""Read everything one snapshot needs from each live source.

A source is all or nothing: when one of its queries fails twice, the whole source counts as failed. The
manifest has one state per source, so a partly filled table would read as "that service had no data".
"""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Any, Final, NamedTuple

import pyarrow as pa

from copilot.core.logging import get_logger
from copilot.engine.telemetry.metric_queries import render
from copilot.engine.telemetry.models import Alert, DeployMarker, LogRecord, MetricName, Span, TimeWindow
from copilot.engine.telemetry.snapshot.format import DeployEntry, Source
from copilot.engine.telemetry.snapshot.tables import SeriesKey, logs_table, metrics_table, spans_table
from copilot.engine.telemetry.sources import Fetched, TelemetrySourceError, TelemetrySources

APP_METRICS: Final = (
    MetricName.ERROR_RATE,
    MetricName.LATENCY_P95,
    MetricName.SATURATION,
    MetricName.CONTAINER_RESTARTS,
)
CONTAINER_METRICS: Final = (MetricName.SATURATION, MetricName.CONTAINER_RESTARTS)
# Databases serve no HTTP, and only Postgres reports its connections.
INFRA_METRICS: Final[Mapping[str, tuple[MetricName, ...]]] = {
    "shoplite-postgres": (*CONTAINER_METRICS, MetricName.DB_CONNECTIONS),
    "shoplite-redis": CONTAINER_METRICS,
}
# Logs and traces are read in slices, each with its own cap, so a burst in one slice cannot push out another.
SLICE: Final = timedelta(minutes=10)
MAX_LOG_LINES_PER_SLICE: Final = 20_000  # per service
# Jaeger rejects a search deeper than its `max_traces` (5000 in lean-live), and the client asks for one trace
# more than its limit.
MAX_TRACES_PER_SLICE: Final = 4999  # per service
# Per source, and all sources are read at once. Four each made Loki and Jaeger time out on a laptop.
MAX_PARALLEL_QUERIES: Final = 2
RETRY_DELAY_S: Final = 1.0
_SLICE_MARK: Final = "@"

log = get_logger(__name__)
Query = Callable[[], Awaitable[Fetched[Any]]]  # each source yields its own row type
Store = Callable[[str, list[Any]], None]


class _Outcome(NamedTuple):
    rows: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class CollectScope:
    """What to read: the application services, the time window and the metric resolution."""

    app_services: tuple[str, ...]
    window: TimeWindow
    step_s: int

    @property
    def services(self) -> list[str]:
        """Every service to read, the ShopLite databases included."""
        return list(dict.fromkeys((*self.app_services, *INFRA_METRICS)))


async def collect_metrics(sources: TelemetrySources, scope: CollectScope) -> pa.Table:
    """The metrics that apply to each service."""
    wanted: list[SeriesKey] = [(service, metric) for service in scope.app_services for metric in APP_METRICS]
    wanted += [(service, metric) for service, metrics in INFRA_METRICS.items() for metric in metrics]

    async def read(service: str, metric: MetricName) -> Fetched[Any]:
        promql = render(sources.metric_queries[metric], service)
        return Fetched(await sources.prometheus.range(promql, scope.window, scope.step_s))

    keys = {f"{service}/{metric.value}": (service, metric) for service, metric in wanted}
    series: dict[SeriesKey, list[Any]] = {}
    queries = {name: partial(read, *key) for name, key in keys.items()}
    rows = await _fetch_all("metrics", queries, lambda name, points: series.update({keys[name]: points}))
    _require_rows(rows)
    return metrics_table(series)


async def collect_logs(sources: TelemetrySources, scope: CollectScope) -> pa.Table:
    """The lines of every service; an overfull slice keeps its newest ones."""
    queries = {
        _slice_name(service, part): partial(
            sources.loki.query, service, part, MAX_LOG_LINES_PER_SLICE, newest=True
        )
        for service in scope.services
        for part in _slices(scope.window)
    }
    records: list[LogRecord] = []
    _require_rows(await _fetch_all("logs", queries, lambda _, items: records.extend(items)))
    return logs_table(records)


async def collect_spans(sources: TelemetrySources, scope: CollectScope) -> pa.Table:
    """All spans of the traces that touch an application service."""
    queries = {
        _slice_name(service, part): partial(sources.jaeger.spans, service, part, MAX_TRACES_PER_SLICE)
        for service in scope.app_services
        for part in _slices(scope.window)
    }
    # Every search that touches a trace returns all of it, so repeats are dropped as each search finishes.
    spans: dict[tuple[str, str], Span] = {}

    def store(_: str, items: list[Span]) -> None:
        for span in items:
            spans.setdefault((span.trace_id, span.span_id), span)

    _require_rows(await _fetch_all("spans", queries, store))
    return spans_table(spans.values())


async def read_alerts(sources: TelemetrySources) -> list[Alert]:
    """Every alert Alertmanager holds now, whenever it started."""
    return await _with_retry(sources.alertmanager.current)


async def collect_deploys(sources: TelemetrySources, scope: CollectScope) -> list[DeployEntry]:
    """Deploys in the window with their diffs; a first deploy has nothing to compare with, so no diff."""
    markers = await _with_retry(partial(sources.deploys.deploys, scope.window))
    queries = {
        _deploy_name(marker): partial(sources.deploys.diff, marker.previous_sha, marker.commit_sha)
        for marker in markers
        if marker.previous_sha is not None
    }
    diffs: dict[str, str] = {}
    await _fetch_all("deploys", queries, lambda name, items: diffs.update({name: items[0]}))
    return [DeployEntry(**dict(marker), diff=diffs.get(_deploy_name(marker))) for marker in markers]


def _deploy_name(marker: DeployMarker) -> str:
    return f"{marker.service}:{marker.previous_sha}..{marker.commit_sha}"


def _slices(window: TimeWindow) -> Iterator[TimeWindow]:
    start = window.start
    while start < window.end:
        end = min(start + SLICE, window.end)
        yield TimeWindow(start=start, end=end)
        start = end


def _slice_name(service: str, part: TimeWindow) -> str:
    return f"{service}{_SLICE_MARK}{part.start.isoformat()}"


def _require_rows(rows: int) -> None:
    # A running stack always has some of each, so nothing at all means a broken pipeline or a wrong query.
    if rows == 0:
        raise TelemetrySourceError("every query returned nothing")


async def _with_retry[T](query: Callable[[], Awaitable[T]]) -> T:
    try:
        return await query()
    except TelemetrySourceError:
        await asyncio.sleep(RETRY_DELAY_S)
        return await query()


async def _fetch_all(source: Source, queries: Mapping[str, Query], store: Store) -> int:
    """Run every query, hand its rows to `store` as it finishes and return the number of rows read.

    Raises `TelemetrySourceError` naming every query that failed.
    """
    slots = asyncio.Semaphore(MAX_PARALLEL_QUERIES)

    async def run(name: str, query: Query) -> _Outcome:
        async with slots:
            fetched = await _with_retry(query)
        store(name, fetched.items)
        return _Outcome(len(fetched.items), fetched.truncated)

    results = await asyncio.gather(*(run(*item) for item in queries.items()), return_exceptions=True)
    outcomes: dict[str, _Outcome] = {}
    failed: list[str] = []
    for name, result in zip(queries, results, strict=True):
        if isinstance(result, TelemetrySourceError):
            failed.append(name)
        elif isinstance(result, BaseException):
            raise result
        else:
            outcomes[name] = result
    if failed:
        raise TelemetrySourceError(f"{len(failed)} of {len(queries)} queries failed: {', '.join(failed)}")
    _report_gaps(source, outcomes)
    return sum(outcome.rows for outcome in outcomes.values())


def _report_gaps(source: Source, outcomes: Mapping[str, _Outcome]) -> None:
    """Log truncated queries, and services or series without a row: the manifest has no field for either."""
    if truncated := [name for name, outcome in outcomes.items() if outcome.truncated]:
        log.warning("snapshot_source_truncated", source=source, queries=truncated)
    rows: Counter[str] = Counter()
    for name, outcome in outcomes.items():
        rows[name.partition(_SLICE_MARK)[0]] += outcome.rows
    if empty := [name for name, count in rows.items() if count == 0]:
        log.warning("snapshot_queries_empty", source=source, queries=empty)
