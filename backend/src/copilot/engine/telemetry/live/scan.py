"""Read the traces of a window from Jaeger, newest part first, within a budget."""

import asyncio
import math
from collections.abc import AsyncIterator, Iterable, Sequence
from datetime import datetime, timedelta
from itertools import batched, chain, groupby
from operator import attrgetter
from typing import Final

from copilot.core.logging import get_logger
from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.limits import MAX_WINDOW
from copilot.engine.telemetry.models import Span, TimeWindow, TraceQuery, UnavailableReason
from copilot.engine.telemetry.sources import JaegerSource, TelemetrySourceError

SLICE: Final = timedelta(minutes=1)  # about 2 MB of JSON at 2 requests per second
MAX_TRACES_PER_SLICE: Final = 1000
MAX_FETCHED_TRACES: Final = 6000
PARALLEL_SEARCHES: Final = 3
COVERAGE_PRECISION: Final = timedelta(seconds=30)

log = get_logger(__name__)


class TraceScan:
    """One pass over the traces that started in `window`.

    The slices are read in an order that spreads them over the window. When the budget or the time runs out
    or a slice cannot be read, the rest is still a sample of the whole window, and `truncated` is set.
    """

    def __init__(
        self, jaeger: JaegerSource, window: TimeWindow, query: TraceQuery, deadline: float | None = None
    ) -> None:
        """Prepare a scan for traces that can match `query`; it stops at `deadline` (event loop time)."""
        self.window = window
        self.truncated = False
        self._jaeger = jaeger
        self._query = query
        self._deadline = deadline
        self._fetched = 0

    async def traces(self) -> AsyncIterator[list[Span]]:
        """The spans of each trace, noise left out; raises `NoAnswerError` when no slice could be read."""
        slices = _spread(_slices(self.window))
        read = 0
        for parts in batched(slices, PARALLEL_SEARCHES):
            found = await self._read_together(parts) if self._fetched < MAX_FETCHED_TRACES else []
            if not found:
                break
            read += len(found)
            for spans in chain.from_iterable(found):
                yield spans
        if read == 0:
            raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE)
        if read < len(slices):
            self.truncated = True
            log.info("trace_scan_sampled", slices=len(slices), read=read)

    async def _read_together(self, parts: Iterable[TimeWindow]) -> list[list[list[Span]]]:
        """The traces of each part that arrives before the deadline; a part that fails is left out."""
        now = asyncio.get_running_loop().time()
        tasks = [asyncio.create_task(self._read(part)) for part in parts]
        try:
            done, _ = await asyncio.wait(tasks, timeout=self._deadline and max(self._deadline - now, 0))
        finally:
            for task in tasks:
                task.cancel()
        finished = [task for task in tasks if task in done]
        for error in filter(None, (task.exception() for task in finished)):
            if not isinstance(error, TelemetrySourceError):  # the source has logged its own errors
                raise error
        return [task.result() for task in finished if task.exception() is None]

    async def _read(self, part: TimeWindow) -> list[list[Span]]:
        found = await self._jaeger.search(part, MAX_TRACES_PER_SLICE, self._query)
        self.truncated |= found.truncated
        ordered = sorted(found.items, key=attrgetter("trace_id"))
        traces = [list(group) for _, group in groupby(ordered, key=attrgetter("trace_id"))]
        self._fetched += len(traces)
        # A search also finds traces with only a later span in this part; another part has them as its own.
        return [spans for spans in traces if part.start <= min(span.start for span in spans) < part.end]


async def held_part(jaeger: JaegerSource, window: TimeWindow) -> TimeWindow:
    """The part of `window` Jaeger still remembers, to within `COVERAGE_PRECISION`.

    Jaeger drops its oldest traces when its memory is full and does not say so: without this check a window it
    has forgotten looks like one without traffic. It remembers a time if it holds an older trace. Raises
    `NoAnswerError` when it holds nothing from the window or before.
    """

    async def holds_older(moment: datetime) -> bool:
        before = TimeWindow(start=moment - MAX_WINDOW, end=moment - timedelta(microseconds=1))
        return bool((await jaeger.search(before, 1, TraceQuery())).items)

    if await holds_older(window.start):
        return window
    if not await holds_older(window.end):
        raise NoAnswerError(UnavailableReason.OUTSIDE_COVERAGE)
    forgotten, held = window.start, window.end
    while held - forgotten > COVERAGE_PRECISION:
        middle = forgotten + (held - forgotten) / 2
        if await holds_older(middle):
            held = middle
        else:
            forgotten = middle
    return TimeWindow(start=forgotten, end=window.end)


def _slices(window: TimeWindow) -> list[TimeWindow]:
    count = math.ceil((window.end - window.start) / SLICE)
    starts = [window.start + SLICE * n for n in range(count)]
    return [TimeWindow(start=start, end=min(start + SLICE, window.end)) for start in starts]


def _spread[T](items: Sequence[T]) -> list[T]:
    """`items` in an order whose every beginning is spread evenly over them: 0, 4, 2, 6, 1, 5, 3, 7."""
    bits = max(len(items) - 1, 1).bit_length()
    order = sorted(range(len(items)), key=lambda index: int(f"{index:0{bits}b}"[::-1], 2))
    return [items[index] for index in order]
