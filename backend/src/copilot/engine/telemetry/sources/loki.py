"""Loki log queries with lossless pagination."""

import asyncio
import math
from collections import Counter
from collections.abc import Callable, Iterable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timedelta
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
QUERY_PATH: Final = "/loki/api/v1/query"
PAGE_LIMIT: Final = 5000  # Loki's default max_entries_limit_per_query
_SERVICE_LABEL: Final = "service_name"
_TRACE_LABEL: Final = "trace_id"
# The severity the app logged, then the one Loki detects in raw Postgres and Redis lines.
LEVEL_LABELS: Final = ("severity_text", "detected_level")
_PROMOTED_LABELS: Final = frozenset({_SERVICE_LABEL, _TRACE_LABEL, *LEVEL_LABELS})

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


class _Sample(BaseModel):
    metric: dict[str, str]
    value: tuple[float, float]


class _Vector(BaseModel):
    result_type: Literal["vector"] = Field(alias="resultType")
    result: list[_Sample]


class _CountResponse(BaseModel):
    status: str
    data: _Vector | None = None


class _Line(NamedTuple):
    ns: int
    text: str
    labels: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class LineFilter:
    """Which lines to return: `logql` narrows the search in Loki and `accepts` has the last word.

    Loki may hold any number of lines that `accepts` refuses, so the reading is bounded as well: it stops
    after `max_scanned` lines or at `deadline` (event loop time), and returns what it has as truncated.
    """

    logql: str = ""
    accepts: Callable[[LogRecord], bool] | None = None
    page_size: int | None = None  # None: as many lines as are still wanted
    max_scanned: float = math.inf
    deadline: float | None = None


_EVERY_LINE: Final = LineFilter()


class _Cursor:
    """What is left to read, and which lines at its edge were already returned.

    Pages move from the start forwards or, for `newest`, from the end backwards. The next page includes the
    last timestamp seen: more lines may share that nanosecond. The lines already seen there come back and are
    subtracted by count, so genuine repeats survive.
    """

    def __init__(self, start: int, end: int, newest: bool) -> None:
        self.start = start
        self.end = end
        self.newest = newest
        self.seen: Counter[_Line] = Counter()
        self._edge: int | None = None

    def advance(self, page: list[_Line]) -> list[_Line]:
        """Move past `page` and return its lines that no earlier page had."""
        if not page:
            return []
        repeats = self.seen.copy()
        fresh = []
        for line in page:
            if repeats[line] > 0:
                repeats[line] -= 1
            else:
                fresh.append(line)
        edge = page[-1].ns
        at_edge = Counter(line for line in page if line.ns == edge)
        self.seen = self.seen | at_edge if edge == self._edge else at_edge
        self._move_to(edge)
        return fresh

    def skip_instant(self) -> None:
        """Give up on the current nanosecond."""
        if self.newest:
            self.end -= 1
        else:
            self.start += 1
        self.seen = Counter()

    def _move_to(self, edge: int) -> None:
        self._edge = edge
        if self.newest:
            self.end = edge + 1  # `end` is exclusive
        else:
            self.start = edge


