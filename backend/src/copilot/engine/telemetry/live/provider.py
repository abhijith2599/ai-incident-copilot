"""`LiveProvider`: answers telemetry queries from the running backends."""

import asyncio
import re
from collections.abc import Awaitable, Callable, Coroutine
from collections.abc import Set as AbstractSet
from datetime import datetime, timedelta
from functools import wraps
from typing import Any, Concatenate, Final

from copilot.core.logging import get_logger
from copilot.engine.telemetry.analysis.alerts import select_alerts
from copilot.engine.telemetry.analysis.answers import (
    Coverage,
    NoAnswerError,
    answering,
    if_clipped,
    require_traced,
    split,
)
from copilot.engine.telemetry.analysis.deploys import find_deploy, select_deploys, split_diff
from copilot.engine.telemetry.analysis.graph import ServiceGraph
from copilot.engine.telemetry.analysis.series import resample
from copilot.engine.telemetry.analysis.signatures import MIN_SIGNATURE_LEVEL, error_report
from copilot.engine.telemetry.analysis.starts import find_process_starts
from copilot.engine.telemetry.analysis.traces import is_trimmed, matches, slowest_first, summarise
from copilot.engine.telemetry.evidence import CommitDiff, ErrorReport, ServiceEdge
from copilot.engine.telemetry.limits import (
    MAX_LOGS,
    MAX_POINTS,
    MAX_TRACES,
    MAX_WINDOW,
    MIN_STEP_S,
    TRACE_ID_PATTERN,
)
from copilot.engine.telemetry.live.logql import line_filter, signature_filter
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
from copilot.engine.telemetry.sources import Fetched, TelemetrySourceError, TelemetrySources
from copilot.engine.telemetry.sources.timestamps import utc_now

RETENTION: Final = timedelta(hours=24)  # of Prometheus and Loki in infra/compose.yaml
LOG_PARTS: Final = 4
MAX_LINES_PER_PART: Final = 3000
DEADLINE_S: Final = 18.0  # of one call; the tool server gives up after 20
# Reading stops at this share of the deadline, so that there is time to return what was read.
_READING_SHARE: Final = 0.85
_LOOKBACK: Final = "present_over_time(({promql})[{minutes}m:1m])"
_TRACE_ID_RE = re.compile(TRACE_ID_PATTERN)

log = get_logger(__name__)


def _in_time[**P, T](
    query: Callable[Concatenate["LiveProvider", P], Awaitable[T]],
) -> Callable[Concatenate["LiveProvider", P], Coroutine[Any, Any, T]]:
    """Give up on a call at the provider's deadline, whatever it is waiting for."""

    @wraps(query)
    async def wrapper(self: "LiveProvider", /, *args: P.args, **kwargs: P.kwargs) -> T:
        try:
            async with asyncio.timeout(self.deadline_s):
                return await query(self, *args, **kwargs)
        except TimeoutError as exc:
            log.warning("telemetry_call_timed_out", call=query.__name__, seconds=self.deadline_s)
            raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE) from exc

    return wrapper


