"""Telemetry access for the agent: the provider contract, its query models and result caps."""

from copilot.engine.telemetry.evidence import (
    CommitDiff,
    ErrorReport,
    ErrorSignature,
    LogExamples,
    ServiceEdge,
)
from copilot.engine.telemetry.models import (
    Alert,
    CallGap,
    DeployMarker,
    FailingSpan,
    IncidentId,
    LogLevel,
    LogQuery,
    LogRecord,
    MetricName,
    MetricPoint,
    QueryResult,
    Span,
    TimeWindow,
    TraceQuery,
    TraceSummary,
    UnavailableReason,
)
from copilot.engine.telemetry.provider import TelemetryProvider

__all__ = [
    "Alert",
    "CallGap",
    "CommitDiff",
    "DeployMarker",
    "ErrorReport",
    "ErrorSignature",
    "FailingSpan",
    "IncidentId",
    "LogExamples",
    "LogLevel",
    "LogQuery",
    "LogRecord",
    "MetricName",
    "MetricPoint",
    "QueryResult",
    "ServiceEdge",
    "Span",
    "TelemetryProvider",
    "TimeWindow",
    "TraceQuery",
    "TraceSummary",
    "UnavailableReason",
]
