"""`slow_traces`: the slowest requests that touch a service, each with what explains it."""

import asyncio
from collections.abc import Set as AbstractSet
from typing import Final

from copilot.engine.mcp_server.contracts import SlowTracesArgs
from copilot.engine.mcp_server.tools.answer import (
    Milliseconds,
    Moment,
    Part,
    Period,
    Unavailable,
    WindowAnswer,
    fit,
)
from copilot.engine.mcp_server.tools.text import clean_name
from copilot.engine.mcp_server.tools.visibility import Visibility
from copilot.engine.telemetry.analysis.traces import limit_to_services
from copilot.engine.telemetry.models import QueryResult, TraceQuery, TraceSummary, UnavailableReason
from copilot.engine.telemetry.provider import TelemetryProvider

_MAX_SHOWN: Final = 10


class WidestGap(Part):
    """The call whose time the called service explains least. No `callee_ms`: it reported nothing."""

    caller: str
    target: str
    caller_ms: Milliseconds
    callee_ms: Milliseconds | None = None


class ErrorOrigin(Part):
    """The deepest failing span; `target` is the address it called."""

    service: str
    op: str
    target: str | None = None


class SlowTrace(Part):
    """One trace in short."""

    trace_id: str
    root: str
    start: Moment
    duration_ms: Milliseconds
    error: bool
    span_count: int
    widest_gap: WidestGap | None = None
    error_origin: ErrorOrigin | None = None


class SlowTracesAnswer(WindowAnswer):
    """The slowest of `matched` traces."""

    service: str
    matched: int
    omitted: int | None = None
    traces: list[SlowTrace]


async def slow_traces(
    provider: TelemetryProvider, args: SlowTracesArgs, services: AbstractSet[str]
) -> SlowTracesAnswer | Unavailable:
    """The slowest traces that touch a service."""
    if args.service not in services:
        return Unavailable(reason=UnavailableReason.NO_SUCH_SERVICE)
    query = TraceQuery(min_duration_ms=args.min_duration_ms, errors_only=args.errors_only, limit=_MAX_SHOWN)
    result = await provider.traces(args.service, args.window, query)
    if result.reason is not None:
        return Unavailable(reason=result.reason)
    return await asyncio.to_thread(_compose, result, args, Visibility.of(provider, services))


def _compose(
    result: QueryResult[TraceSummary], args: SlowTracesArgs, visibility: Visibility
) -> SlowTracesAnswer:
    visible = [trace for found in result.items if (trace := limit_to_services(found, visibility.allowed))]
    traces = [_short(trace, visibility) for trace in visible]
    matched = max(result.total or 0, len(traces))

    def build(shown: int) -> SlowTracesAnswer:
        return SlowTracesAnswer(
            window=Period.of(result, args.window),
            truncated=shown < matched or result.truncated,
            service=args.service,
            matched=matched,
            omitted=matched - shown or None,
            traces=traces[:shown],
        )

    return fit(build, len(traces))


def _short(trace: TraceSummary, visibility: Visibility) -> SlowTrace:
    return SlowTrace(
        trace_id=clean_name(trace.trace_id),
        root=clean_name(f"{trace.root_service} {trace.root_operation}"),
        start=trace.start,
        duration_ms=trace.duration_ms,
        error=trace.error,
        span_count=trace.span_count,
        widest_gap=_gap(trace, visibility),
        error_origin=_origin(trace, visibility),
    )


def _gap(trace: TraceSummary, visibility: Visibility) -> WidestGap | None:
    gap = trace.widest_gap
    target = visibility.address(gap.target) if gap else None
    if gap is None or target is None:
        return None
    return WidestGap(caller=gap.caller, target=target, caller_ms=gap.caller_ms, callee_ms=gap.callee_ms)


def _origin(trace: TraceSummary, visibility: Visibility) -> ErrorOrigin | None:
    origin = trace.error_origin
    if origin is None:
        return None
    target = visibility.address(origin.target)
    return ErrorOrigin(service=origin.service, op=clean_name(origin.operation), target=target)