class LiveProvider:
    """Read-only `TelemetryProvider` over the running system, with the meaning of `SnapshotProvider`.

    It covers the time from `RETENTION` ago until now; a window that ends in the future is clipped. Traces go
    back less far, because Jaeger keeps only the newest ones in memory; `held_part` finds out how far.
    Alertmanager forgets an alert once it is resolved, so `alerts` knows only those that still fire.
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
    @_in_time
    async def metric_range(
        self, service: str, metric: MetricName, window: TimeWindow, step_s: int = 30
    ) -> QueryResult[MetricPoint]:
        """Averages of `metric` over buckets of `step_s` seconds, at least `MIN_STEP_S`."""
        covered = self._covered(window, service)
        promql = render(self._sources.metric_queries[metric], service)
        found = await _read(self._sources.prometheus.range(promql, covered, MIN_STEP_S))
        if not found and not await self._has_series(promql):
            raise NoAnswerError(UnavailableReason.NO_SUCH_SERIES)
        points = resample(found, covered.start, step_s)
        return QueryResult.ok(
            points[:MAX_POINTS], len(points) > MAX_POINTS, window=if_clipped(covered, window)
        )

    @answering
    @_in_time
    async def search_logs(self, service: str, window: TimeWindow, query: LogQuery) -> QueryResult[LogRecord]:
        """Lines from the level up whose message or exception has the case-insensitive literal `contains`."""
        covered = self._covered(window, service)
        limit = min(query.limit, MAX_LOGS)
        where = line_filter(query, self._stop_reading_at())
        found = await _read(self._sources.loki.query(service, covered, limit, where=where))
        if not found.items and not found.truncated:
            await self._require_lines(service, covered)
        records = sorted(found.items, key=lambda record: (record.ts, record.message, record.trace_id or ""))
        return QueryResult.ok(records, found.truncated, window=if_clipped(covered, window))

    @answering
    @_in_time
    async def error_signatures(self, service: str, window: TimeWindow) -> QueryResult[ErrorReport]:
        """The groups of the lines at WARN and above, and the line count of each level.

        The window is read in `LOG_PARTS` parts at once. When a part holds more than `MAX_LINES_PER_PART`
        such lines, or cannot be read in time, the rest is grouped and the result is `truncated`; the counts
        per level stay true.
        """
        covered = self._covered(window, service)
        loki = self._sources.loki
        where = signature_filter(MIN_SIGNATURE_LEVEL, self._stop_reading_at())
        parts = [
            loki.query(service, part, MAX_LINES_PER_PART, where=where) for part in split(covered, LOG_PARTS)
        ]
        counts, results = await _read(
            asyncio.gather(
                loki.count_by_level(service, covered), asyncio.gather(*parts, return_exceptions=True)
            )
        )
        read = [result for result in results if isinstance(result, Fetched)]
        if unexpected := [r for r in results if not isinstance(r, Fetched | TelemetrySourceError)]:
            raise unexpected[0]
        if not read:
            raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE)
        if not counts:
            await self._require_lines(service, covered)
        report, has_more = error_report((record for part in read for record in part.items), counts)
        is_cut = has_more or len(read) < len(parts) or any(part.truncated for part in read)
        return QueryResult.ok([report], is_cut, window=if_clipped(covered, window))

    @answering
    @_in_time
    async def process_starts(self, service: str, window: TimeWindow) -> QueryResult[datetime]:
        """When the processes of an application service started."""
        return await find_process_starts(self.search_logs, service, window)

    @answering
    @_in_time
    async def traces(self, service: str, window: TimeWindow, query: TraceQuery) -> QueryResult[TraceSummary]:
        """Traces that touch `service`, started in the window and match `query`, slowest first.

        A busy window is sampled: the result is then `truncated` and `total` counts the matches in the sample.
        """
        covered = self._covered(window, service)
        require_traced(service)
        limit = min(query.limit, MAX_TRACES)
        slowest: list[TraceSummary] = []
        total = 0
        try:
            scan = await self._scan(covered, query)
            async for spans in scan.traces():
                trace = summarise(spans)
                if trace is None or not matches(trace, query) or all(s.service != service for s in spans):
                    continue
                total += 1
                slowest = sorted([*slowest, trace], key=slowest_first)[:limit]
        except TelemetrySourceError as exc:
            raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE) from exc
        truncated = scan.truncated or total > limit or any(map(is_trimmed, slowest))
        return QueryResult.ok(slowest, truncated, window=if_clipped(scan.window, window), total=total)

    @answering
    @_in_time
    async def trace(self, trace_id: str) -> QueryResult[TraceSummary]:
        """One whole trace, whenever it started."""
        if not _TRACE_ID_RE.fullmatch(trace_id):
            raise NoAnswerError(UnavailableReason.NOT_FOUND)
        trace = summarise(await _read(self._sources.jaeger.trace(trace_id)))
        if trace is None:
            raise NoAnswerError(UnavailableReason.NOT_FOUND)
        return QueryResult.ok([trace], is_trimmed(trace))

    @answering
    @_in_time
    async def service_graph(self, window: TimeWindow, services: AbstractSet[str]) -> QueryResult[ServiceEdge]:
        """The calls of the traces that started in the window, or of a sample when `truncated`."""
        covered = self._covered(window)
        graph = ServiceGraph()
        try:
            scan = await self._scan(covered, TraceQuery())
            async for spans in scan.traces():
                graph.add(spans)
        except TelemetrySourceError as exc:
            raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE) from exc
        edges = graph.edges(services, self._services)
        return QueryResult.ok(edges, scan.truncated, window=if_clipped(scan.window, window))

    @answering
    @_in_time
    async def alerts(self, window: TimeWindow) -> QueryResult[Alert]:
        """Alerts that are still firing and whose firing interval overlaps `window`."""
        covered = self._covered(window)
        current = await _read(self._sources.alertmanager.current())
        return QueryResult.ok(select_alerts(current, covered), window=if_clipped(covered, window))

    @answering
    @_in_time
    async def deploys(self, window: TimeWindow, service: str | None = None) -> QueryResult[DeployMarker]:
        """Deploys inside `window`, optionally for one service (the diff is served by `commit_diff`)."""
        covered = self._covered(window, service)
        history = await _read(self._sources.deploys.history())
        return QueryResult.ok(select_deploys(history, covered, service), window=if_clipped(covered, window))

    @answering
    @_in_time
    async def commit_diff(self, service: str, commit_sha: str) -> QueryResult[CommitDiff]:
        """The change of a deployed commit, whenever it was deployed."""
        source = self._sources.deploys
        deploy = find_deploy(await _read(source.history()), service, commit_sha)
        if deploy.previous_sha is None:
            raise NoAnswerError(UnavailableReason.NOT_FOUND)
        found = await _read(source.diff(deploy.previous_sha, deploy.commit_sha))
        return QueryResult.ok([split_diff(found.items[0], service, self._services)], found.truncated)

    def _covered(self, window: TimeWindow, service: str | None = None) -> TimeWindow:
        now = self._clock()
        coverage = Coverage(now - RETENTION, now, self._services)
        if service is not None:
            coverage.require_service(service)
        return coverage.clip(window)

    async def _scan(self, covered: TimeWindow, query: TraceQuery) -> TraceScan:
        stop_at = self._stop_reading_at()
        held = await held_part(self._sources.jaeger, covered)
        return TraceScan(self._sources.jaeger, held, query, stop_at)

    def _stop_reading_at(self) -> float:
        return asyncio.get_running_loop().time() + self.deadline_s * _READING_SHARE

    async def _require_lines(self, service: str, covered: TimeWindow) -> None:
        """Tell a silent service from one whose logs are not collected at all.

        It looks as far back as a snapshot reaches. Redis, for example, only ever logs its own start.
        """
        recent = TimeWindow(start=covered.end - MAX_WINDOW, end=covered.end)
        if not await _read(self._sources.loki.count_by_level(service, recent)):
            raise NoAnswerError(UnavailableReason.NO_SUCH_SERIES)

    async def _has_series(self, promql: str) -> bool:
        """Whether the query had a value at any time, NaN included, within the retention."""
        now = self._clock()
        lookback = _LOOKBACK.format(promql=promql, minutes=RETENTION // timedelta(minutes=1))
        latest = TimeWindow(start=now - timedelta(seconds=MIN_STEP_S), end=now)
        return bool(await _read(self._sources.prometheus.range(lookback, latest, MIN_STEP_S)))


async def _read[T](query: Awaitable[T]) -> T:
    """The answer of a source; its log says why it failed, the agent only learns that it did."""
    try:
        return await query
    except TelemetrySourceError as exc:
        raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE) from exc
