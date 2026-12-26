"""Judges one call. Everything that is not explicitly allowed is refused."""

from datetime import timedelta

from pydantic import ValidationError

from copilot.engine.mcp_server.contracts import (
    CATALOGUE,
    Caller,
    CheckedCall,
    DecisionCode,
    Policy,
    RolePolicy,
    ToolArguments,
    ToolName,
    WindowArgs,
)


class RolePolicyEngine:
    """The `PolicyEngine` of a policy file."""

    def __init__(self, policy: Policy) -> None:
        """Judge by `policy`, which stays the same until the server restarts."""
        self._policy = policy

    def role_policy(self, caller: Caller) -> RolePolicy | None:
        """What the caller's role may do; None denies everything."""
        return self._policy.roles.get(caller.role)

    def check(self, caller: Caller, tool: str, arguments: object) -> CheckedCall:
        """Validate the raw request once and judge it. Never raises for bad input."""
        role = self.role_policy(caller)
        name = next((known for known in ToolName if known.value == tool), None)
        if role is None or name is None or name not in role.tools:
            # No tool name in the result: a forbidden tool and an unknown one must leave here identical.
            return CheckedCall(code=DecisionCode.TOOL_NOT_AVAILABLE)
        try:
            parsed = CATALOGUE[name].model_validate(arguments)
        except ValidationError:
            return CheckedCall(code=DecisionCode.INVALID_ARGUMENTS, tool=name)
        code = _judge(role, parsed)
        services = role.services if code is DecisionCode.ALLOWED else frozenset[str]()
        return CheckedCall(code=code, tool=name, arguments=parsed, services=services)


def _judge(role: RolePolicy, arguments: ToolArguments) -> DecisionCode:
    service = getattr(arguments, "service", None)
    if service is not None and service not in role.services:
        return DecisionCode.SERVICE_NOT_ALLOWED
    if isinstance(arguments, WindowArgs):
        window = arguments.window
        if window.end - window.start > timedelta(minutes=role.max_window_minutes):
            return DecisionCode.WINDOW_TOO_LONG
    return DecisionCode.ALLOWED
