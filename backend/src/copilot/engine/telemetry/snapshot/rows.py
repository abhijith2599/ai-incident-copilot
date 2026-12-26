"""Turn DuckDB result rows into telemetry models."""

import json
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from itertools import groupby
from operator import itemgetter
from typing import Any

from copilot.engine.telemetry.analysis.traces import summarise
from copilot.engine.telemetry.levels import LEVEL_ALIASES, levels_from, to_level
from copilot.engine.telemetry.models import LogLevel, LogRecord, MetricPoint, Span, TraceSummary

Row = tuple[Any, ...]


def level_spellings(minimum: LogLevel) -> list[str]:
    """Every raw spelling in the files that normalises to `minimum` or to a more severe level."""
    levels = levels_from(minimum)
    return [*levels, *(raw for raw, canonical in LEVEL_ALIASES.items() if canonical in levels)]


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


def _attributes(raw: str | None) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(raw) if raw else {}
    return parsed


def to_metric_point(row: Row) -> MetricPoint:
    """Map a `(ts, value)` row."""
    return MetricPoint(ts=_utc(row[0]), value=float(row[1]))


def to_log_record(row: Row) -> LogRecord:
    """Map a logs row."""
    return LogRecord(
        ts=_utc(row[0]),
        service=row[1],
        level=to_level(str(row[2])),
        message=row[3],
        trace_id=row[4],
        attributes=_attributes(row[5]),
    )


def to_level_counts(found: Iterable[Row]) -> Counter[LogLevel]:
    """Add up `(level, count)` rows whose spellings mean the same level."""
    counts: Counter[LogLevel] = Counter()
    for level, count in found:
        counts[to_level(str(level))] += count
    return counts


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


def to_trace_summaries(trace_ids: Sequence[str], span_rows: Iterable[Row]) -> list[TraceSummary]:
    """Group span rows, each ending with its trace's true span count, into summaries in `trace_ids` order."""
    found: dict[str, TraceSummary | None] = {}
    for trace_id, group in groupby(span_rows, key=itemgetter(0)):
        trace_rows = list(group)
        found[trace_id] = summarise(map(to_span, trace_rows), trace_rows[0][-1])
    return [trace for trace_id in trace_ids if (trace := found.get(trace_id))]
