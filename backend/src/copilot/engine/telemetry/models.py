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
    MAX_CONTAINS_CHARS,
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


def cap_message(value: str) -> str:
    """`value` cut to the cap for messages. The mark at the end tells the masking that a word may be half."""
    if len(value) <= MAX_MESSAGE_CHARS:
        return value
    return value[: MAX_MESSAGE_CHARS - len(TRUNCATION_MARK)] + TRUNCATION_MARK


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
LogMessage = Annotated[str, AfterValidator(cap_message)]
Attributes = dict[str, Any]


class FrozenModel(BaseModel):
    """Immutable model that refuses unknown fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class MetricName(StrEnum):
    """The metrics the agent may ask for (one tool each, design section 5.3)."""

    ERROR_RATE = "error_rate"
    LATENCY_P95 = "latency_p95"
    SATURATION = "saturation"
    DB_CONNECTIONS = "db_connections"
    CONTAINER_RESTARTS = "container_restarts"


class LogLevel(StrEnum):
    """Normalised log severity, from the least to the most severe."""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"


class UnavailableReason(StrEnum):
    """Why there is no answer. Neutral on purpose: details go to the server log, never to the agent."""

    SOURCE_UNAVAILABLE = "source_unavailable"
    NO_SUCH_SERVICE = "no_such_service"
    NO_SUCH_SERIES = "no_such_series"
    OUTSIDE_COVERAGE = "outside_coverage"
    NOT_FOUND = "not_found"
    AMBIGUOUS = "ambiguous"


class TimeWindow(FrozenModel):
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


class LogQuery(FrozenModel):
    """Filters for `search_logs`.

    `min_level` keeps that level and everything above it. `contains` is literal, also looks in the
    exception text, and never finds a masked secret.
    """

    min_level: LogLevel | None = None
    contains: str | None = Field(default=None, max_length=MAX_CONTAINS_CHARS)
    limit: int = Field(default=200, ge=1, le=MAX_LOGS)


class TraceQuery(FrozenModel):
    """Filters for `traces`."""

    min_duration_ms: int | None = Field(default=None, ge=0)
    errors_only: bool = False
    limit: int = Field(default=20, ge=1, le=MAX_TRACES)


class MetricPoint(FrozenModel):
    """One sample of a metric series."""

    ts: UtcDatetime
    value: float


class LogRecord(FrozenModel):
    """One log line."""

    ts: UtcDatetime
    service: str
    level: LogLevel
    message: LogMessage
    trace_id: str | None = None
    attributes: Attributes = Field(default_factory=dict)


class Span(FrozenModel):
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


class CallGap(FrozenModel):
    """The outgoing call of a trace with the most time that the called service does not explain."""

    caller: str
    target: str
    caller_ms: float
    callee_ms: float | None = None


class FailingSpan(FrozenModel):
    """The deepest failing span of a trace; `target` is the address it called, if it is a call."""

    service: str
    operation: str
    target: str | None = None


class TraceSummary(FrozenModel):
    """A trace with its spans, web-framework and connection-reset noise left out."""

    trace_id: str
    root_service: str
    root_operation: str
    start: UtcDatetime
    duration_ms: float
    error: bool
    span_count: int
    spans_by_service: dict[str, int]
    spans: list[Span]
    widest_gap: CallGap | None = None
    error_origin: FailingSpan | None = None


class Alert(FrozenModel):
    """A symptom alert; labels never carry a cause."""

    fingerprint: str
    name: str
    status: Literal["firing", "resolved"]
    starts_at: UtcDatetime
    ends_at: UtcDatetime | None = None
    labels: dict[str, str] = Field(default_factory=dict)


class DeployMarker(FrozenModel):
    """A deploy; `message` is the commit subject, neutral by design."""

    service: str
    commit_sha: str
    previous_sha: str | None = None
    deployed_at: UtcDatetime
    image: str
    message: str


class QueryResult[T](FrozenModel):
    """Outcome of a telemetry query; `unavailable` means nobody can tell, not that nothing matched.

    `window` is set when less than the requested window could be read; `total` is the number of matches when
    the query counts them all.
    """

    status: Literal["ok", "unavailable"]
    items: list[T] = Field(default_factory=list)
    truncated: bool = False
    reason: UnavailableReason | None = None
    window: TimeWindow | None = None
    total: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.status == "ok" and self.reason is not None:
            raise ValueError("an ok result carries no reason")
        if self.status == "unavailable" and (self.items or not self.reason):
            raise ValueError("an unavailable result needs a reason and no items")
        return self

    @classmethod
    def ok(
        cls,
        items: list[T],
        truncated: bool = False,
        *,
        window: TimeWindow | None = None,
        total: int | None = None,
    ) -> "QueryResult[T]":
        """A successful result."""
        return cls(status="ok", items=items, truncated=truncated, window=window, total=total)

    @classmethod
    def unavailable(cls, reason: UnavailableReason) -> "QueryResult[T]":
        """There is no answer; `reason` says why."""
        return cls(status="unavailable", reason=reason)
