"""`SnapshotProvider`: answers telemetry queries from a snapshot directory using DuckDB over Parquet."""

import re
from collections import Counter
from collections.abc import Iterator
from collections.abc import Set as AbstractSet
from datetime import datetime
from functools import partial
from itertools import groupby, islice
from operator import itemgetter
from pathlib import Path
from typing import Final, Self

from pydantic import TypeAdapter

from copilot.core.logging import get_logger
from copilot.engine.telemetry.analysis.alerts import select_alerts
from copilot.engine.telemetry.analysis.answers import (
    Coverage,
    NoAnswerError,
    answering,
    if_clipped,
    require_traced,
)
from copilot.engine.telemetry.analysis.deploys import find_deploy, select_deploys, split_diff
from copilot.engine.telemetry.analysis.examples import pick_examples
from copilot.engine.telemetry.analysis.graph import ServiceGraph
from copilot.engine.telemetry.analysis.series import resample
from copilot.engine.telemetry.analysis.signatures import MIN_SIGNATURE_LEVEL, error_report
from copilot.engine.telemetry.analysis.starts import find_process_starts
from copilot.engine.telemetry.analysis.traces import NOISE_OPERATION_SUFFIXES, NOISE_STATEMENT, is_trimmed
from copilot.engine.telemetry.evidence import CommitDiff, ErrorReport, LogExamples, ServiceEdge
from copilot.engine.telemetry.limits import (
    MAX_ANALYSED_SPANS,
    MAX_LOGS,
    MAX_POINTS,
    MAX_TRACES,
    TRACE_ID_PATTERN,
    TRUNCATION_MARK,
)
from copilot.engine.telemetry.models import (
    Alert,
    DeployMarker,
    LogLevel,
    LogQuery,
    LogRecord,
    MetricName,
    MetricPoint,
    QueryResult,
    TimeWindow,
    TraceQuery,
    TraceSummary,
    UnavailableReason,
)
from copilot.engine.telemetry.snapshot import queries, rows
from copilot.engine.telemetry.snapshot.errors import SnapshotFormatError, SnapshotLeakError
from copilot.engine.telemetry.snapshot.format import (
    MANIFEST_NAME,
    DeployEntry,
    SnapshotLayout,
    SnapshotManifest,
    Source,
    read_manifest,
    verify_hashes,
)
from copilot.engine.telemetry.snapshot.leakage import find_snapshot_leaks
from copilot.engine.telemetry.snapshot.store import DEFAULT_MEMORY_LIMIT, ParquetStore

_TRACE_ID_RE = re.compile(TRACE_ID_PATTERN)
_ALERTS: Final = TypeAdapter(list[Alert])
_DEPLOYS: Final = TypeAdapter(list[DeployEntry])
_NOISE: Final = (*NOISE_OPERATION_SUFFIXES, NOISE_STATEMENT)

