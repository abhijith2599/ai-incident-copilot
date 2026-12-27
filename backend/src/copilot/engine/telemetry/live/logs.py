"""Read the log lines of a whole window, several parts of it at once."""

import asyncio
from collections import Counter
from typing import Final, NamedTuple

from copilot.engine.telemetry.analysis.answers import NoAnswerError, split
from copilot.engine.telemetry.live.reading import read, stopping
from copilot.engine.telemetry.models import LogLevel, LogRecord, TimeWindow, UnavailableReason
from copilot.engine.telemetry.sources import Fetched, LineFilter, LokiSource, TelemetrySourceError

LOG_PARTS: Final = 4
MAX_LINES_PER_PART: Final = 3000


class WindowLines(NamedTuple):
    """The lines that passed a filter, and the count of all lines per level."""

    records: list[LogRecord]
    counts: Counter[LogLevel]
    is_cut: bool  # not every matching line was read


async def read_window(loki: LokiSource, service: str, window: TimeWindow, where: LineFilter) -> WindowLines:
    """The lines of `service` that pass `where`, and how many lines it wrote at each level.

    The window is read in `LOG_PARTS` parts. When a part holds more than `MAX_LINES_PER_PART` such lines, or
    cannot be read in time, the others still show the rest of the window. The counts are always complete.
    Raises `NoAnswerError` without them, or when no part could be read.
    """
    counting = asyncio.create_task(loki.count_by_level(service, window))
    reading = [
        asyncio.create_task(loki.query(service, part, MAX_LINES_PER_PART, where=where))
        for part in split(window, LOG_PARTS)
    ]
    async with stopping([counting]), stopping(reading):
        counts = await read(counting)
        results = await asyncio.gather(*reading, return_exceptions=True)
    parts = [result for result in results if isinstance(result, Fetched)]
    if unexpected := [r for r in results if not isinstance(r, Fetched | TelemetrySourceError)]:
        raise unexpected[0]
    if not parts:
        raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE)
    is_cut = len(parts) < len(reading) or any(part.truncated for part in parts)
    return WindowLines([record for part in parts for record in part.items], counts, is_cut)
