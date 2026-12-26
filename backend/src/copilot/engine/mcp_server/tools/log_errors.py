"""`log_errors`: the log lines of one service at ERROR, or at WARN and above."""

import asyncio
from collections import Counter
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from typing import Final

from copilot.engine.mcp_server.contracts import LogErrorsArgs
from copilot.engine.mcp_server.tools.answer import Moment, Part, Period, Unavailable, WindowAnswer, fit
from copilot.engine.mcp_server.tools.text import clean_line, clean_name
from copilot.engine.mcp_server.tools.visibility import Visibility
from copilot.engine.telemetry.analysis.normalise import normalise
from copilot.engine.telemetry.analysis.tracebacks import exception_text, parse_traceback
from copilot.engine.telemetry.levels import levels_from
from copilot.engine.telemetry.limits import MAX_LOGS
from copilot.engine.telemetry.models import (
    LogLevel,
    LogQuery,
    LogRecord,
    QueryResult,
    TimeWindow,
    UnavailableReason,
)
from copilot.engine.telemetry.provider import TelemetryProvider

# The only log attributes that are ever shown; everything else stays on the server.
_ERROR: Final = "error"
_DETAIL: Final = "detail"
_UPSTREAM: Final = "upstream"
_STATUS: Final = "status"
_MAX_SHOWN: Final = 50  # more never fit, and preparing them takes time


class LogLine(Part):
    """One line. `exception` is the last line of its traceback and `app_frame` the deepest of our own code."""

    at: Moment
    level: LogLevel
    message: str
    error: str | None = None
    detail: str | None = None
    upstream: str | None = None
    http_status: str | None = None
    exception: str | None = None
    app_frame: str | None = None
    trace_id: str | None = None


class LogErrorsAnswer(WindowAnswer):
    """`matched` counts every matching line; `matched_at_least` replaces it when nobody counted them all."""

    service: str
    lines_by_level: dict[LogLevel, int] | None = None
    matched: int | None = None
    matched_at_least: int | None = None
    omitted: int | None = None
    lines: list[LogLine]


async def log_errors(
    provider: TelemetryProvider, args: LogErrorsArgs, services: AbstractSet[str]
) -> LogErrorsAnswer | Unavailable:
    """Lines of every kind before repeats of one kind, shown in order of time."""
    if args.service not in services:
        return Unavailable(reason=UnavailableReason.NO_SUCH_SERVICE)
    level = LogLevel(args.level)
    query = LogQuery(min_level=level, contains=args.contains, limit=MAX_LOGS)
    found = await provider.search_logs(args.service, args.window, query)
    if found.reason is not None:
        return Unavailable(reason=found.reason)
    counts = await _count_levels(provider, args.service, args.window)
    return await asyncio.to_thread(_compose, found, args, counts, Visibility.of(provider, services))


def _compose(
    found: QueryResult[LogRecord],
    args: LogErrorsArgs,
    counts: dict[LogLevel, int] | None,
    visibility: Visibility,
) -> LogErrorsAnswer:
    matched = _count_matches(found, args, counts)
    total = len(found.items) if matched is None else matched
    ranked = _most_telling_first(found.items)
    lines = [(record.ts, _line(record, visibility)) for record in ranked[:_MAX_SHOWN]]

    def build(shown: int) -> LogErrorsAnswer:
        return LogErrorsAnswer(
            window=Period.of(found, args.window),
            truncated=shown < total or found.truncated,
            service=args.service,
            lines_by_level=counts,
            matched=matched,
            matched_at_least=total if matched is None else None,
            omitted=total - shown or None,
            lines=[line for _, line in sorted(lines[:shown], key=lambda entry: entry[0])],
        )

    return fit(build, len(lines))


async def _count_levels(
    provider: TelemetryProvider, service: str, window: TimeWindow
) -> dict[LogLevel, int] | None:
    report = await provider.error_signatures(service, window)
    return report.items[0].lines_by_level if report.items else None


def _count_matches(
    found: QueryResult[LogRecord], args: LogErrorsArgs, counts: dict[LogLevel, int] | None
) -> int | None:
    if not found.truncated:
        return len(found.items)
    if args.contains is not None or counts is None:
        return None
    return sum(counts.get(level, 0) for level in levels_from(LogLevel(args.level)))


def _most_telling_first(records: Sequence[LogRecord]) -> list[LogRecord]:
    """The first line of each kind, then the second of each, and so on; errors come before warnings."""
    seen: Counter[tuple[str, ...]] = Counter()
    ranked: list[tuple[int, bool, int]] = []
    for index, record in enumerate(records):
        kind = _kind(record)
        ranked.append((seen[kind], record.level is not LogLevel.ERROR, index))
        seen[kind] += 1
    return [records[index] for _, _, index in sorted(ranked)]


def _kind(record: LogRecord) -> tuple[str, ...]:
    traceback = parse_traceback(exception_text(record))
    place = (traceback.type, *traceback.app_frames) if traceback else ()
    attributes = (str(record.attributes.get(name, "")) for name in (_ERROR, _UPSTREAM, _STATUS))
    return (record.level.value, normalise(record.message), *attributes, *place)


def _line(record: LogRecord, visibility: Visibility) -> LogLine:
    traceback = parse_traceback(exception_text(record))
    upstream = _attribute(record, _UPSTREAM)
    return LogLine(
        at=record.ts,
        level=record.level,
        message=clean_line(record.message),
        error=_attribute(record, _ERROR),
        detail=_attribute(record, _DETAIL),
        upstream=visibility.address(upstream),
        http_status=_attribute(record, _STATUS),
        exception=clean_line(traceback.line) if traceback else None,
        app_frame=clean_name(traceback.app_frames[0]) if traceback and traceback.app_frames else None,
        trace_id=clean_name(record.trace_id) if record.trace_id else None,
    )


def _attribute(record: LogRecord, name: str) -> str | None:
    value = record.attributes.get(name)
    return clean_name(value) if isinstance(value, str | int) and value != "" else None
