"""The contract every telemetry backend implements (snapshot files now, live services later)."""

from typing import Protocol, runtime_checkable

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
    """Read-only telemetry queries. Windows are absolute UTC and every result is capped."""

    async def metric_range(
        self, service: str, metric: MetricName, window: TimeWindow, step_s: int = 30
    ) -> QueryResult[MetricPoint]:
        """Samples of `metric` for `service`, resampled to `step_s` seconds."""
        ...

    async def search_logs(self, service: str, window: TimeWindow, query: LogQuery) -> QueryResult[LogRecord]:
        """Log lines of `service` matching `query`, oldest first."""
        ...

    async def traces(self, service: str, window: TimeWindow, query: TraceQuery) -> QueryResult[TraceSummary]:
        """Traces that touch `service` and match `query`."""
        ...

    async def alerts(self, window: TimeWindow) -> QueryResult[Alert]:
        """Alerts active during `window`."""
        ...

    async def deploys(self, window: TimeWindow, service: str | None = None) -> QueryResult[DeployMarker]:
        """Deploys in `window`, optionally for one service."""
        ...

    async def commit_diff(self, commit_sha: str) -> QueryResult[str]:
        """The capped diff of a deployed commit."""
        ...