class LokiSource:
    """Client for the Loki HTTP API."""

    def __init__(self, client: httpx.AsyncClient, base_url: str) -> None:
        """Use `client` for every request to `base_url`."""
        self._backend = HttpBackend("loki", client, base_url)

    async def query(
        self,
        service: str,
        window: TimeWindow,
        max_lines: int,
        *,
        newest: bool = False,
        where: LineFilter | None = None,
    ) -> Fetched[LogRecord]:
        """Lines of `service` in `window` (end exclusive) that pass `where`, oldest first.

        When there are more than `max_lines`, the first ones are kept, or the last ones if `newest` is set.
        """
        if max_lines < 1:
            raise ValueError("max_lines must be at least 1")
        where = where or _EVERY_LINE
        logql = f"{_selector(service)}{where.logql}"
        cursor = _Cursor(to_unix_ns(window.start), to_unix_ns(window.end), newest)
        records: list[LogRecord] = []
        scanned, is_cut = 0, False
        while cursor.start < cursor.end and len(records) <= max_lines:
            # One line beyond the cap proves truncation; the lines already seen come back first.
            wanted = where.page_size or max_lines + 1 - len(records)
            limit = min(PAGE_LIMIT, wanted + cursor.seen.total())
            page = await self._page_within(where, scanned, logql, cursor, limit)
            if page is None:
                is_cut = True
                break
            scanned += len(page)
            fresh = cursor.advance(page)
            records.extend(filter(where.accepts, (_to_record(service, line) for line in fresh)))
            if len(page) < limit:
                break
            if not fresh:
                # A whole page shares one nanosecond, and Loki offers no way to page inside it.
                log.warning("loki_lines_skipped", service=service, at_ns=page[-1].ns)
                is_cut = True
                cursor.skip_instant()
        kept = records[:max_lines]
        return Fetched(kept[::-1] if newest else kept, truncated=is_cut or len(records) > max_lines)

    async def first_line_at(self, services: AbstractSet[str], window: TimeWindow) -> datetime | None:
        """When the first line of any of `services` in `window` (end exclusive) was written."""
        names = "|".join(sorted(map(require_service_name, services)))
        cursor = _Cursor(to_unix_ns(window.start), to_unix_ns(window.end), newest=False)
        page = await self._page(f'{{{_SERVICE_LABEL}=~"{names}"}}', cursor, 1)
        return from_unix_ns(page[0].ns) if page else None

    async def count_by_level(self, service: str, window: TimeWindow) -> Counter[LogLevel]:
        """How many lines `service` wrote at each level in `window` (end exclusive).

        LogQL counts whole milliseconds, so a window that is not a multiple of one begins up to 1 ms early.
        """
        milliseconds = math.ceil((window.end - window.start) / timedelta(milliseconds=1))
        labels = ", ".join(LEVEL_LABELS)
        params: QueryParams = {
            "query": f"sum by ({labels}) (count_over_time({_selector(service)}[{milliseconds}ms]))",
            # LogQL ranges leave out their start and include their end.
            "time": to_unix_ns(window.end) - 1,
        }
        response = await self._backend.get(QUERY_PATH, params, _CountResponse)
        if response.status != "success" or response.data is None:
            raise source_error("loki", "query failed")
        counts: Counter[LogLevel] = Counter()
        for sample in response.data.result:
            counts[_level(sample.metric)] += round(sample.value[1])
        return counts

    async def _page_within(
        self, bounds: LineFilter, scanned: int, logql: str, cursor: _Cursor, limit: int
    ) -> list[_Line] | None:
        """The next page, or None when the bounds end the reading; running out of time at once is an error."""
        if scanned >= bounds.max_scanned:
            return None
        try:
            async with asyncio.timeout_at(bounds.deadline):
                return await self._page(logql, cursor, limit)
        except TimeoutError as exc:
            if scanned == 0:
                raise source_error("loki", "no page arrived in time") from exc
            return None

    async def _page(self, logql: str, cursor: _Cursor, limit: int) -> list[_Line]:
        """One page in reading order: ascending, or descending for `newest`."""
        params: QueryParams = {
            "query": logql,
            "start": cursor.start,
            "end": cursor.end,
            "limit": limit,
            "direction": "backward" if cursor.newest else "forward",
        }
        response = await self._backend.get(QUERY_RANGE_PATH, params, _Response)
        if response.status != "success" or response.data is None:
            raise source_error("loki", "query failed")
        return sorted(_lines(response.data.result), key=attrgetter("ns"), reverse=cursor.newest)


def _selector(service: str) -> str:
    return f'{{{_SERVICE_LABEL}="{require_service_name(service)}"}}'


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
    for name in LEVEL_LABELS:
        try:
            return to_level(labels.get(name, ""))
        except ValueError:
            continue
    return LogLevel.INFO
