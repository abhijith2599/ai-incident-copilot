"""A provider that returns whatever a test puts in, to feed the tools with data no real system would hold."""

from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from datetime import datetime
from typing import Any

from copilot.engine.telemetry import (
    Alert,
    CommitDiff,
    DeployMarker,
    ErrorReport,
    LogExamples,
    LogLevel,
    LogQuery,
    LogRecord,
    MetricName,
    MetricPoint,
    QueryResult,
    ServiceEdge,
    TimeWindow,
    TraceQuery,
    TraceSummary,
    UnavailableReason,
)
from copilot.engine.telemetry.analysis.examples import pick_examples

SERVICES = frozenset({"gateway", "orders", "payments", "inventory", "shoplite-redis"})


def examples(records: Sequence[LogRecord], *, truncated: bool = False, **lines: int) -> QueryResult[Any]:
    """What a provider says about `records`; `lines` are the counts per level."""
    counts = {LogLevel(level): count for level, count in lines.items()}
    return QueryResult.ok([pick_examples(records, 50, counts)], truncated)


UNKNOWN: QueryResult[Any] = QueryResult[Any].unavailable(UnavailableReason.NO_SUCH_SERIES)


class StubProvider:
    """Every answer is a keyword argument; the others are unavailable. `asked` holds the last arguments."""

    services: AbstractSet[str] = SERVICES

    def __init__(self, **answers: QueryResult[Any]) -> None:
        self._answers = answers
        self.asked: dict[str, tuple[Any, ...]] = {}

    def _answer(self, name: str, *arguments: Any) -> QueryResult[Any]:
        self.asked[name] = arguments
        return self._answers.get(name, UNKNOWN)

    async def metric_range(
        self, service: str, metric: MetricName, window: TimeWindow, step_s: int | None = 30
    ) -> QueryResult[MetricPoint]:
        return self._answer("metric_range", service, metric, window, step_s)

    async def search_logs(self, service: str, window: TimeWindow, query: LogQuery) -> QueryResult[LogRecord]:
        return self._answer("search_logs", service, window, query)

    async def log_examples(
        self, service: str, window: TimeWindow, query: LogQuery
    ) -> QueryResult[LogExamples]:
        return self._answer("log_examples", service, window, query)

    async def error_signatures(self, service: str, window: TimeWindow) -> QueryResult[ErrorReport]:
        return self._answer("error_signatures", service, window)

    async def process_starts(self, service: str, window: TimeWindow) -> QueryResult[datetime]:
        return self._answer("process_starts", service, window)

    async def traces(self, service: str, window: TimeWindow, query: TraceQuery) -> QueryResult[TraceSummary]:
        return self._answer("traces", service, window, query)

    async def trace(self, trace_id: str) -> QueryResult[TraceSummary]:
        return self._answer("trace", trace_id)

    async def service_graph(self, window: TimeWindow, services: AbstractSet[str]) -> QueryResult[ServiceEdge]:
        return self._answer("service_graph", window, services)

    async def alerts(self, window: TimeWindow) -> QueryResult[Alert]:
        return self._answer("alerts", window)

    async def deploys(self, window: TimeWindow, service: str | None = None) -> QueryResult[DeployMarker]:
        return self._answer("deploys", window, service)

    async def commit_diff(self, service: str, commit_sha: str) -> QueryResult[CommitDiff]:
        return self._answer("commit_diff", service, commit_sha)
