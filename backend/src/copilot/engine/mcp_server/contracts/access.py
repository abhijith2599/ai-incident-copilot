"""The policy file, the decision it leads to, and the record kept of every call."""

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, Final, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from copilot.engine.mcp_server.contracts.identity import Caller, Role
from copilot.engine.mcp_server.contracts.tools import ServiceName, ToolName
from copilot.engine.telemetry.limits import MAX_WINDOW
from copilot.engine.telemetry.provider import TelemetryProvider

MAX_WINDOW_MINUTES: Final = int(MAX_WINDOW / timedelta(minutes=1))


class _Strict(BaseModel):
    # A misspelt key must fail at startup: an ignored one could silently widen access.
    model_config = ConfigDict(frozen=True, extra="forbid")


class RateLimit(_Strict):
    """At most `calls` per `per_seconds`, counted for each token subject."""

    calls: PositiveInt
    per_seconds: PositiveInt


class RolePolicy(_Strict):
    """Everything one role may do; whatever is not listed is denied."""

    tools: frozenset[ToolName]
    services: frozenset[ServiceName] = Field(min_length=1)
    max_window_minutes: Annotated[int, Field(ge=1, le=MAX_WINDOW_MINUTES)]
    rate_limit: RateLimit


class Policy(_Strict):
    """The policy file. A role without an entry may do nothing."""

    roles: dict[Role, RolePolicy]


class DecisionCode(StrEnum):
    """Why a call was allowed or refused; stable, and safe to show to the caller."""

    ALLOWED = "allowed"
    ROLE_NOT_CONFIGURED = "role_not_configured"
    TOOL_NOT_ALLOWED = "tool_not_allowed"
    SERVICE_NOT_ALLOWED = "service_not_allowed"
    WINDOW_TOO_LONG = "window_too_long"
    INVALID_ARGUMENTS = "invalid_arguments"
    RATE_LIMITED = "rate_limited"


class Decision(_Strict):
    """The outcome of the policy check."""

    code: DecisionCode

    @property
    def allowed(self) -> bool:
        """Whether the tool may run."""
        return self.code is DecisionCode.ALLOWED


class CallOutcome(StrEnum):
    """What became of an allowed call."""

    OK = "ok"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


class ToolCallRecord(_Strict):
    """One attempted call. `tool` is the raw name that was asked for, which may not exist."""

    id: UUID
    called_at: datetime
    caller: Caller
    server: str
    tool: str
    arguments: dict[str, Any]
    decision: Decision

    @model_validator(mode="after")
    def _check_time(self) -> Self:
        if self.called_at.tzinfo is None:
            raise ValueError("called_at needs a time zone")
        return self


class AuditError(Exception):
    """The audit record could not be written."""


class AuditLog(Protocol):
    """Where calls are recorded."""

    async def record(self, call: ToolCallRecord) -> None:
        """Store the call before it runs; raise `AuditError` when that fails, so the call is refused."""
        ...

    async def finish(self, call_id: UUID, outcome: CallOutcome, duration_ms: int) -> None:
        """Add the outcome of an allowed call; raise `AuditError` when that fails."""
        ...


class PolicyEngine(Protocol):
    """Decides on calls."""

    def decide(self, caller: Caller, server: str, tool: str, arguments: dict[str, Any]) -> Decision:
        """Check the raw request against the caller's role."""
        ...

    def visible_tools(self, caller: Caller) -> frozenset[ToolName]:
        """The tools to show this caller when it lists them."""
        ...


class RateLimiter(Protocol):
    """Counts calls."""

    async def allow(self, caller: Caller, limit: RateLimit) -> bool:
        """Count this call and say whether it is within the limit."""
        ...


class ProviderResolver(Protocol):
    """Opens the data a caller is bound to."""

    async def resolve(self, caller: Caller) -> TelemetryProvider:
        """The provider for the caller's scope; it depends on nothing the caller typed."""
        ...
