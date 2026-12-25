"""`SnapshotProvider`: answers telemetry queries from a snapshot directory using DuckDB over Parquet."""

import asyncio
import threading
from pathlib import Path
from typing import Any, Self

import duckdb
import pyarrow.compute as pc
import pyarrow.parquet as pq
from pydantic import TypeAdapter

from copilot.engine.telemetry.limits import MAX_LOGS, MAX_POINTS, MAX_SPANS_PER_TRACE, MAX_TRACES, MIN_STEP_S
from copilot.engine.telemetry.models import (
    Alert,
    DeployMarker,
    LogQuery,
    LogRecord,
    MetricName,
    MetricPoint,
    QueryResult,
    TimeWindow,
    TraceQuery,
    TraceSummary,
)
from copilot.engine.telemetry.snapshot import queries, rows
from copilot.engine.telemetry.snapshot.errors import SnapshotFormatError, SnapshotLeakError
from copilot.engine.telemetry.snapshot.format import (
    DeployEntry,
    SnapshotLayout,
    SnapshotManifest,
    Source,
    read_manifest,
    verify_hashes,
)
from copilot.engine.telemetry.snapshot.leakage import find_snapshot_leaks

DEFAULT_MEMORY_LIMIT = "1GB"
_MAX_CONCURRENT_QUERIES = 2
_query_slots = threading.BoundedSemaphore(_MAX_CONCURRENT_QUERIES)
_DUCKDB_THREADS = 2
_ALERTS = TypeAdapter(list[Alert])
_DEPLOYS = TypeAdapter(list[DeployEntry])


