"""`service_graph`: who called whom, and how it went on both sides."""

import asyncio
from collections.abc import Set as AbstractSet

from copilot.engine.mcp_server.contracts import WindowArgs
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
from copilot.engine.telemetry.evidence import ServiceEdge
from copilot.engine.telemetry.models import QueryResult
from copilot.engine.telemetry.provider import TelemetryProvider


class Edge(Part):
    """Calls to one address. No `callee`: nothing there reports spans, as with a database."""

    caller: str
    callee: str | None = None
    target: str | None = None
    calls: int
    errors: int
    unsampled_errors: int | None = None
    caller_p95_ms: Milliseconds | None = None
    callee_p95_ms: Milliseconds | None = None
    first_seen: Moment
    last_seen: Moment


class ServiceGraphAnswer(WindowAnswer):
    """The edges with the most failures first, then those with the most time lost between both sides."""

    omitted_edges: int | None = None
    edges: list[Edge]


async def service_graph(
    provider: TelemetryProvider, args: WindowArgs, services: AbstractSet[str]
) -> ServiceGraphAnswer | Unavailable:
    """The calls between the services a caller may see."""
    result = await provider.service_graph(args.window, services)
    if result.reason is not None:
        return Unavailable(reason=result.reason)
    return await asyncio.to_thread(_compose, result, args)


def _compose(result: QueryResult[ServiceEdge], args: WindowArgs) -> ServiceGraphAnswer:
    edges = [_edge(edge) for edge in sorted(result.items, key=_weight)]

    def build(shown: int) -> ServiceGraphAnswer:
        return ServiceGraphAnswer(
            window=Period.of(result, args.window),
            truncated=shown < len(edges) or result.truncated,
            omitted_edges=len(edges) - shown or None,
            edges=edges[:shown],
        )

    return fit(build, len(edges))


def _weight(edge: ServiceEdge) -> tuple[int, float]:
    return -edge.errors - (edge.unsampled_errors or 0), (edge.callee_p95_ms or 0) - (edge.caller_p95_ms or 0)


def _edge(edge: ServiceEdge) -> Edge:
    return Edge(
        caller=edge.caller,
        callee=edge.callee,
        target=clean_name(edge.target) if edge.target else None,
        calls=edge.calls,
        errors=edge.errors,
        unsampled_errors=edge.unsampled_errors,
        caller_p95_ms=edge.caller_p95_ms,
        callee_p95_ms=edge.callee_p95_ms,
        first_seen=edge.first_seen,
        last_seen=edge.last_seen,
    )
