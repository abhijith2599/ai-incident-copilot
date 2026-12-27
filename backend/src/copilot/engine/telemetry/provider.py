"""The contract every telemetry backend implements."""

from collections.abc import Set as AbstractSet
from datetime import datetime
from typing import Protocol, runtime_checkable

from copilot.engine.telemetry.evidence import CommitDiff, ErrorReport, LogExamples, ServiceEdge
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


@runtime_checkable
class TelemetryProvider(Protocol):
    """Read-only telemetry queries. Windows are absolute UTC, half-open, and every result is capped.

    An unknown service, a window without any coverage, a source that cannot be read and a kind of data the
    service never sends (spans of a database, logs nobody collects) are `unavailable`.
    """

    @property
    def services(self) -> AbstractSet[str]:
        """Every service of the system, so that a caller who may see fewer can be kept from the others."""
        ...

    async def metric_range(
        self, service: str, metric: MetricName, window: TimeWindow, step_s: int | None = 30
    ) -> QueryResult[MetricPoint]:
        """Averages of `metric` over `step_s` seconds, each at the start of its bucket.

        Without `step_s`, the samples with the time they were taken. `unavailable` if the service has no such
        series.
        """
        ...

    async def search_logs(self, service: str, window: TimeWindow, query: LogQuery) -> QueryResult[LogRecord]:
        """Log lines of `service` matching `query`, oldest first."""
        ...

    async def log_examples(
        self, service: str, window: TimeWindow, query: LogQuery
    ) -> QueryResult[LogExamples]:
        """One set of up to `query.limit` matching lines, chosen from the whole window by `pick_examples`.

        `truncated` means that not every matching line could be read, so a kind may be missing.
        """
        ...

    async def error_signatures(self, service: str, window: TimeWindow) -> QueryResult[ErrorReport]:
        """One report that groups every line at WARN and above."""
        ...

    async def process_starts(self, service: str, window: TimeWindow) -> QueryResult[datetime]:
        """When processes of `service` started: also after a plain restart, which no metric shows."""
        ...

    async def traces(self, service: str, window: TimeWindow, query: TraceQuery) -> QueryResult[TraceSummary]:
        """Traces that touch `service` and match `query`, slowest first; `total` counts all matches."""
        ...

    async def trace(self, trace_id: str) -> QueryResult[TraceSummary]:
        """One whole trace."""
        ...

    async def service_graph(self, window: TimeWindow, services: AbstractSet[str]) -> QueryResult[ServiceEdge]:
        """Who called whom in every trace of `window`, limited to `services`."""
        ...

    async def alerts(self, window: TimeWindow) -> QueryResult[Alert]:
        """Alerts active during `window`."""
        ...

    async def deploys(self, window: TimeWindow, service: str | None = None) -> QueryResult[DeployMarker]:
        """Deploys inside `window`, optionally for one service."""
        ...

    async def commit_diff(self, service: str, commit_sha: str) -> QueryResult[CommitDiff]:
        """What a deployed commit changed, by full sha or by a prefix of at least 7 characters.

        Only commits deployed for `service` are found. A first deploy is `not_found`: it has no previous
        commit to compare with, and showing the whole code base as a change would mislead.
        """
        ...
