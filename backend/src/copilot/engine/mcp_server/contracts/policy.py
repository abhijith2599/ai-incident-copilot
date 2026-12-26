"""The policy file and the outcome of checking one call against it."""

from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Final, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, SerializeAsAny, model_validator

from copilot.engine.mcp_server.contracts.identity import Caller, Role
from copilot.engine.mcp_server.contracts.tools import CATALOGUE, ServiceName, ToolArguments, ToolName
from copilot.engine.telemetry.limits import MAX_WINDOW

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
    """Why a call was allowed or refused; stable, and safe to show to the caller.

    A tool the caller may not use gets the same code as one that does not exist.
    """

    ALLOWED = "allowed"
    TOOL_NOT_AVAILABLE = "tool_not_available"
    INVALID_ARGUMENTS = "invalid_arguments"
    SERVICE_NOT_ALLOWED = "service_not_allowed"
    WINDOW_TOO_LONG = "window_too_long"
    RATE_LIMITED = "rate_limited"


class CheckedCall(_Strict):
    """A call after the policy check. An allowed one has `services`, which limits what the answer may show.

    It lives only for one request. What is stored is the `ToolCallRecord`.
    """

    code: DecisionCode
    tool: ToolName | None = None
    arguments: SerializeAsAny[ToolArguments] | None = None
    services: frozenset[ServiceName] = frozenset()

    @model_validator(mode="after")
    def _check_allowed(self) -> Self:
        if self.allowed and (self.tool is None or self.arguments is None or not self.services):
            raise ValueError("an allowed call needs its tool, arguments and services")
        if not self.allowed and self.services:
            raise ValueError("a refused call grants no services")
        return self

    @model_validator(mode="after")
    def _check_arguments(self) -> Self:
        if self.arguments is None:
            return self
        if self.tool is None or type(self.arguments) is not CATALOGUE[self.tool]:
            raise ValueError("arguments of another tool")
        service = getattr(self.arguments, "service", None)
        if self.allowed and service is not None and service not in self.services:
            raise ValueError("an allowed call to a service that is not allowed")
        return self

    @property
    def allowed(self) -> bool:
        """Whether the tool may run."""
        return self.code is DecisionCode.ALLOWED


class PolicyEngine(Protocol):
    """Decides on calls."""

    def role_policy(self, caller: Caller) -> RolePolicy | None:
        """What the caller's role may do; None denies everything."""
        ...

    def check(self, caller: Caller, tool: str, arguments: object) -> CheckedCall:
        """Validate the raw request body once and judge it. Never raises for bad input."""
        ...


class RateVerdict(StrEnum):
    """Whether a call is within its limit. Only the first refusal per window is audited."""

    WITHIN = "within"
    FIRST_REFUSAL = "first_refusal"
    REFUSED = "refused"


class RateLimiter(Protocol):
    """Counts calls."""

    def count(self, caller: Caller, limit: RateLimit) -> RateVerdict:
        """Count this call and judge it."""
        ...

    def refuse(self, caller: Caller, limit: RateLimit) -> RateVerdict:
        """Judge a call that is refused for load, not for its number: `FIRST_REFUSAL` or `REFUSED`."""
        ...
