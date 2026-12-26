"""When the processes of a service started, read from what the web server logs at that moment."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Final

from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.limits import MAX_LOGS
from copilot.engine.telemetry.models import (
    LogQuery,
    LogRecord,
    QueryResult,
    TimeWindow,
    UnavailableReason,
)
from copilot.engine.telemetry.service_names import DATABASE_SERVICES

START_LINE: Final = "Started server process"
_SearchLogs = Callable[[str, TimeWindow, LogQuery], Awaitable[QueryResult[LogRecord]]]


async def find_process_starts(
    search_logs: _SearchLogs, service: str, window: TimeWindow
) -> QueryResult[datetime]:
    """The start times inside `window`, oldest first.

    Databases never log this line, so for them the answer is unknown, not "no start".
    """
    if service in DATABASE_SERVICES:
        raise NoAnswerError(UnavailableReason.NO_SUCH_SERIES)
    found = await search_logs(service, window, LogQuery(contains=START_LINE, limit=MAX_LOGS))
    if found.reason is not None:
        raise NoAnswerError(found.reason)
    starts = [record.ts for record in found.items if record.message.startswith(START_LINE)]
    return QueryResult.ok(starts, found.truncated, window=found.window)
