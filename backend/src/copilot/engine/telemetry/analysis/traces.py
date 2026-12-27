"""What a trace summary says, whichever backend the spans came from."""

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from copilot.engine.telemetry.analysis.calls import calls_of, distinct, names_proxy, target_of
from copilot.engine.telemetry.limits import MAX_ANALYSED_SPANS, MAX_SPANS_PER_TRACE
from copilot.engine.telemetry.models import CallGap, FailingSpan, Span, TraceQuery, TraceSummary

# Spans of the ASGI server's own messages and of the connection pool's cleanup: nothing happens in them.
NOISE_OPERATION_SUFFIXES: Final = (" http send", " http receive")
NOISE_STATEMENT: Final = "SELECT pg_advisory_unlock_all()"
STATEMENT_ATTRIBUTE: Final = "db.statement"


def is_noise(span: Span) -> bool:
    """Whether a span only shows framework or connection-pool housekeeping."""
    return is_noise_operation(span.operation, span.attributes.get)


def is_noise_operation(operation: str, attribute: Callable[[str], object]) -> bool:
    """The rule of `is_noise` for a span that is not converted yet; `attribute` looks one up by name."""
    if operation.endswith(NOISE_OPERATION_SUFFIXES):
        return True
    return str(attribute(STATEMENT_ATTRIBUTE) or "").startswith(NOISE_STATEMENT)


@dataclass(frozen=True, slots=True)
class TraceTotals:
    """What is true of a whole trace, noise left out, however many of its spans were read."""

    spans_by_service: Mapping[str, int]
    error: bool


def summarise(spans: Iterable[Span], totals: TraceTotals | None = None) -> TraceSummary | None:
    """Summary of one trace; None when only noise is left.

    The earliest root span names the trace and gives its duration, or the earliest span when no root arrived.
    The first `MAX_ANALYSED_SPANS` spans are examined and fewer are returned. `totals` is needed when the
    caller did not read them all.
    """
    unique = sorted(distinct(span for span in spans if not is_noise(span)).values(), key=_root_first)
    if not unique:
        return None
    totals = totals or TraceTotals(Counter(s.service for s in unique), any(s.error for s in unique))
    main = unique[0]
    examined = _oldest_first(unique[:MAX_ANALYSED_SPANS])
    return TraceSummary(
        trace_id=main.trace_id,
        root_service=main.service,
        root_operation=main.operation,
        start=examined[0].start,
        duration_ms=main.duration_ms,
        error=totals.error,
        span_count=sum(totals.spans_by_service.values()),
        spans_by_service=dict(sorted(totals.spans_by_service.items())),
        spans=_oldest_first(unique[:MAX_SPANS_PER_TRACE]),
        widest_gap=_widest_gap(examined),
        error_origin=_error_origin(examined),
    )


def matches(trace: TraceSummary, query: TraceQuery) -> bool:
    """Whether a trace passes the filters of `query`."""
    is_slow_enough = query.min_duration_ms is None or trace.duration_ms >= query.min_duration_ms
    return is_slow_enough and (trace.error or not query.errors_only)


def slowest_first(trace: TraceSummary) -> tuple[float, datetime, str]:
    """Sort key: the longest trace first, then the oldest."""
    return -trace.duration_ms, trace.start, trace.trace_id


def is_trimmed(trace: TraceSummary) -> bool:
    """Whether the span cap cut this trace."""
    return trace.span_count > len(trace.spans)


def limit_to_services(trace: TraceSummary, allowed: AbstractSet[str]) -> TraceSummary | None:
    """`trace` without the spans of services outside `allowed`; None when nothing is left.

    Everything is derived again from the spans that stay, so no count or name describes a hidden one. Span
    attributes are kept as recorded and can still hold the address of a hidden service.
    """
    if trace.spans_by_service.keys() <= allowed:
        return trace
    limited = summarise(span for span in trace.spans if span.service in allowed)
    if limited is None:
        return None
    counts = {name: count for name, count in trace.spans_by_service.items() if name in allowed}
    return limited.model_copy(update={"spans_by_service": counts, "span_count": sum(counts.values())})


def _oldest_first(spans: Iterable[Span]) -> list[Span]:
    return sorted(spans, key=lambda span: (span.start, span.span_id))


def _root_first(span: Span) -> tuple[bool, object, str]:
    return span.parent_span_id is not None, span.start, span.span_id


def _widest_gap(spans: Sequence[Span]) -> CallGap | None:
    gaps = [
        CallGap(caller=c.caller, target=c.target, caller_ms=c.caller_ms, callee_ms=c.callee_ms)
        for c in calls_of(spans)
        if c.target is not None and c.caller_ms is not None
    ]
    return max(gaps, key=lambda gap: gap.caller_ms - (gap.callee_ms or 0), default=None)


def _error_origin(spans: Sequence[Span]) -> FailingSpan | None:
    """The failing span with the most ancestors; the earliest one when several are equally deep."""
    failing = [span for span in spans if span.error and not names_proxy(span.service)]
    if not failing:
        return None
    depths = _depths(spans)
    deepest = max(failing, key=lambda span: depths[span.span_id])
    return FailingSpan(service=deepest.service, operation=deepest.operation, target=target_of(deepest))


def _depths(spans: Iterable[Span]) -> dict[str, int]:
    """How many known ancestors each span has. Every span is visited once, even in a chain of all of them."""
    parents = {span.span_id: span.parent_span_id for span in spans}
    depths: dict[str, int] = {}
    for start in parents:
        path: dict[str, None] = {}  # ordered; broken instrumentation can close it into a circle
        current: str | None = start
        while current in parents and current not in depths and current not in path:
            path[current] = None
            current = parents[current]
        depth = depths.get(current or "", 0)
        for span_id in reversed(path):
            depth += 1
            depths[span_id] = depth
    return depths
