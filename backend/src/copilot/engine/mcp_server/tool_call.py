"""What a running tool knows about its call: checked facts, handed over with the request itself."""

from dataclasses import dataclass, field, fields
from typing import Any

from mcp.server.context import ServerRequestContext

from copilot.engine.mcp_server.contracts import Caller, ServiceName, ToolArguments, ToolName


@dataclass(slots=True)
class ToolReport:
    """What the tool tells the audit log about its answer."""

    unavailable: bool = False
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class ToolCall:
    """An allowed call. `services` limits what the answer may show, whatever the arguments ask for."""

    caller: Caller
    tool: ToolName
    arguments: ToolArguments
    services: frozenset[ServiceName]
    report: ToolReport = field(default_factory=ToolReport)


@dataclass(kw_only=True)
class CheckedRequestContext(ServerRequestContext[Any, Any]):  # Any: the SDK's lifespan and request types
    """The SDK's request context with the checked call attached."""

    call: ToolCall


def with_call(ctx: ServerRequestContext[Any, Any], call: ToolCall) -> CheckedRequestContext:
    """Attach `call`, and make the SDK run the tool on the checked arguments instead of the raw ones."""
    values = {entry.name: getattr(ctx, entry.name) for entry in fields(ServerRequestContext)}
    # Only these three: `task` or `inputResponses` would be input that nobody checked.
    values["params"] = {
        "name": call.tool.value,
        "arguments": call.arguments.model_dump(mode="json", exclude_none=True),
        **{key: value for key, value in (ctx.params or {}).items() if key == "_meta"},
    }
    return CheckedRequestContext(**values, call=call)


def current_call(ctx: ServerRequestContext[Any, Any]) -> ToolCall:
    """The checked call of this request: `current_call(context.request_context)` in a tool.

    Raises `RuntimeError` when the request did not pass the access checks, so such a tool cannot run.
    """
    if not isinstance(ctx, CheckedRequestContext):
        raise RuntimeError("the request did not pass the access checks")
    return ctx.call
