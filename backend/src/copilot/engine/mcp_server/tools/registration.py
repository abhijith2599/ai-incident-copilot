"""Puts the tools on an MCP server.

The access checks have already validated the arguments, so a tool runs on exactly what was audited and never
on what the SDK parsed. The published parameters come from the same argument models.
"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Iterator
from collections.abc import Set as AbstractSet
from typing import Annotated, Any, Final, Protocol

from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import Context, MCPServer
from mcp_types import ToolAnnotations
from pydantic import Field
from pydantic.fields import FieldInfo

from copilot.core.logging import get_logger
from copilot.engine.mcp_server.contracts import (
    CATALOGUE,
    Caller,
    ProviderResolver,
    ProviderUnavailableError,
    ToolArguments,
    ToolName,
)
from copilot.engine.mcp_server.tools.answer import Unavailable
from copilot.engine.mcp_server.tools.catalogue import run_tool
from copilot.engine.mcp_server.tools.descriptions import DESCRIPTIONS, PARAMETERS, UNAVAILABLE_NOTE
from copilot.engine.telemetry.models import UnavailableReason

# The server runs only a few calls at a time, so a data source that hangs must not keep its place.
TIMEOUT_S: Final = 20.0
_READ_ONLY: Final = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
log = get_logger(__name__)
_RequestContext = ServerRequestContext[Any, Any]  # Any: the SDK's lifespan and request types


class Report(Protocol):
    """What the audit log wants to know about an answer."""

    unavailable: bool
    truncated: bool


class AllowedCall(Protocol):
    """A call that passed the access checks."""

    @property
    def caller(self) -> Caller:
        """Who calls; decides which data is opened."""

    @property
    def tool(self) -> ToolName:
        """The tool that was allowed."""

    @property
    def arguments(self) -> ToolArguments:
        """The validated arguments."""

    @property
    def services(self) -> AbstractSet[str]:
        """The services the answer may show."""

    @property
    def report(self) -> Report:
        """Filled in by the tool."""


CallSource = Callable[[_RequestContext], AllowedCall]


def register_tools(
    server: MCPServer[Any], call_of: CallSource, resolver: ProviderResolver, timeout_s: float = TIMEOUT_S
) -> None:
    """Add every tool. `call_of` finds the checked call of a request and raises when there is none."""

    async def answer(ctx: _RequestContext, name: ToolName) -> str:
        call = call_of(ctx)
        if call.tool is not name:
            raise RuntimeError("the checked call is for another tool")
        try:
            async with asyncio.timeout(timeout_s):
                provider = await resolver.resolve(call.caller)
                result = await run_tool(provider, name, call.arguments, call.services)
        except TimeoutError:
            log.warning("tool_timed_out", tool=name.value)
            result = Unavailable(reason=UnavailableReason.SOURCE_UNAVAILABLE)
        except ProviderUnavailableError:
            result = Unavailable(reason=UnavailableReason.SOURCE_UNAVAILABLE)
        call.report.unavailable = result.status == "unavailable"
        call.report.truncated = result.truncated
        return result.to_json()

    for name in ToolName:
        server.add_tool(
            _handler(name, answer),
            name=name.value,
            description=DESCRIPTIONS[name] + UNAVAILABLE_NOTE,
            annotations=_READ_ONLY,
            structured_output=False,  # it would send every answer twice
        )


def _handler(
    name: ToolName, answer: Callable[[_RequestContext, ToolName], Awaitable[str]]
) -> Callable[..., Awaitable[str]]:
    """The function the SDK calls, with the fields of the argument model as its published parameters."""

    async def handler(ctx: Context[Any, Any], **_unchecked: Any) -> str:  # Any: what the SDK parsed
        return await answer(ctx.request_context, name)

    signature = inspect.signature(handler)
    parameters = [signature.parameters["ctx"], *_parameters(CATALOGUE[name])]
    handler.__name__ = name.value
    handler.__dict__["__signature__"] = signature.replace(parameters=parameters)
    return handler


def _parameters(model: type[ToolArguments]) -> Iterator[inspect.Parameter]:
    for name, field in model.model_fields.items():
        yield inspect.Parameter(
            name,
            inspect.Parameter.KEYWORD_ONLY,
            default=inspect.Parameter.empty if field.is_required() else field.default,
            annotation=_annotation(field, PARAMETERS[name]),
        )


def _annotation(field: FieldInfo, description: str) -> Any:  # Any: a type built at run time
    return Annotated[(field.annotation, *field.metadata, Field(description=description))]
