"""The gate in front of every tool.

Order of a call: token, method allow-list, rate limit, validation and policy, seat, audit record, slot, tool,
outcome. It runs before the SDK parses the parameters, so a malformed call is judged and recorded like any
other. The record comes before any waiting, so hanging up can't take a call out of the audit log.
"""

import asyncio
import time
from collections.abc import Mapping
from typing import Any, Final, NoReturn

import anyio
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp_types import INTERNAL_ERROR, INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND
from pydantic import ValidationError

from copilot.core.logging import get_logger
from copilot.core.messages import Message
from copilot.engine.mcp_server.admission import (
    MAX_CALLS,
    MAX_CALLS_PER_SUBJECT,
    MAX_REFUSALS,
    MAX_REFUSALS_PER_SUBJECT,
    Admission,
    Seat,
)
from copilot.engine.mcp_server.answers import FAILED, WireResult, conclude
from copilot.engine.mcp_server.audit_writer import AuditWriter
from copilot.engine.mcp_server.contracts import (
    AuditLog,
    Caller,
    CheckedCall,
    DecisionCode,
    PolicyEngine,
    RateLimit,
    RateLimiter,
    RateVerdict,
    ToolCallRecord,
)
from copilot.engine.mcp_server.log_guard import describe, guard_sdk_logs
from copilot.engine.mcp_server.messages import REFUSALS, ServerMessages
from copilot.engine.mcp_server.slots import CallSlots
from copilot.engine.mcp_server.tool_call import ToolCall, with_call

# For waiting and running together. It cannot stop a tool that blocks its thread, so tools must be async.
CALL_TIMEOUT_S: Final = 30.0
LIST_TOOLS: Final = "tools/list"
CALL_TOOL: Final = "tools/call"
ALLOWED_REQUESTS: Final = frozenset({"initialize", "ping", "server/discover", LIST_TOOLS, CALL_TOOL})
ALLOWED_NOTIFICATIONS: Final = frozenset({"notifications/initialized"})
# A role without a policy may do nothing, but its attempts must not flood the audit log either.
UNCONFIGURED_LIMIT: Final = RateLimit(calls=10, per_seconds=60)
RequestContext = ServerRequestContext[Any, Any]  # Any: the SDK's lifespan and request types
log = get_logger(__name__)


