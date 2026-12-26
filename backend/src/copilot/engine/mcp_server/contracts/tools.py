"""The tool catalogue: names, arguments and results. Every argument model refuses unknown fields."""

from enum import StrEnum
from typing import Annotated, Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from copilot.engine.telemetry.limits import SERVICE_NAME_PATTERN
from copilot.engine.telemetry.models import QueryResult, TimeWindow, UtcDatetime

MAX_CONTAINS_CHARS: Final = 200


class ServerName(StrEnum):
    """One mounted MCP server per kind of evidence."""

    LOGS = "logs"
    METRICS = "metrics"
    TRACES = "traces"
    GIT = "git"


class ToolName(StrEnum):
    """Every tool of P2."""

    LOG_ERRORS = "log_errors"
    ERROR_SIGNATURES = "error_signatures"
    ERROR_RATE = "error_rate"
    LATENCY_P95 = "latency_p95"
    SATURATION = "saturation"
    DB_CONNECTIONS = "db_connections"
    CONTAINER_RESTARTS = "container_restarts"
    SLOW_TRACES = "slow_traces"
    SERVICE_GRAPH = "service_graph"
    RECENT_COMMITS = "recent_commits"
    DIFF = "diff"


ServiceName = Annotated[
    str,
    StringConstraints(pattern=SERVICE_NAME_PATTERN.removesuffix("$") + r"$"),
    Field(examples=["gateway"]),
]
CommitSha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{7,64}$")]


class _Arguments(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class WindowArgs(_Arguments):
    """An absolute UTC window. The caller always says when; "the last hour" would break on a snapshot."""

    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def _check_window(self) -> Self:
        TimeWindow(start=self.start, end=self.end)
        return self

    @property
    def window(self) -> TimeWindow:
        """The validated window."""
        return TimeWindow(start=self.start, end=self.end)


class ServiceWindowArgs(WindowArgs):
    """One service over a window."""

    service: ServiceName


class LogErrorsArgs(ServiceWindowArgs):
    """`contains` is matched literally, never as a pattern or a query."""

    contains: Annotated[str, StringConstraints(min_length=1, max_length=MAX_CONTAINS_CHARS)] | None = None


class DiffArgs(_Arguments):
    """One deployed commit."""

    commit: CommitSha


class ToolSpec(BaseModel):
    """Where a tool lives and what it accepts."""

    model_config = ConfigDict(frozen=True)

    server: ServerName
    arguments: type[_Arguments]


_METRIC_TOOLS: Final = (
    ToolName.ERROR_RATE,
    ToolName.LATENCY_P95,
    ToolName.SATURATION,
    ToolName.DB_CONNECTIONS,
    ToolName.CONTAINER_RESTARTS,
)
CATALOGUE: Final[dict[ToolName, ToolSpec]] = {
    ToolName.LOG_ERRORS: ToolSpec(server=ServerName.LOGS, arguments=LogErrorsArgs),
    ToolName.ERROR_SIGNATURES: ToolSpec(server=ServerName.LOGS, arguments=ServiceWindowArgs),
    **{name: ToolSpec(server=ServerName.METRICS, arguments=ServiceWindowArgs) for name in _METRIC_TOOLS},
    ToolName.SLOW_TRACES: ToolSpec(server=ServerName.TRACES, arguments=ServiceWindowArgs),
    ToolName.SERVICE_GRAPH: ToolSpec(server=ServerName.TRACES, arguments=WindowArgs),
    ToolName.RECENT_COMMITS: ToolSpec(server=ServerName.GIT, arguments=ServiceWindowArgs),
    ToolName.DIFF: ToolSpec(server=ServerName.GIT, arguments=DiffArgs),
}


class ToolResult[T](BaseModel):
    """What a tool returns. `unavailable` means the data can't be read, not that nothing happened."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["ok", "unavailable"]
    items: list[T] = Field(default_factory=list)
    truncated: bool = False
    reason: str | None = None

    @classmethod
    def from_query(cls, result: QueryResult[Any]) -> Self:
        """Wrap a provider's answer without changing its meaning."""
        return cls.model_validate(result.model_dump())


class ErrorSignature(BaseModel):
    """Error lines that differ only in ids, numbers and times."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    signature: str
    count: int = Field(ge=1)
    first_seen: UtcDatetime
    last_seen: UtcDatetime
    example: str
    trace_ids: list[str] = Field(default_factory=list)


class ServiceEdge(BaseModel):
    """Calls from one service to another, seen in the sampled traces."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    caller: str
    callee: str
    calls: int = Field(ge=1)
    errors: int = Field(ge=0)
    max_duration_ms: float = Field(ge=0)
