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
from copilot.engine.telemetry.live.reading import stopping
from copilot.engine.telemetry.models import Span, TimeWindow, TraceQuery, UnavailableReason
from copilot.engine.telemetry.sources import JaegerSource, TelemetrySourceError

SLICE: Final = timedelta(minutes=1)  # about 2 MB of JSON at 2 requests per second
MAX_TRACES_PER_SLICE: Final = 1000
MAX_FETCHED_TRACES: Final = 6000
PARALLEL_SEARCHES: Final = 3
LATEST_HIT: Final = timedelta(minutes=1)  # a request of the shop gives up long before
COVERAGE_PRECISION: Final = timedelta(seconds=30)  # near enough to look at every trace in between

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
        self.seen: set[str] = set()  # ids of the traces returned so far
        self._jaeger = jaeger
        self._query = query
        self._deadline = deadline
        self._fetched = 0
        self._unread = _spread(_slices(window))
        if query.errors_only or query.min_duration_ms is not None:
            # Jaeger compares filter and time with the same span, and that one can start after the window.
            self._unread.append(TimeWindow(start=window.end, end=window.end + LATEST_HIT))

    @property
    def truncated(self) -> bool:
        """After `traces`: whether some slice was not read to its end."""
        return bool(self._unread)

    def failures(self, deadline: float) -> "TraceScan":
        """A scan for the failed traces in the slices this one did not finish, without those it returned."""
        scan = TraceScan(self._jaeger, self.window, TraceQuery(errors_only=True), deadline)
        scan._unread = [*self._unread, *scan._unread[-1:]]
        scan.seen = self.seen
        return scan

    async def traces(self) -> AsyncIterator[list[Span]]:
        """The spans of each trace, noise left out; raises `NoAnswerError` when no slice could be read."""
        slices, self._unread = self._unread, []
        is_over = False
        for parts in batched(slices, PARALLEL_SEARCHES):
            if is_over or self._fetched >= MAX_FETCHED_TRACES:
                self._unread.extend(parts)
                continue
            found = await self._read_together(parts)
            is_over = not found
            for spans in chain.from_iterable(found):
                if self._is_new(spans):
                    yield spans
        if len(self._unread) >= len(slices) and self._fetched == 0:
            raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE)
        if self._unread:
            log.info("trace_scan_sampled", slices=len(slices), unread=len(self._unread))

    def _is_new(self, spans: list[Span]) -> bool:
        """Whether the trace belongs to the window; a search finds it in every slice where it has a span."""
        trace_id, start = spans[0].trace_id, min(span.start for span in spans)
        if trace_id in self.seen or not self.window.start <= start < self.window.end:
            return False
        self.seen.add(trace_id)
        return True

    async def _read_together(self, parts: Iterable[TimeWindow]) -> list[list[list[Span]]]:
        """The traces of each part that arrives before the deadline; a part that fails stays unread."""
        now = asyncio.get_running_loop().time()
        tasks = {asyncio.create_task(self._read(part)): part for part in parts}
        async with stopping(list(tasks)):
            timeout = None if self._deadline is None else max(self._deadline - now, 0)
            done, _ = await asyncio.wait(tasks, timeout=timeout)
        found = []
        for task, part in tasks.items():
            error = task.exception() if task in done else None
            if error is not None and not isinstance(error, TelemetrySourceError):
                raise error
            if task in done and error is None:  # the source has logged its own errors
                found.append(task.result())
            else:
                self._unread.append(part)
        return found

    async def _read(self, part: TimeWindow) -> list[list[Span]]:
        found = await self._jaeger.search(part, MAX_TRACES_PER_SLICE, self._query)
        if found.truncated:
            self._unread.append(part)
        ordered = sorted(found.items, key=attrgetter("trace_id"))
        traces = [list(group) for _, group in groupby(ordered, key=attrgetter("trace_id"))]
        self._fetched += len(traces)
        return traces


async def held_part(jaeger: JaegerSource, window: TimeWindow) -> TimeWindow:
    """The part of `window` Jaeger still remembers: it begins with the oldest trace it holds.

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
    around = TimeWindow(start=forgotten, end=held)
    oldest = (await jaeger.search(around, MAX_TRACES_PER_SLICE, TraceQuery())).items
    start = min((span.start for span in oldest), default=held)
    if start >= window.end:
        raise NoAnswerError(UnavailableReason.OUTSIDE_COVERAGE)
    return TimeWindow(start=max(start, window.start), end=window.end)


def _slices(window: TimeWindow) -> list[TimeWindow]:
    count = math.ceil((window.end - window.start) / SLICE)
    starts = [window.start + SLICE * n for n in range(count)]
    return [TimeWindow(start=start, end=min(start + SLICE, window.end)) for start in starts]


def _spread[T](items: Sequence[T]) -> list[T]:
    """`items` in an order whose every beginning is spread evenly over them: 0, 4, 2, 6, 1, 5, 3, 7."""
    bits = max(len(items) - 1, 1).bit_length()
    order = sorted(range(len(items)), key=lambda index: int(f"{index:0{bits}b}"[::-1], 2))
    return [items[index] for index in order]