class AccessMiddleware:
    """Pass one instance as `MCPServer(middleware=[...])`, together with our token verifier."""

    def __init__(self, policy: PolicyEngine, limiter: RateLimiter, audit: AuditLog) -> None:
        """Guard one server process; the limits on calls hold for this instance."""
        self._policy = policy
        self._limiter = limiter
        self._audit = AuditWriter(audit)
        self._slots = CallSlots()
        self._calls = Admission(MAX_CALLS, MAX_CALLS_PER_SUBJECT)
        self._refusals = Admission(MAX_REFUSALS, MAX_REFUSALS_PER_SUBJECT)
        self._unreported: set[str] = set()  # subjects whose rate-limit row could not be written yet
        guard_sdk_logs()  # here, so that no host can forget it

    async def __call__(self, ctx: RequestContext, call_next: CallNext) -> HandlerResult:
        """Let one message through, or refuse it."""
        caller = _authenticated_caller()
        if ctx.request_id is None:
            return await call_next(ctx) if ctx.method in ALLOWED_NOTIFICATIONS else None
        if ctx.method not in ALLOWED_REQUESTS:
            _refuse(METHOD_NOT_FOUND, ServerMessages.METHOD_NOT_FOUND)
        if ctx.method == LIST_TOOLS:
            # Not rate-limited: it reads only the catalogue, and SDK clients list before their first call.
            return self._visible(caller, await call_next(ctx))
        if ctx.method == CALL_TOOL:
            return await self._call(caller, ctx, call_next)
        return await call_next(ctx)

    def _visible(self, caller: Caller, listing: HandlerResult) -> WireResult:
        role = self._policy.role_policy(caller)
        names = {tool.value for tool in role.tools} if role else set[str]()
        result = _wire(listing)
        # Answers are text only, and clients refuse one without the structured content that a schema promises.
        tools = [
            {key: value for key, value in tool.items() if key != "outputSchema"}
            for tool in result["tools"]
            if tool["name"] in names
        ]
        return {**result, "tools": tools}

    async def _call(self, caller: Caller, ctx: RequestContext, call_next: CallNext) -> WireResult:
        name, arguments = _requested(ctx.params)
        role = self._policy.role_policy(caller)
        limit = role.rate_limit if role else UNCONFIGURED_LIMIT
        verdict = self._limiter.count(caller, limit)
        if verdict is RateVerdict.WITHIN:
            checked = self._policy.check(caller, name, arguments)
            seat = (self._calls if checked.allowed else self._refusals).enter(caller.subject)
            if seat is not None:
                with seat:
                    record = ToolCallRecord.of(caller, name, arguments, checked)
                    if not await self._audit.record(record, seat):
                        _refuse(INTERNAL_ERROR, ServerMessages.NOT_RECORDED)
                    return await self._run(_allowed(caller, checked), ctx, call_next, (record, seat))
            verdict = self._limiter.refuse(caller, limit)
        if verdict is RateVerdict.FIRST_REFUSAL or caller.subject in self._unreported:
            await self._report_overload(caller, name, arguments)
        return _refuse(INVALID_PARAMS, REFUSALS[DecisionCode.RATE_LIMITED])

    async def _report_overload(self, caller: Caller, name: str, arguments: object) -> None:
        """Write the one row that a window of refusals gets, or leave it to the next refusal."""
        self._unreported.discard(caller.subject)
        checked = CheckedCall(code=DecisionCode.RATE_LIMITED)
        seat = self._refusals.enter(caller.subject)
        if seat is not None:
            with seat:
                if await self._audit.record(ToolCallRecord.of(caller, name, arguments, checked), seat):
                    return
        self._unreported.add(caller.subject)

    async def _run(
        self, call: ToolCall, ctx: RequestContext, call_next: CallNext, audited: tuple[ToolCallRecord, Seat]
    ) -> WireResult:
        record, seat = audited
        result = FAILED  # stays so when the tool raises or hangs, or the client disconnects
        started: float | None = None
        try:
            with anyio.fail_after(CALL_TIMEOUT_S):
                async with self._slots.hold(call.caller.subject):
                    started = time.perf_counter()
                    raw = _wire(await call_next(with_call(ctx, call)))
            conclusion = conclude(raw, record, call.report)
            result = conclusion.result
        except BaseException as exc:  # a tool can raise SystemExit, which would stop the server
            await _raise_if_cancelled(exc)
            log.error("tool_call_failed", call_id=str(record.id), error=describe(exc))
            _refuse(INTERNAL_ERROR, ServerMessages.TOOL_FAILED)
        finally:
            elapsed_ms = 0 if started is None else round((time.perf_counter() - started) * 1000)
            await self._audit.finish(record, result.model_copy(update={"duration_ms": elapsed_ms}), seat)
        return conclusion.answer


def _allowed(caller: Caller, checked: CheckedCall) -> ToolCall:
    """The call to run; a refused one ends here."""
    if checked.tool is None or checked.arguments is None or not checked.allowed:
        _refuse(INVALID_PARAMS, REFUSALS[checked.code])
    return ToolCall(caller, checked.tool, checked.arguments, checked.services)


async def _raise_if_cancelled(error: BaseException) -> None:
    """Let a real cancellation of this request go on, but not an exception that only looks like one."""
    task = asyncio.current_task()
    if isinstance(error, asyncio.CancelledError) and task is not None and task.cancelling():
        raise error
    await anyio.lowlevel.checkpoint_if_cancelled()


def _authenticated_caller() -> Caller:
    """The caller from the verified token. Without one the server was set up wrongly, so nothing is served."""
    verified = get_access_token()
    try:
        return Caller.from_claims((verified and verified.claims) or {})
    except ValidationError:
        _refuse(INVALID_REQUEST, ServerMessages.NOT_AUTHENTICATED)


def _requested(params: Mapping[str, Any] | None) -> tuple[str, object]:
    """The tool name and the raw arguments. A name that is no text becomes one that no tool has."""
    values = params or {}
    name = values.get("name")
    return name if isinstance(name, str) else f"<{type(name).__name__}>", values.get("arguments")


def _wire(result: HandlerResult) -> WireResult:
    if not isinstance(result, dict):
        raise TypeError("the SDK hands server middleware the serialised result")
    return result


def _refuse(code: int, message: Message) -> NoReturn:
    raise MCPError(code=code, message=message.text, data={"code": message.code}) from None