log = get_logger(__name__)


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
        self._store = ParquetStore(memory_limit)
        self._services = frozenset(manifest.services)
        self._coverage = Coverage(manifest.window.start, manifest.window.end, self._services)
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
        # An access token names the incident, and the directory is found by that name.
        if manifest.incident_id != snapshot_dir.resolve().name:
            raise SnapshotFormatError(f"{MANIFEST_NAME}: incident_id is not the directory name")
        verify_hashes(layout, manifest)
        _raise_if_leaky(snapshot_dir)
        return cls(layout, manifest, memory_limit)

    @property
    def services(self) -> AbstractSet[str]:
        """The services named in the manifest."""
        return self._services

    @answering
    async def metric_range(
        self, service: str, metric: MetricName, window: TimeWindow, step_s: int | None = 30
    ) -> QueryResult[MetricPoint]:
        """Averages of `metric` over buckets of `step_s` seconds, or the raw samples without `step_s`."""
        file = self._file("metrics")
        covered = self._covered(window, service)
        series = (file, service, metric.value)
        found = await self._store.fetch(queries.METRIC_SAMPLES, *series, covered.start, covered.end)
        if not found and not await self._store.fetch(queries.HAS_SERIES, *series):
            raise NoAnswerError(UnavailableReason.NO_SUCH_SERIES)
        samples = [rows.to_metric_point(row) for row in found]
        points = samples if step_s is None else resample(samples, covered.start, step_s)
        return QueryResult.ok(
            points[:MAX_POINTS], len(points) > MAX_POINTS, window=if_clipped(covered, window)
        )

    @answering
    async def search_logs(self, service: str, window: TimeWindow, query: LogQuery) -> QueryResult[LogRecord]:
        """Lines from the level up whose message or exception has the case-insensitive literal `contains`."""
        file = self._file("logs")
        covered = self._covered(window, service)
        limit = min(query.limit, MAX_LOGS)
        found = await self._store.read(
            lambda lines: list(islice(rows.to_matching_records(lines, query), limit + 1)),
            queries.SEARCH_LOGS,
            file,
            service,
            covered.start,
            covered.end,
            *rows.log_filters(query),
            None if query.contains else limit + 1,  # raw matches must not count, see `analysis.search`
        )
        if not found:
            await self._require_lines(service)
        return QueryResult.ok(found[:limit], len(found) > limit, window=if_clipped(covered, window))

    @answering
    async def log_examples(
        self, service: str, window: TimeWindow, query: LogQuery
    ) -> QueryResult[LogExamples]:
        """Lines of every kind among all that match, and the line count of each level."""
        file = self._file("logs")
        covered = self._covered(window, service)
        scope = (file, service, covered.start, covered.end)
        counts = await self._count_levels(*scope)
        examples = await self._store.read(
            lambda found: pick_examples(rows.to_matching_records(found, query), query.limit, counts),
            queries.MATCHING_LINES,
            *scope,
            *rows.log_filters(query),
        )
        return QueryResult.ok([examples], window=if_clipped(covered, window))

    @answering
    async def error_signatures(self, service: str, window: TimeWindow) -> QueryResult[ErrorReport]:
        """The groups of every line at WARN and above, and the line count of each level."""
        scope = (self._file("logs"), service)
        covered = self._covered(window, service)
        period = (covered.start, covered.end)
        counts = await self._count_levels(*scope, *period)
        report, truncated = await self._store.read(
            lambda found: error_report(map(rows.to_log_record, found), counts),
            queries.LINES_AT_LEVELS,
            *scope,
            *period,
            rows.level_spellings(MIN_SIGNATURE_LEVEL),
        )
        return QueryResult.ok([report], truncated, window=if_clipped(covered, window))

    @answering
    async def process_starts(self, service: str, window: TimeWindow) -> QueryResult[datetime]:
        """When the processes of an application service started."""
        return await find_process_starts(self.search_logs, service, window)

    @answering
    async def traces(self, service: str, window: TimeWindow, query: TraceQuery) -> QueryResult[TraceSummary]:
        """Traces that touch `service`, started in the window and match `query`, slowest first."""
        file = self._file("spans")
        covered = self._covered(window, service)
        require_traced(service)
        filters = (query.min_duration_ms, query.min_duration_ms, query.errors_only)
        limit = min(query.limit, MAX_TRACES)
        found = await self._store.fetch(
            queries.TRACE_IDS, file, *_NOISE, service, covered.start, covered.end, *filters, limit
        )
        total = found[0][1] if found else 0
        summaries = await self._summaries([row[0] for row in found])
        truncated = total > limit or any(map(is_trimmed, summaries))
        return QueryResult.ok(summaries, truncated, window=if_clipped(covered, window), total=total)

    @answering
    async def trace(self, trace_id: str) -> QueryResult[TraceSummary]:
        """One whole trace, whenever it started."""
        self._file("spans")
        summaries = await self._summaries([trace_id]) if _TRACE_ID_RE.fullmatch(trace_id) else []
        if not summaries:
            raise NoAnswerError(UnavailableReason.NOT_FOUND)
        return QueryResult.ok(summaries, is_trimmed(summaries[0]))

    @answering
    async def service_graph(self, window: TimeWindow, services: AbstractSet[str]) -> QueryResult[ServiceEdge]:
        """The calls of every trace that started in the window."""
        file = self._file("spans")
        covered = self._covered(window)
        graph = await self._store.read(
            _to_graph, queries.SPANS_IN_WINDOW, file, *_NOISE, covered.start, covered.end
        )
        return QueryResult.ok(graph.edges(services, self._services), window=if_clipped(covered, window))

    @answering
    async def alerts(self, window: TimeWindow) -> QueryResult[Alert]:
        """Alerts whose firing interval overlaps `window`."""
        self._file("alerts")
        covered = self._covered(window)
        return QueryResult.ok(select_alerts(self._alerts, covered), window=if_clipped(covered, window))

    @answering
    async def deploys(self, window: TimeWindow, service: str | None = None) -> QueryResult[DeployMarker]:
        """Deploys inside `window`, optionally for one service (the diff is served by `commit_diff`)."""
        self._file("deploys")
        covered = self._covered(window, service)
        found = select_deploys(self._deploys, covered, service)
        markers = [DeployMarker(**deploy.model_dump(exclude={"diff"})) for deploy in found]
        return QueryResult.ok(markers, window=if_clipped(covered, window))

    @answering
    async def commit_diff(self, service: str, commit_sha: str) -> QueryResult[CommitDiff]:
        """The change recorded for a deployed commit."""
        self._file("deploys")
        diff = find_deploy(self._deploys, service, commit_sha).diff
        if diff is None:
            raise NoAnswerError(UnavailableReason.NOT_FOUND)
        return QueryResult.ok([split_diff(diff, service, self._services)], diff.endswith(TRUNCATION_MARK))

    async def _summaries(self, trace_ids: list[str]) -> list[TraceSummary]:
        """The traces that exist, in the order of `trace_ids`."""
        scope = (self._file("spans"), *_NOISE, trace_ids)
        totals = rows.to_trace_totals(await self._store.fetch(queries.SPAN_COUNTS, *scope))
        reader = partial(rows.to_trace_summaries, totals)
        found = await self._store.read(reader, queries.SPANS_OF_TRACES, *scope, MAX_ANALYSED_SPANS)
        return [found[trace_id] for trace_id in trace_ids if trace_id in found]

    async def _require_lines(self, service: str) -> None:
        """Tell a silent service from one whose logs are not collected at all."""
        if not await self._store.fetch(queries.HAS_LINES, self._file("logs"), service):
            raise NoAnswerError(UnavailableReason.NO_SUCH_SERIES)

    async def _count_levels(
        self, file: Path, service: str, start: datetime, end: datetime
    ) -> Counter[LogLevel]:
        counts = rows.to_level_counts(
            await self._store.fetch(queries.LEVEL_COUNTS, file, service, start, end)
        )
        if not counts:
            await self._require_lines(service)
        return counts

    def _covered(self, window: TimeWindow, service: str | None = None) -> TimeWindow:
        if service is not None:
            self._coverage.require_service(service)
        return self._coverage.clip(window)

    def _file(self, source: Source) -> Path:
        if self.manifest.sources[source] != "ok":
            log.info("snapshot_source_missing", source=source, incident_id=self.manifest.incident_id)
            raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE)
        return self.layout.path_for(source)


def _to_graph(found: Iterator[rows.Row]) -> ServiceGraph:
    graph = ServiceGraph()
    for _, trace_rows in groupby(found, key=itemgetter(0)):
        graph.add(map(rows.to_span, trace_rows))
    return graph


def _raise_if_leaky(snapshot_dir: Path) -> None:
    leaks = find_snapshot_leaks(snapshot_dir)
    if leaks:
        raise SnapshotLeakError("; ".join(leaks))


def _load[T](path: Path, adapter: TypeAdapter[list[T]]) -> list[T]:
    return adapter.validate_json(path.read_bytes())
