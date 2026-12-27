"""`log_errors`: the log lines of one service at ERROR, or at WARN and above."""

import asyncio
from collections.abc import Set as AbstractSet
from typing import Final, Literal

from copilot.engine.mcp_server.contracts import LogErrorsArgs
from copilot.engine.mcp_server.tools.answer import Moment, Part, Period, Unavailable, WindowAnswer, fit
from copilot.engine.mcp_server.tools.text import clean_line, clean_name
from copilot.engine.mcp_server.tools.visibility import Visibility
from copilot.engine.telemetry.analysis.tracebacks import exception_text, parse_traceback
from copilot.engine.telemetry.evidence import LogExamples
from copilot.engine.telemetry.levels import levels_from
from copilot.engine.telemetry.models import (
    LogLevel,
    LogQuery,
    LogRecord,
    QueryResult,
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
    """`matched` and `omitted` are exact; the `_at_least` forms replace them when not all was counted.

    `omitted_kinds` counts the kinds of line of which not even one is shown.
    """

    service: str
    partly_read: Literal[True] | None = None
    lines_by_level: dict[LogLevel, int]
    matched: int | None = None
    omitted: int | None = None
    matched_at_least: int | None = None
    omitted_at_least: int | None = None
    omitted_kinds: int | None = None
    lines: list[LogLine]


async def log_errors(
    provider: TelemetryProvider, args: LogErrorsArgs, services: AbstractSet[str]
) -> LogErrorsAnswer | Unavailable:
    """Lines of every kind before repeats of one kind, shown in order of time."""
    if args.service not in services:
        return Unavailable(reason=UnavailableReason.NO_SUCH_SERVICE)
    query = LogQuery(min_level=LogLevel(args.level), contains=args.contains, limit=_MAX_SHOWN)
    found = await provider.log_examples(args.service, args.window, query)
    if found.reason is not None:
        return Unavailable(reason=found.reason)
    return await asyncio.to_thread(_compose, found, args, Visibility.of(provider, services))


def _compose(found: QueryResult[LogExamples], args: LogErrorsArgs, visibility: Visibility) -> LogErrorsAnswer:
    examples = found.items[0]
    total, is_exact = _count_matches(examples, args, is_partial=found.truncated)
    lines = [(record.ts, _line(record, visibility)) for record in examples.lines]

    def build(shown: int) -> LogErrorsAnswer:
        omitted = total - shown or None
        return LogErrorsAnswer(
            window=Period.of(found, args.window),
            truncated=shown < total or found.truncated,
            service=args.service,
            partly_read=True if found.truncated else None,
            lines_by_level=examples.lines_by_level,
            matched=total if is_exact else None,
            omitted=omitted if is_exact else None,
            matched_at_least=None if is_exact else total,
            omitted_at_least=None if is_exact else omitted,
            omitted_kinds=max(examples.kinds - shown, 0) or None,  # one line of every kind comes first
            lines=[line for _, line in sorted(lines[:shown], key=lambda entry: entry[0])],
        )

    return fit(build, len(lines))


def _count_matches(examples: LogExamples, args: LogErrorsArgs, *, is_partial: bool) -> tuple[int, bool]:
    """How many lines match, and whether that is all of them."""
    if not is_partial:
        return examples.matched, True
    if args.contains is not None:
        return examples.matched, False
    # Without a search text the counts per level tell, and those cover the whole window.
    counted = sum(examples.lines_by_level.get(level, 0) for level in levels_from(LogLevel(args.level)))
    return max(counted, examples.matched), True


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
