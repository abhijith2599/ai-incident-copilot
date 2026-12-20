"""Telemetry access for the agent: the provider contract, its query models and result caps."""

from copilot.engine.telemetry.models import (
    Alert,
    DeployMarker,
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
)
from copilot.engine.telemetry.provider import TelemetryProvider

__all__ = [
    "Alert",
    "DeployMarker",
    "IncidentId",
    "LogLevel",
    "LogQuery",
    "LogRecord",
    "MetricName",
    "MetricPoint",
    "QueryResult",
    "Span",
    "TelemetryProvider",
    "TimeWindow",
    "TraceQuery",
    "TraceSummary",
]
