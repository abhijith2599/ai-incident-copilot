"""`LiveProvider`: answers telemetry queries from the running backends."""

import asyncio
import re
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from datetime import datetime, timedelta
from typing import Final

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
from copilot.engine.telemetry.analysis.series import resample
from copilot.engine.telemetry.analysis.signatures import MIN_SIGNATURE_LEVEL, error_report
from copilot.engine.telemetry.analysis.starts import find_process_starts
from copilot.engine.telemetry.analysis.traces import is_trimmed, matches, slowest_first, summarise
from copilot.engine.telemetry.evidence import CommitDiff, ErrorReport, LogExamples, ServiceEdge
from copilot.engine.telemetry.limits import (
    MAX_LOGS,
    MAX_POINTS,
    MAX_TRACES,
    MIN_STEP_S,
    TRACE_ID_PATTERN,
)
from copilot.engine.telemetry.live.alerts import align_up, read_alerts
from copilot.engine.telemetry.live.coverage import (
    Recording,
    recorded_logs,
    recorded_metrics,
    recorded_spans,
    require_lines,
    require_series,
    require_traces,
)
from copilot.engine.telemetry.live.deadline import in_time
from copilot.engine.telemetry.live.graph import read_graph
from copilot.engine.telemetry.live.logql import is_too_much, line_filter, signature_filter
from copilot.engine.telemetry.live.logs import WindowLines, read_window
from copilot.engine.telemetry.live.reading import read
from copilot.engine.telemetry.live.scan import TraceScan, held_part
from copilot.engine.telemetry.metric_queries import render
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
    UnavailableReason,
)
from copilot.engine.telemetry.service_names import ALL_SERVICES
from copilot.engine.telemetry.sources import LineFilter, TelemetrySources
from copilot.engine.telemetry.sources.timestamps import EPOCH, utc_now

DEADLINE_S: Final = 18.0  # of one call; the tool server gives up after 20
# Reading stops at this share of the deadline, so that there is time to return what was read.
_READING_SHARE: Final = 0.85
# A sample of the graph must not hide a failing call: the time between the two shares is for the failures.
_SAMPLING_SHARE: Final = 0.7
_CHECKING_SHARE: Final = 0.2  # for asking Prometheus whether the recording of other data broke off
_TRACE_ID_RE = re.compile(TRACE_ID_PATTERN)


