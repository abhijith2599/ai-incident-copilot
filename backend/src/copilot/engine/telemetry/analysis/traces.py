"""What a trace summary says, whichever backend the spans came from."""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Final

from copilot.engine.telemetry.analysis.calls import calls_of, distinct, names_proxy, target_of
from copilot.engine.telemetry.limits import MAX_SPANS_PER_TRACE
from copilot.engine.telemetry.models import CallGap, FailingSpan, Span, TraceQuery, TraceSummary

# Spans of the ASGI server's own messages and of the connection pool's cleanup: nothing happens in them.
NOISE_OPERATION_SUFFIXES: Final = (" http send", " http receive")
NOISE_STATEMENT: Final = "SELECT pg_advisory_unlock_all()"
STATEMENT_ATTRIBUTE: Final = "db.statement"


def is_noise(span: Span) -> bool:
    """Whether a span only shows framework or connection-pool housekeeping."""
    statement = str(span.attributes.get(STATEMENT_ATTRIBUTE, ""))
    return span.operation.endswith(NOISE_OPERATION_SUFFIXES) or statement.startswith(NOISE_STATEMENT)


def summarise(spans: Iterable[Span]) -> TraceSummary | None:
    """Summary of one trace; None when only noise is left.

    The earliest root span names the trace and gives its duration, or the earliest span when no root arrived.
    Only the list of spans is capped: everything else describes the whole trace.
    """
    unique = list(distinct(span for span in spans if not is_noise(span)).values())
    if not unique:
        return None
    kept = sorted(unique, key=_root_first)[:MAX_SPANS_PER_TRACE]
    main = kept[0]
    return TraceSummary(
        trace_id=main.trace_id,
        root_service=main.service,
        root_operation=main.operation,
        start=unique[0].start,
        duration_ms=main.duration_ms,
        error=any(span.error for span in unique),
        span_count=len(unique),
        spans_by_service=dict(sorted(Counter(span.service for span in unique).items())),
        spans=sorted(kept, key=lambda span: (span.start, span.span_id)),
        widest_gap=_widest_gap(unique),
        error_origin=_error_origin(unique),
    )


def matches(trace: TraceSummary, query: TraceQuery) -> bool:
    """Whether a trace passes the filters of `query`."""
    is_slow_enough = query.min_duration_ms is None or trace.duration_ms >= query.min_duration_ms
    return is_slow_enough and (trace.error or not query.errors_only)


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
    by_id = {span.span_id: span for span in spans}
    deepest = max(failing, key=lambda span: _depth(span, by_id))
    return FailingSpan(service=deepest.service, operation=deepest.operation, target=target_of(deepest))


def _depth(span: Span, by_id: Mapping[str, Span]) -> int:
    seen: set[str] = set()  # broken instrumentation can produce a parent cycle
    current: Span | None = span
    while current is not None and current.span_id not in seen:
        seen.add(current.span_id)
        current = by_id.get(current.parent_span_id or "")
    return len(seen)
