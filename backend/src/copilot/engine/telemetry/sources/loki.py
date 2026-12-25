"""Loki log queries with lossless pagination."""

from collections import Counter
from collections.abc import Iterable
from operator import attrgetter
from typing import Final, Literal, NamedTuple

import httpx
from pydantic import BaseModel, Field

from copilot.core.logging import get_logger
from copilot.engine.telemetry.levels import to_level
from copilot.engine.telemetry.models import LogLevel, LogRecord, TimeWindow
from copilot.engine.telemetry.service_names import require_service_name
from copilot.engine.telemetry.sources.errors import source_error
from copilot.engine.telemetry.sources.http import HttpBackend, QueryParams
from copilot.engine.telemetry.sources.result import Fetched
from copilot.engine.telemetry.sources.timestamps import UnixNs, from_unix_ns, to_unix_ns

QUERY_RANGE_PATH: Final = "/loki/api/v1/query_range"
PAGE_LIMIT: Final = 5000  # Loki's default max_entries_limit_per_query
_SERVICE_LABEL: Final = "service_name"
_TRACE_LABEL: Final = "trace_id"
# The severity the app logged, then the one Loki detects in raw Postgres and Redis lines.
_LEVEL_LABELS: Final = ("severity_text", "detected_level")
_PROMOTED_LABELS: Final = frozenset({_SERVICE_LABEL, _TRACE_LABEL, *_LEVEL_LABELS})

log = get_logger(__name__)


class _Stream(BaseModel):
    stream: dict[str, str]
    values: list[tuple[UnixNs, str]]


class _Streams(BaseModel):
    result_type: Literal["streams"] = Field(alias="resultType")
    result: list[_Stream]


class _Response(BaseModel):
    status: str
    data: _Streams | None = None


class _Line(NamedTuple):
    ns: int
    text: str
    labels: tuple[tuple[str, str], ...]


class _Cursor:
    """Where the next page starts, and which lines at that instant were already returned.

    The next page starts at the last timestamp, not after it: more lines may share that nanosecond. The lines
    already seen there come back and are subtracted by count, so genuine repeats survive.
    """

    def __init__(self, start: int) -> None:
        self.start = start
        self.seen: Counter[_Line] = Counter()

    def advance(self, page: list[_Line]) -> list[_Line]:
        """Move past `page` and return its lines that no earlier page had."""
        repeats = self.seen.copy()
        fresh = []
        for line in page:
            if repeats[line] > 0:
                repeats[line] -= 1
            else:
                fresh.append(line)
        last = page[-1].ns if page else self.start
        at_last = Counter(line for line in page if line.ns == last)
        if last > self.start:
            self.start, self.seen = last, at_last
        else:
            self.seen |= at_last
        return fresh

    def skip_instant(self) -> None:
        """Give up on the current nanosecond."""
        self.start += 1
        self.seen = Counter()


class LokiSource:
    """Client for the Loki HTTP API."""

    def __init__(self, client: httpx.AsyncClient, base_url: str) -> None:
        """Use `client` for every request to `base_url`."""
        self._backend = HttpBackend("loki", client, base_url)

    async def query(self, service: str, window: TimeWindow, max_lines: int) -> Fetched[LogRecord]:
        """The first `max_lines` lines of `service` in `window` (end exclusive), oldest first."""
        if max_lines < 1:
            raise ValueError("max_lines must be at least 1")
        selector = f'{{{_SERVICE_LABEL}="{require_service_name(service)}"}}'
        cursor = _Cursor(to_unix_ns(window.start))
        end = to_unix_ns(window.end)
        lines: list[_Line] = []
        skipped = False
        while cursor.start < end and len(lines) <= max_lines:
            # One line beyond the cap proves truncation; the lines already seen come back first.
            limit = min(PAGE_LIMIT, max_lines + 1 - len(lines) + cursor.seen.total())
            page = await self._page(selector, (cursor.start, end), limit)
            fresh = cursor.advance(page)
            lines.extend(fresh)
            if len(page) < limit:
                break
            if not fresh:
                # A whole page shares one nanosecond, and Loki offers no way to page inside it.
                log.warning("loki_lines_skipped", service=service, at_ns=cursor.start)
                skipped = True
                cursor.skip_instant()
        records = [_to_record(service, line) for line in lines[:max_lines]]
        return Fetched(records, truncated=skipped or len(lines) > max_lines)

    async def _page(self, selector: str, span_ns: tuple[int, int], limit: int) -> list[_Line]:
        start, end = span_ns
        params: QueryParams = {
            "query": selector,
            "start": start,
            "end": end,
            "limit": limit,
            "direction": "forward",
        }
        response = await self._backend.get(QUERY_RANGE_PATH, params, _Response)
        if response.status != "success" or response.data is None:
            raise source_error("loki", "query failed")
        return sorted(_lines(response.data.result), key=attrgetter("ns"))


def _lines(streams: Iterable[_Stream]) -> Iterable[_Line]:
    for stream in streams:
        labels = tuple(sorted(stream.stream.items()))
        for ns, text in stream.values:
            yield _Line(ns, text, labels)


def _to_record(service: str, line: _Line) -> LogRecord:
    labels = dict(line.labels)
    return LogRecord(
        ts=from_unix_ns(line.ns),
        service=service,
        level=_level(labels),
        message=line.text,
        trace_id=labels.get(_TRACE_LABEL) or None,
        attributes={key: value for key, value in labels.items() if key not in _PROMOTED_LABELS},
    )


def _level(labels: dict[str, str]) -> LogLevel:
    """The first recognised severity; lines without one (startup banners) count as INFO."""
    for name in _LEVEL_LABELS:
        try:
            return to_level(labels.get(name, ""))
        except ValueError:
            continue
    return LogLevel.INFO
