"""Query and row models of the telemetry contract. Pure pydantic: no I/O."""

from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from copilot.engine.telemetry.limits import (
    INCIDENT_ID_PATTERN,
    MAX_LOGS,
    MAX_MESSAGE_CHARS,
    MAX_TRACES,
    MAX_WINDOW,
    TRUNCATION_MARK,
)

IncidentId = Annotated[str, StringConstraints(pattern=INCIDENT_ID_PATTERN)]


def _to_utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:  # year 1 or 9999 with an offset; pydantic only reports ValueError
        raise ValueError("date out of range") from exc


def _truncate_message(value: str) -> str:
    if len(value) <= MAX_MESSAGE_CHARS:
        return value
    return value[: MAX_MESSAGE_CHARS - len(TRUNCATION_MARK)] + TRUNCATION_MARK


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
LogMessage = Annotated[str, AfterValidator(_truncate_message)]
Attributes = dict[str, Any]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MetricName(StrEnum):
    """The metrics the agent may ask for (one tool each, design section 5.3)."""

    ERROR_RATE = "error_rate"
    LATENCY_P95 = "latency_p95"
    SATURATION = "saturation"
    DB_CONNECTIONS = "db_connections"
    CONTAINER_RESTARTS = "container_restarts"


class LogLevel(StrEnum):
    """Normalised log severity."""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"


class TimeWindow(_Frozen):
    """An absolute UTC interval, at most `MAX_WINDOW` long."""

    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def _check_span(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        if self.end - self.start > MAX_WINDOW:
            raise ValueError(f"window exceeds {MAX_WINDOW}")
        return self

    @classmethod
    def around(cls, started_at: datetime, minutes: int) -> Self:
        """Window centred on `started_at`, `minutes` either side."""
        delta = timedelta(minutes=minutes)
        return cls(start=started_at - delta, end=started_at + delta)


class LogQuery(_Frozen):
    """Filters for `search_logs`."""

    level: LogLevel | None = None
    contains: str | None = None
    limit: int = Field(default=200, ge=1, le=MAX_LOGS)


class TraceQuery(_Frozen):
    """Filters for `traces`."""

    min_duration_ms: int | None = Field(default=None, ge=0)
    errors_only: bool = False
    limit: int = Field(default=20, ge=1, le=MAX_TRACES)


class MetricPoint(_Frozen):
    """One sample of a metric series."""

    ts: UtcDatetime
    value: float


class LogRecord(_Frozen):
    """One log line."""

    ts: UtcDatetime
    service: str
    level: LogLevel
    message: LogMessage
    trace_id: str | None = None
    attributes: Attributes = Field(default_factory=dict)


class Span(_Frozen):
    """One span of a trace."""

    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    service: str
    operation: str
    start: UtcDatetime
    duration_ms: float
    error: bool = False
    attributes: Attributes = Field(default_factory=dict)


class TraceSummary(_Frozen):
    """A trace with its spans."""

    trace_id: str
    root_service: str
    root_operation: str
    start: UtcDatetime
    duration_ms: float
    error: bool
    span_count: int
    spans: list[Span]


class Alert(_Frozen):
    """A symptom alert; labels never carry a cause."""

    fingerprint: str
    name: str
    status: Literal["firing", "resolved"]
    starts_at: UtcDatetime
    ends_at: UtcDatetime | None = None
    labels: dict[str, str] = Field(default_factory=dict)


class DeployMarker(_Frozen):
    """A deploy; `message` is the commit subject, neutral by design."""

    service: str
    commit_sha: str
    previous_sha: str | None = None
    deployed_at: UtcDatetime
    image: str
    message: str


class QueryResult[T](_Frozen):
    """Outcome of a telemetry query; `unavailable` means the source is missing, not that nothing matched."""

    status: Literal["ok", "unavailable"]
    items: list[T] = Field(default_factory=list)
    truncated: bool = False
    reason: str | None = None

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.status == "ok" and self.reason is not None:
            raise ValueError("an ok result carries no reason")
        if self.status == "unavailable" and (self.items or not self.reason):
            raise ValueError("an unavailable result needs a reason and no items")
        return self

    @classmethod
    def ok(cls, items: list[T], truncated: bool = False) -> "QueryResult[T]":
        """A successful result."""
        return cls(status="ok", items=items, truncated=truncated)

    @classmethod
    def unavailable(cls, reason: str) -> "QueryResult[T]":
        """The source cannot answer; `reason` says why."""
        return cls(status="unavailable", reason=reason)