class LiveProvider:
    """Read-only `TelemetryProvider` over the running system, with the meaning of `SnapshotProvider`.

    It covers the retention of each backend until now; a window that ends in the future is clipped. For traces
    `held_part` finds out how far they go back, because Jaeger keeps only the newest ones in memory. Deploys
    are kept for ever. `live.coverage` moves the start of a window to where its recording began; an answer
    about a recording that broke off later is `truncated`.
    """

    def __init__(
        self,
        sources: TelemetrySources,
        services: AbstractSet[str] = ALL_SERVICES,
        clock: Callable[[], datetime] = utc_now,
        deadline_s: float = DEADLINE_S,
    ) -> None:
        """Answer for `services`; the owner of the sources closes their HTTP client."""
        self.deadline_s = deadline_s
        self._sources = sources
        self._services = services
        self._clock = clock

    @property
    def services(self) -> AbstractSet[str]:
        """The services this provider answers for."""
        return self._services

    @answering
    @in_time
    async def metric_range(
        self, service: str, metric: MetricName, window: TimeWindow, step_s: int | None = 30
    ) -> QueryResult[MetricPoint]:
        """Averages of `metric` over buckets of `step_s` seconds, at least `MIN_STEP_S`.

        Without `step_s`, the values at every full `MIN_STEP_S` of the clock: the same times in every call.
        """
        covered = self._covered(window, service, self._sources.metric_retention)
        covered, is_partial, _ = await recorded_metrics(self._sources, covered)
        promql = render(self._sources.metric_queries[metric], service)
        start = covered.start if step_s is not None else align_up(covered.start)
        found: list[MetricPoint] = []
        if start < covered.end:
            readable = TimeWindow(start=start, end=covered.end)
            found = await read(self._sources.prometheus.range(promql, readable, MIN_STEP_S))
        if not found:
            await require_series(self._sources, promql, self._clock())
        points = found if step_s is None else resample(found, covered.start, step_s)
        return QueryResult.ok(
            points[:MAX_POINTS], len(points) > MAX_POINTS or is_partial, window=if_clipped(covered, window)
        )

    @answering
    @in_time
    async def search_logs(self, service: str, window: TimeWindow, query: LogQuery) -> QueryResult[LogRecord]:
        """Lines from the level up whose message or exception has the case-insensitive literal `contains`."""
        found = await self._find_lines(service, window, query)
        if not query.contains:
            return found
        searched = await read(self._sources.loki.count_by_level(service, found.window or window))
        return found.model_copy(update={"truncated": found.truncated or is_too_much(searched)})

    @answering
    @in_time
    async def log_examples(
        self, service: str, window: TimeWindow, query: LogQuery
    ) -> QueryResult[LogExamples]:
        """Lines of every kind among those that match; `truncated` when some could not be read."""
        where = line_filter(query, self._stop_reading_at())
        covered, lines = await self._lines(service, window, where)
        examples = pick_examples(lines.records, query.limit, lines.counts)
        is_cut = lines.is_cut or (bool(query.contains) and is_too_much(lines.counts))
        return QueryResult.ok([examples], is_cut, window=if_clipped(covered, window))

    @answering
    @in_time
    async def error_signatures(self, service: str, window: TimeWindow) -> QueryResult[ErrorReport]:
        """The groups of the lines at WARN and above; the counts per level are true even if `truncated`."""
        where = signature_filter(MIN_SIGNATURE_LEVEL, self._stop_reading_at())
        covered, lines = await self._lines(service, window, where)
        report, has_more = error_report(lines.records, lines.counts)
        return QueryResult.ok([report], has_more or lines.is_cut, window=if_clipped(covered, window))

    @answering
    @in_time
    async def process_starts(self, service: str, window: TimeWindow) -> QueryResult[datetime]:
        """When the processes of an application service started."""
        return await find_process_starts(self._find_lines, service, window)

    @answering
    @in_time
    async def traces(self, service: str, window: TimeWindow, query: TraceQuery) -> QueryResult[TraceSummary]:
        """Traces that touch `service`, started in the window and match `query`, slowest first.

        With a filter, a trace is missed if its only slow or failing span started more than `LATEST_HIT` after
        the window. A busy window is sampled: the result is then `truncated` and `total` counts the matches in
        the sample.
        """
        covered = self._covered(window, service)
        require_traced(service)
        limit = min(query.limit, MAX_TRACES)
        slowest: list[TraceSummary] = []
        total = 0
        recording, scan = await self._scan(covered, query, self._stop_reading_at())
        async for spans in scan.traces():
            trace = summarise(spans)
            if trace is None or not matches(trace, query) or all(s.service != service for s in spans):
                continue
            total += 1
            slowest = sorted([*slowest, trace], key=slowest_first)[:limit]
        if total == 0 and not scan.truncated:
            await require_traces(self._sources, recording)
        is_cut = scan.truncated or recording.is_partial
        truncated = is_cut or total > limit or any(map(is_trimmed, slowest))
        return QueryResult.ok(slowest, truncated, window=if_clipped(scan.window, window), total=total)

    @answering
    @in_time
    async def trace(self, trace_id: str) -> QueryResult[TraceSummary]:
        """One whole trace, whenever it started."""
        if not _TRACE_ID_RE.fullmatch(trace_id):
            raise NoAnswerError(UnavailableReason.NOT_FOUND)
        trace = summarise(await read(self._sources.jaeger.trace(trace_id)))
        if trace is None:
            raise NoAnswerError(UnavailableReason.NOT_FOUND)
        return QueryResult.ok([trace], is_trimmed(trace))

    @answering
    @in_time
    async def service_graph(self, window: TimeWindow, services: AbstractSet[str]) -> QueryResult[ServiceEdge]:
        """The calls of the traces that started in the window.

        When there is no time for all of them, the result is `truncated` and describes an even sample. Failed
        calls found outside it are `unsampled_errors`.
        """
        stop_sampling_at, stop_at = self._stop_reading_at(_SAMPLING_SHARE), self._stop_reading_at()
        recording, scan = await self._scan(self._covered(window), TraceQuery(), stop_sampling_at)
        graph = await read_graph(scan, stop_at)
        if not scan.seen and not scan.truncated:
            await require_traces(self._sources, recording)
        is_cut = scan.truncated or recording.is_partial
        edges = graph.edges(services, self._services)
        return QueryResult.ok(edges, is_cut, window=if_clipped(scan.window, window))

    @answering
    @in_time
    async def alerts(self, window: TimeWindow) -> QueryResult[Alert]:
        """Alerts whose firing interval overlaps `window`; `truncated` when resolved ones may be missing."""
        covered = self._covered(window, retention=self._sources.metric_retention)
        known, lacks_history = await read(
            read_alerts(self._sources, covered, self._clock(), self._stop_reading_at())
        )
        covered, is_partial, _ = await recorded_spans(self._sources, covered, self._stop_checking_at())
        found = select_alerts(known, covered)
        return QueryResult.ok(found, lacks_history or is_partial, window=if_clipped(covered, window))

    @answering
    @in_time
    async def deploys(self, window: TimeWindow, service: str | None = None) -> QueryResult[DeployMarker]:
        """Deploys inside `window`, optionally for one service (the diff is served by `commit_diff`)."""
        covered = self._covered(window, service)
        history = await read(self._sources.deploys.history())
        return QueryResult.ok(select_deploys(history, covered, service), window=if_clipped(covered, window))

    @answering
    @in_time
    async def commit_diff(self, service: str, commit_sha: str) -> QueryResult[CommitDiff]:
        """The change of a deployed commit, whenever it was deployed."""
        source = self._sources.deploys
        deploy = find_deploy(await read(source.history()), service, commit_sha)
        if deploy.previous_sha is None:
            raise NoAnswerError(UnavailableReason.NOT_FOUND)
        found = await read(source.diff(deploy.previous_sha, deploy.commit_sha))
        return QueryResult.ok([split_diff(found.items[0], service, self._services)], found.truncated)

    def _covered(
        self, window: TimeWindow, service: str | None = None, retention: timedelta | None = None
    ) -> TimeWindow:
        """The part of `window` that is neither in the future nor older than `retention`."""
        now = self._clock()
        coverage = Coverage(now - retention if retention else EPOCH, now, self._services)
        if service is not None:
            coverage.require_service(service)
        return coverage.clip(window)

    async def _find_lines(self, service: str, window: TimeWindow, query: LogQuery) -> QueryResult[LogRecord]:
        """`search_logs` for a text of our own, about whose matches nothing has to be hidden."""
        where = line_filter(query, self._stop_reading_at())
        covered, is_partial, _ = await self._recorded_logs(service, window)
        found = await read(
            self._sources.loki.query(service, covered, min(query.limit, MAX_LOGS), where=where)
        )
        if not found.items and not found.truncated:
            await require_lines(self._sources, service, covered)
        records = sorted(found.items, key=lambda record: (record.ts, record.message, record.trace_id or ""))
        return QueryResult.ok(records, found.truncated or is_partial, window=if_clipped(covered, window))

    async def _lines(
        self, service: str, window: TimeWindow, where: LineFilter
    ) -> tuple[TimeWindow, WindowLines]:
        """The recorded part of `window` and the lines in it, which are cut when the recording is."""
        covered, is_partial, _ = await self._recorded_logs(service, window)
        lines = await read_window(self._sources.loki, service, covered, where)
        if not lines.counts:
            await require_lines(self._sources, service, covered)
        return covered, lines._replace(is_cut=lines.is_cut or is_partial)

    async def _recorded_logs(self, service: str, window: TimeWindow) -> Recording:
        covered = self._covered(window, service, self._sources.log_retention)
        return await recorded_logs(self._sources, self._services, covered, self._stop_checking_at())

    async def _scan(
        self, covered: TimeWindow, query: TraceQuery, deadline: float
    ) -> tuple[Recording, TraceScan]:
        recording = await recorded_spans(self._sources, covered, self._stop_checking_at())
        held = await read(held_part(self._sources.jaeger, recording.window))
        return recording, TraceScan(self._sources.jaeger, held, query, deadline)

    def _stop_checking_at(self) -> float:
        return self._stop_reading_at(_CHECKING_SHARE)

    def _stop_reading_at(self, share: float = _READING_SHARE) -> float:
        """Event loop time after `share` of the deadline, counted from now: call it before reading."""
        return asyncio.get_running_loop().time() + self.deadline_s * share
