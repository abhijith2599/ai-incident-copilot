"""The tool catalogue: names and arguments. Every argument model refuses unknown fields.

SDK handlers take flat parameters, because a single model parameter would publish a nested schema. The
middleware validates with these models and passes the normalised form on, so what is audited is what runs.
"""

from enum import StrEnum
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from copilot.engine.telemetry.limits import SERVICE_NAME_PATTERN
from copilot.engine.telemetry.models import TimeWindow, UtcDatetime

MAX_CONTAINS_CHARS: Final = 200
MAX_MIN_DURATION_MS: Final = 600_000


class ToolName(StrEnum):
    """Every tool of the server."""

    LOG_ERRORS = "log_errors"
    ERROR_SIGNATURES = "error_signatures"
    ERROR_RATE = "error_rate"
    LATENCY_P95 = "latency_p95"
    CPU_CORES = "cpu_cores"
    DB_CONNECTIONS = "db_connections"
    CONTAINER_RESTARTS = "container_restarts"
    SLOW_TRACES = "slow_traces"
    GET_TRACE = "get_trace"
    SERVICE_GRAPH = "service_graph"
    RECENT_DEPLOYS = "recent_deploys"
    DIFF = "diff"


ServiceName = Annotated[str, StringConstraints(pattern=SERVICE_NAME_PATTERN)]
CommitSha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{7,64}$")]
TraceId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
# No control characters: they have no use in a search and break logs, terminals and the database.
SearchText = Annotated[
    str, StringConstraints(min_length=1, max_length=MAX_CONTAINS_CHARS, pattern=r"^[^\x00-\x1f\x7f-\x9f]+$")
]


class ToolArguments(BaseModel):
    """Base of all tool arguments."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class WindowArgs(ToolArguments):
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
    """`contains` is matched literally, never as a pattern or a query. `WARN` includes errors."""

    contains: SearchText | None = None
    level: Literal["ERROR", "WARN"] = "ERROR"


class SlowTracesArgs(ServiceWindowArgs):
    """Traces that touch a service, slowest first."""

    min_duration_ms: Annotated[int, Field(ge=0, le=MAX_MIN_DURATION_MS)] | None = None
    errors_only: bool = False


class DeploysArgs(WindowArgs):
    """Deploys of one service, or of every service the caller may see."""

    service: ServiceName | None = None


class TraceArgs(ToolArguments):
    """One trace. It has no service, so the answer is filtered to the caller's services instead."""

    trace_id: TraceId


class DiffArgs(ToolArguments):
    """One commit that was deployed for `service`."""

    service: ServiceName
    commit: CommitSha


CATALOGUE: Final[dict[ToolName, type[ToolArguments]]] = {
    ToolName.LOG_ERRORS: LogErrorsArgs,
    ToolName.ERROR_SIGNATURES: ServiceWindowArgs,
    ToolName.ERROR_RATE: ServiceWindowArgs,
    ToolName.LATENCY_P95: ServiceWindowArgs,
    ToolName.CPU_CORES: ServiceWindowArgs,
    ToolName.DB_CONNECTIONS: ServiceWindowArgs,
    ToolName.CONTAINER_RESTARTS: ServiceWindowArgs,
    ToolName.SLOW_TRACES: SlowTracesArgs,
    ToolName.GET_TRACE: TraceArgs,
    ToolName.SERVICE_GRAPH: WindowArgs,
    ToolName.RECENT_DEPLOYS: DeploysArgs,
    ToolName.DIFF: DiffArgs,
}
