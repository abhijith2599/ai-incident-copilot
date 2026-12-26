"""`get_trace`: one trace as a flat list of spans in tree order."""

import asyncio
from collections import defaultdict
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Final

from copilot.engine.mcp_server.contracts import TraceArgs
from copilot.engine.mcp_server.tools.answer import Answer, Milliseconds, Moment, Part, Unavailable, fit
from copilot.engine.mcp_server.tools.text import clean_name
from copilot.engine.mcp_server.tools.visibility import Visibility
from copilot.engine.telemetry.analysis.calls import target_of
from copilot.engine.telemetry.analysis.traces import limit_to_services
from copilot.engine.telemetry.models import Span, TraceSummary, UnavailableReason
from copilot.engine.telemetry.provider import TelemetryProvider

_ERROR_ATTRIBUTE: Final = "error.type"
_UNNAMED_ERROR: Final = "failed"


class TraceSpan(Part):
    """One span. Apart from these fields nothing recorded with a span is ever shown."""

    depth: int
    service: str
    op: str
    at_ms: Milliseconds
    ms: Milliseconds
    error: str | None = None
    target: str | None = None


class TraceAnswer(Answer):
    """A trace; `spans` holds a parent before its children, and `at_ms` counts from `start`."""

    trace_id: str
    start: Moment
    duration_ms: Milliseconds
    span_count: int
    hidden_spans: int | None = None
    spans: list[TraceSpan]


async def get_trace(
    provider: TelemetryProvider, args: TraceArgs, services: AbstractSet[str]
) -> TraceAnswer | Unavailable:
    """The spans of the services a caller may see; a trace without any does not exist for the caller."""
    result = await provider.trace(args.trace_id)
    if result.reason is not None:
        return Unavailable(reason=result.reason)
    return await asyncio.to_thread(_compose, result.items[0], Visibility.of(provider, services))


def _compose(found: TraceSummary, visibility: Visibility) -> TraceAnswer | Unavailable:
    trace = limit_to_services(found, visibility.allowed)
    if trace is None:
        return Unavailable(reason=UnavailableReason.NOT_FOUND)
    tree = _in_tree_order(trace.spans)
    ranked = _most_telling_first(tree)
    rows = {
        span.span_id: TraceSpan(
            depth=depth,
            service=span.service,
            op=clean_name(span.operation),
            at_ms=(span.start - trace.start).total_seconds() * 1000,
            ms=span.duration_ms,
            error=clean_name(span.attributes.get(_ERROR_ATTRIBUTE) or _UNNAMED_ERROR) if span.error else None,
            target=visibility.address(target_of(span)),
        )
        for span, depth in tree
    }

    def build(shown: int) -> TraceAnswer:
        kept = set(ranked[:shown])
        return TraceAnswer(
            truncated=shown < trace.span_count,
            trace_id=clean_name(trace.trace_id),
            start=trace.start,
            duration_ms=trace.duration_ms,
            span_count=trace.span_count,
            hidden_spans=trace.span_count - shown or None,
            spans=[row for span_id, row in rows.items() if span_id in kept],
        )

    return fit(build, len(rows))


def _in_tree_order(spans: Sequence[Span]) -> list[tuple[Span, int]]:
    """Each span with its depth, parents first and siblings in order of time.

    A span whose parent never arrived starts its own tree. So does one that broken instrumentation put into
    a circle of parents, which no walk from a root would reach.
    """
    known = {span.span_id for span in spans}
    children: dict[str | None, list[Span]] = defaultdict(list)
    for span in spans:
        children[span.parent_span_id if span.parent_span_id in known else None].append(span)
    ordered: list[tuple[Span, int]] = []
    seen: set[str] = set()
    for start in [*children[None], *spans]:
        waiting = [(start, 0)]
        while waiting:
            span, depth = waiting.pop()
            if span.span_id not in seen:
                seen.add(span.span_id)
                ordered.append((span, depth))
                waiting.extend((child, depth + 1) for child in reversed(children[span.span_id]))
    return ordered


def _most_telling_first(tree: Sequence[tuple[Span, int]]) -> list[str]:
    """Span ids: the deepest failures, then the slowest work, each right after its parents."""
    by_id = {span.span_id: span for span, _ in tree}

    def weight(entry: tuple[Span, int]) -> tuple[bool, float, float]:
        span, depth = entry
        return not span.error, -depth if span.error else 0, -_time_explained(span, by_id)

    ranked: dict[str, None] = {}
    for span, _ in sorted(tree, key=weight):
        path: list[str] = []
        current: Span | None = span
        while current is not None and current.span_id not in ranked and current.span_id not in path:
            path.append(current.span_id)
            current = by_id.get(current.parent_span_id or "")
        ranked.update(dict.fromkeys(reversed(path)))
    return list(ranked)


def _time_explained(span: Span, by_id: Mapping[str, Span]) -> float:
    """A span's time. The fast server side of a slow call matters as much as the call: it shows the gap."""
    parent = by_id.get(span.parent_span_id or "")
    if parent is None or parent.service == span.service:
        return span.duration_ms
    return max(span.duration_ms, parent.duration_ms)
