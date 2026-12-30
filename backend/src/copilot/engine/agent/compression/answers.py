"""The tools' answers as the compression reads them.

These are the agent's own classes, because the agent knows the tool server only by what it sends. Unknown
fields are ignored; a needed one that is missing or odd makes the whole answer unreadable.
"""

from typing import Annotated, Final, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.telemetry.models import UtcDatetime

# Far beyond anything real; keeps the arithmetic of a broken answer from overflowing.
_HUGE: Final = 10**12
Count = Annotated[int, Field(ge=0, le=_HUGE)]
Number = Annotated[float, Field(ge=-_HUGE, le=_HUGE)]
Clock = Annotated[str, StringConstraints(pattern=r"^[0-9]{2}:[0-9]{2}:[0-9]{2}$")]


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", allow_inf_nan=False)


class Period(_Part):
    """What an answer really covers, which can be less than what was asked for."""

    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def _is_a_span(self) -> Self:
        if self.end <= self.start:
            raise ValueError("the window has no length")
        return self

    @property
    def minutes(self) -> float:
        """The length."""
        return (self.end - self.start).total_seconds() / 60


class View(_Part):
    """An answer. `truncated`: the server left something out."""

    truncated: bool = False


class WindowView(View):
    """An answer about a time window."""

    window: Period


class Reading(_Part):
    """One sample."""

    value: Number
    at: UtcDatetime


class Series(_Part):
    """`points` are averages over the `step_s` seconds after their time."""

    unit: str
    max: Reading
    last: Reading
    step_s: Count
    points: tuple[tuple[Clock, Number], ...]


class MetricView(WindowView):
    """One metric of one service."""

    series: Series


class Counter(_Part):
    """Docker's count of restarts since the container was created. `max` is the first sample of its height."""

    min: Reading
    max: Reading
    last: Reading


class RestartsView(WindowView):
    """`process_starts` can be shorter than its total; None means that nobody can tell."""

    process_starts: tuple[UtcDatetime, ...] | None = None
    process_starts_total: Count | None = None
    restarts: Counter | None = None


class Edge(_Part):
    """Calls to one address. Without a `callee`, nothing there reports spans."""

    caller: str
    callee: str | None = None
    target: str | None = None
    calls: Count
    errors: Count
    unsampled_errors: Count = 0
    caller_p95_ms: Number | None = None
    callee_p95_ms: Number | None = None

    @property
    def address(self) -> tuple[str, str]:
        """Who calls what. Without an address the called service stands in for it."""
        return self.caller, self.target or self.callee or ""


class GraphView(WindowView):
    """The calls between services."""

    omitted_edges: Count = 0
    edges: tuple[Edge, ...]


class ErrorGroup(_Part):
    """Failures with one cause."""

    level: str
    exception: str | None = None
    example: str
    app_frames: tuple[str, ...] = ()
    upstream: str | None = None
    http_status: int | None = Field(default=None, ge=0, le=999)
    occurrences: Count
    first_seen: UtcDatetime
    last_seen: UtcDatetime


class ErrorsView(WindowView):
    """The error groups of one service."""

    lines_by_level: dict[str, Count]
    omitted_groups: Count = 0
    omitted_groups_at_least: Count = 0
    groups: tuple[ErrorGroup, ...]


class LogLine(_Part):
    """One log line."""

    at: UtcDatetime
    level: str
    message: str
    error: str | None = None
    detail: str | None = None
    upstream: str | None = None
    http_status: str | None = None
    exception: str | None = None
    app_frame: str | None = None


class LogsView(WindowView):
    """`matched_at_least` replaces `matched` when not all lines were read."""

    matched: Count | None = None
    matched_at_least: Count | None = None
    lines: tuple[LogLine, ...]


class Gap(_Part):
    """The call whose time the called side explains least."""

    caller: str
    target: str
    caller_ms: Number
    callee_ms: Number | None = None


class ErrorOrigin(_Part):
    """The deepest failing step."""

    service: str
    op: str
    target: str | None = None


class SlowTrace(_Part):
    """One trace in short."""

    trace_id: str
    root: str
    start: UtcDatetime
    duration_ms: Number
    error: bool
    widest_gap: Gap | None = None
    error_origin: ErrorOrigin | None = None


class SlowTracesView(WindowView):
    """The slowest traces first."""

    matched: Count
    traces: tuple[SlowTrace, ...]


class Step(_Part):
    """A span; `at_ms` counts from the start of the trace."""

    depth: Count
    service: str
    op: str
    at_ms: Number
    ms: Number
    error: str | None = None
    target: str | None = None

    @property
    def end_ms(self) -> float:
        """When it was over."""
        return self.at_ms + self.ms


class TraceView(View):
    """A trace; a step stands before the steps below it."""

    start: UtcDatetime
    duration_ms: Number
    hidden_spans: Count = 0
    spans: tuple[Step, ...]


class Deploy(_Part):
    """One deploy."""

    service: str
    deployed_at: UtcDatetime
    commit: str
    message: str


class DeploysView(WindowView):
    """The deploys, newest first."""

    omitted: Count = 0
    deploys: tuple[Deploy, ...]


class DiffView(View):
    """`diff` is a git diff of whole hunks."""

    service: str
    commit: str
    omitted_hunks: Count = 0
    diff: str


class Unavailable(_Part):
    """Nobody can tell, and why."""

    reason: str


VIEWS: Final[dict[ToolName, type[View]]] = {
    ToolName.LOG_ERRORS: LogsView,
    ToolName.ERROR_SIGNATURES: ErrorsView,
    ToolName.ERROR_RATE: MetricView,
    ToolName.LATENCY_P95: MetricView,
    ToolName.CPU_CORES: MetricView,
    ToolName.DB_CONNECTIONS: MetricView,
    ToolName.CONTAINER_RESTARTS: RestartsView,
    ToolName.SLOW_TRACES: SlowTracesView,
    ToolName.GET_TRACE: TraceView,
    ToolName.SERVICE_GRAPH: GraphView,
    ToolName.RECENT_DEPLOYS: DeploysView,
    ToolName.DIFF: DiffView,
}
