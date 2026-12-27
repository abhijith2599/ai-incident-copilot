"""Turn DuckDB result rows into telemetry models."""

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from itertools import groupby
from operator import itemgetter
from typing import Any

from copilot.engine.telemetry.analysis.search import matching
from copilot.engine.telemetry.analysis.traces import TraceTotals, summarise
from copilot.engine.telemetry.levels import LEVEL_ALIASES, levels_from, to_level
from copilot.engine.telemetry.models import LogLevel, LogQuery, LogRecord, MetricPoint, Span, TraceSummary

Row = tuple[Any, ...]


def level_spellings(minimum: LogLevel) -> list[str]:
    """Every raw spelling in the files that normalises to `minimum` or to a more severe level."""
    levels = levels_from(minimum)
    return [*levels, *(raw for raw, canonical in LEVEL_ALIASES.items() if canonical in levels)]


def log_filters(
    query: LogQuery,
) -> tuple[list[str] | None, list[str] | None, str | None, str | None, str | None]:
    """The filter parameters of `queries.MATCHING_LINES`."""
    levels = level_spellings(query.min_level) if query.min_level else None
    return levels, levels, query.contains, query.contains, query.contains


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


def to_matching_records(found: Iterable[Row], query: LogQuery) -> Iterator[LogRecord]:
    """Map the rows of `queries.MATCHING_LINES`, without those that match only in a masked secret."""
    return matching(map(to_log_record, found), query.contains)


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


def to_trace_totals(found: Iterable[Row]) -> dict[str, TraceTotals]:
    """Collect `(trace id, service, spans, has errors)` rows by trace."""
    by_trace: dict[str, list[Row]] = defaultdict(list)
    for row in found:
        by_trace[row[0]].append(row)
    return {
        trace_id: TraceTotals({row[1]: row[2] for row in group}, any(row[3] for row in group))
        for trace_id, group in by_trace.items()
    }


def to_trace_summaries(
    totals: Mapping[str, TraceTotals], span_rows: Iterable[Row]
) -> dict[str, TraceSummary]:
    """Group span rows, sorted by trace, into summaries by trace id."""
    found = {
        trace_id: summarise(map(to_span, group), totals[trace_id])
        for trace_id, group in groupby(span_rows, key=itemgetter(0))
    }
    return {trace_id: trace for trace_id, trace in found.items() if trace is not None}