class SnapshotProvider:
    """Read-only `TelemetryProvider` over one validated snapshot.

    Files are verified once, in `open`; later changes on disk are not detected. Alerts and deploys are loaded
    into memory and returned uncapped on purpose: the exporter bounds them (one alert and a few deploys per
    incident), and the plan defines no cap for them.
    """

    def __init__(self, layout: SnapshotLayout, manifest: SnapshotManifest, memory_limit: str) -> None:
        """Use `open` instead; it validates the snapshot first."""
        self.layout = layout
        self.manifest = manifest
        self._memory_limit = memory_limit
        self._has_metrics = manifest.sources["metrics"] == "ok" and _has_known_metric(layout.metrics)
        self._alerts = _load(layout.alerts, _ALERTS) if manifest.sources["alerts"] == "ok" else []
        self._deploys = _load(layout.deploys, _DEPLOYS) if manifest.sources["deploys"] == "ok" else []

    @classmethod
    def open(cls, snapshot_dir: Path, memory_limit: str = DEFAULT_MEMORY_LIMIT) -> Self:
        """Validate the manifest, every checksum and the leakage guard, then return the provider."""
        layout = SnapshotLayout(snapshot_dir)
        try:
            manifest = read_manifest(layout)
        except SnapshotFormatError:
            _raise_if_leaky(snapshot_dir)  # a leaked field fails manifest parsing; report it as a leak
            raise
        verify_hashes(layout, manifest)
        _raise_if_leaky(snapshot_dir)
        return cls(layout, manifest, memory_limit)

    async def metric_range(
        self, service: str, metric: MetricName, window: TimeWindow, step_s: int = 30
    ) -> QueryResult[MetricPoint]:
        """Samples of `metric`, averaged into buckets of at least `MIN_STEP_S` seconds.

        A file holding no `MetricName` at all (unmapped raw names) is `unavailable`, not an empty series.
        """
        if missing := self._missing("metrics"):
            return missing
        if not self._has_metrics:
            return QueryResult.unavailable("no known metric names in snapshot")
        clipped = self._clip(window)
        if clipped is None:
            return QueryResult.ok([])
        params = [
            max(step_s, MIN_STEP_S),
            self.manifest.window.start,
            self._file("metrics"),
            service,
            metric.value,
            clipped.start,
            clipped.end,
            MAX_POINTS + 1,
        ]
        found = await self._run(queries.METRIC_RANGE, params)
        return QueryResult.ok([rows.to_metric_point(r) for r in found[:MAX_POINTS]], len(found) > MAX_POINTS)

    async def search_logs(self, service: str, window: TimeWindow, query: LogQuery) -> QueryResult[LogRecord]:
        """Log lines matching the level and the case-insensitive literal `contains`, oldest first."""
        clipped = self._clip(window)
        if (missing := self._missing("logs")) or clipped is None:
            return missing or QueryResult.ok([])
        level = rows.level_spellings(query.level) if query.level else None
        params = [
            self._file("logs"),
            service,
            clipped.start,
            clipped.end,
            level,
            level,
            query.contains,
            query.contains,
            min(query.limit, MAX_LOGS) + 1,
        ]
        found = await self._run(queries.SEARCH_LOGS, params)
        limit = min(query.limit, MAX_LOGS)
        return QueryResult.ok([rows.to_log_record(r) for r in found[:limit]], len(found) > limit)

    async def traces(self, service: str, window: TimeWindow, query: TraceQuery) -> QueryResult[TraceSummary]:
        """Traces that touch `service`, started in the window and matching `query`."""
        clipped = self._clip(window)
        if (missing := self._missing("spans")) or clipped is None:
            return missing or QueryResult.ok([])
        limit = min(query.limit, MAX_TRACES)
        file = self._file("spans")
        id_params = [file, service, clipped.start, clipped.end, query.min_duration_ms]
        id_params += [query.min_duration_ms, query.errors_only, limit + 1]
        ids = [r[0] for r in await self._run(queries.TRACE_IDS, id_params)]
        span_rows = await self._run(queries.SPANS_OF_TRACES, [file, ids[:limit], MAX_SPANS_PER_TRACE])
        summaries, trimmed = rows.to_trace_summaries(ids[:limit], span_rows)
        return QueryResult.ok(summaries, truncated=len(ids) > limit or trimmed)

    async def alerts(self, window: TimeWindow) -> QueryResult[Alert]:
        """Alerts whose firing interval overlaps `window`."""
        if missing := self._missing("alerts"):
            return missing
        active = [
            a for a in self._alerts if a.starts_at < window.end and (a.ends_at or window.end) > window.start
        ]
        return QueryResult.ok(active)

    async def deploys(self, window: TimeWindow, service: str | None = None) -> QueryResult[DeployMarker]:
        """Deploys inside `window`, optionally for one service (the diff is served by `commit_diff`)."""
        if missing := self._missing("deploys"):
            return missing
        hits = [d for d in self._deploys if window.start <= d.deployed_at < window.end]
        markers = [
            DeployMarker(**d.model_dump(exclude={"diff"})) for d in hits if service in (None, d.service)
        ]
        return QueryResult.ok(markers)

    async def commit_diff(self, commit_sha: str) -> QueryResult[str]:
        """The diff recorded for a deployed commit."""
        if missing := self._missing("deploys"):
            return missing
        for deploy in self._deploys:
            if deploy.commit_sha == commit_sha and deploy.diff is not None:
                return QueryResult.ok([deploy.diff])
        return QueryResult.unavailable(f"no diff recorded for commit {commit_sha}")

    def _clip(self, window: TimeWindow) -> TimeWindow | None:
        start = max(window.start, self.manifest.window.start)
        end = min(window.end, self.manifest.window.end)
        return TimeWindow(start=start, end=end) if end > start else None

    def _missing(self, source: Source) -> QueryResult[Any] | None:
        if self.manifest.sources[source] == "ok":
            return None
        return QueryResult.unavailable(f"{source} not in snapshot")

    def _file(self, source: Source) -> str:
        return str(self.layout.path_for(source))

    async def _run(self, sql: str, params: list[Any]) -> list[rows.Row]:
        return await asyncio.to_thread(self._execute, sql, params)

    def _execute(self, sql: str, params: list[Any]) -> list[rows.Row]:
        config: dict[str, str | bool | int | float | list[str]] = {
            "memory_limit": self._memory_limit,
            "threads": _DUCKDB_THREADS,
        }
        with _query_slots:  # bounds total DuckDB memory across concurrent queries
            connection = duckdb.connect(":memory:", config=config)
            try:
                return connection.execute(sql, params).fetchall()
            finally:
                connection.close()


def _has_known_metric(path: Path) -> bool:
    names = pc.unique(pq.read_table(path, columns=["metric"])["metric"]).to_pylist()
    return not set(names).isdisjoint(MetricName)


def _raise_if_leaky(snapshot_dir: Path) -> None:
    leaks = find_snapshot_leaks(snapshot_dir)
    if leaks:
        raise SnapshotLeakError("; ".join(leaks))


def _load[T](path: Path, adapter: TypeAdapter[list[T]]) -> list[T]:
    return adapter.validate_json(path.read_bytes())
