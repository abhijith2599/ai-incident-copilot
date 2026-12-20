"""Turn DuckDB result rows into telemetry models."""

import json
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Final

from copilot.engine.telemetry.models import LogLevel, LogRecord, MetricPoint, Span, TraceSummary

Row = tuple[Any, ...]
_LEVEL_ALIASES: Final = {"WARNING": "WARN", "FATAL": "ERROR", "CRITICAL": "ERROR", "TRACE": "DEBUG"}


def level_spellings(level: LogLevel) -> list[str]:
    """Every raw spelling in the files that normalises to `level`."""
    return [level.value, *(raw for raw, canonical in _LEVEL_ALIASES.items() if canonical == level.value)]


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


def _attributes(raw: str | None) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(raw) if raw else {}
    return parsed


def to_metric_point(row: Row) -> MetricPoint:
    """Map a `(bucket, avg)` row."""
    return MetricPoint(ts=_utc(row[0]), value=float(row[1]))


def to_log_record(row: Row) -> LogRecord:
    """Map a logs row."""
    level = str(row[2]).upper()
    return LogRecord(
        ts=_utc(row[0]),
        service=row[1],
        level=LogLevel(_LEVEL_ALIASES.get(level, level)),
        message=row[3],
        trace_id=row[4],
        attributes=_attributes(row[5]),
    )


def to_span(row: Row) -> Span:
    """Map a spans row."""
    return Span(
        trace_id=row[0],
        span_id=row[1],
        parent_span_id=row[2],
        service=row[3],
        operation=row[4],
        start=_utc(row[5]),
        duration_ms=row[6],
        error=bool(row[7]),
        attributes=_attributes(row[8]),
    )


def to_trace_summaries(trace_ids: Sequence[str], span_rows: Sequence[Row]) -> tuple[list[TraceSummary], bool]:
    """Group span rows into summaries in `trace_ids` order; the flag marks a trace trimmed by the span cap."""
    by_trace: dict[str, list[Span]] = defaultdict(list)
    totals: dict[str, int] = {}
    for row in span_rows:
        by_trace[row[0]].append(to_span(row))
        totals[row[0]] = row[9]
    summaries = [_summarise(by_trace[tid], totals[tid]) for tid in trace_ids if tid in by_trace]
    trimmed = any(summary.span_count > len(summary.spans) for summary in summaries)
    return summaries, trimmed


def _summarise(spans: list[Span], total: int) -> TraceSummary:
    root = next((s for s in spans if s.parent_span_id is None), spans[0])
    return TraceSummary(
        trace_id=root.trace_id,
        root_service=root.service,
        root_operation=root.operation,
        start=min(s.start for s in spans),
        duration_ms=root.duration_ms,
        error=any(s.error for s in spans),
        span_count=total,
        spans=spans,
    )
