"""Tell a quiet window from one that nobody recorded, or only in part.

"Nothing happened" is only true for time that was recorded: a backend forgets, the laptop sleeps, and the
stack is not always up. So every query first asks when the recording of its window began and whether
it broke off.
"""

import asyncio
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Final, NamedTuple

from copilot.core.logging import get_logger
from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.limits import MAX_WINDOW, MIN_STEP_S
from copilot.engine.telemetry.live.reading import read
from copilot.engine.telemetry.models import TimeWindow, TraceQuery, UnavailableReason
from copilot.engine.telemetry.sources import TelemetrySourceError, TelemetrySources

# All telemetry arrives through the collector. Two scrapes fit into the range; a plain `up` would look back
# over five minutes and cover the start of an outage.
COLLECTING: Final = 'count(max_over_time(up{job="otel-collector"}[30s]) == 1)'
MAX_GAP: Final = timedelta(minutes=1)  # a busy laptop misses a scrape or two without losing any telemetry
_LOOKBACK: Final = "present_over_time(({promql})[{minutes}m:1m])"

log = get_logger(__name__)


class Recording(NamedTuple):
    """The part of a window that was recorded, from its first sign of life on."""

    window: TimeWindow
    is_partial: bool  # the recording broke off for more than `MAX_GAP`, or nobody can tell
    is_checked: bool = True


async def recorded_metrics(sources: TelemetrySources, window: TimeWindow) -> Recording:
    """When metrics were collected; raises `NoAnswerError` when they never were in `window`."""
    return _from_samples(await read(_collector_samples(sources, window)), window)


async def recorded_spans(sources: TelemetrySources, window: TimeWindow, deadline: float) -> Recording:
    """Like `recorded_metrics`; without an answer from Prometheus until `deadline` it stays unknown."""
    samples = await _samples_in_time(sources, window, deadline)
    if samples is None:
        return Recording(window, is_partial=True, is_checked=False)
    return _from_samples(samples, window)


async def recorded_logs(
    sources: TelemetrySources, services: AbstractSet[str], window: TimeWindow, deadline: float
) -> Recording:
    """When logs were collected; raises `NoAnswerError` when no service has a line in `window`.

    A running system always logs something, so the recording begins with the first line of any service. A line
    shortly before the window shows that it had begun already.
    """
    recorded = window
    before = TimeWindow(start=window.start - MAX_GAP, end=window.start)
    if await read(sources.loki.first_line_at(services, before)) is None:
        first = await read(sources.loki.first_line_at(services, window))
        if first is None:
            raise NoAnswerError(UnavailableReason.OUTSIDE_COVERAGE)
        recorded = TimeWindow(start=max(first, window.start), end=window.end)
    samples = await _samples_in_time(sources, recorded, deadline)
    is_partial = samples is None or _has_gap(samples, recorded)
    return Recording(recorded, is_partial, is_checked=samples is not None)


async def require_series(sources: TelemetrySources, promql: str, now: datetime) -> None:
    """Raise `NoAnswerError` unless the query had a value, NaN included, at any time within the retention."""
    lookback = _LOOKBACK.format(promql=promql, minutes=sources.metric_retention // timedelta(minutes=1))
    latest = TimeWindow(start=now - timedelta(seconds=MIN_STEP_S), end=now)
    if not await read(sources.prometheus.range(lookback, latest, MIN_STEP_S)):
        raise NoAnswerError(UnavailableReason.NO_SUCH_SERIES)


async def require_lines(sources: TelemetrySources, service: str, window: TimeWindow) -> None:
    """Raise `NoAnswerError` for a service whose logs nobody collects.

    It looks as far back as a snapshot reaches: Redis only ever logs its own start.
    """
    recent = TimeWindow(start=window.end - MAX_WINDOW, end=window.end)
    if await read(sources.loki.first_line_at({service}, recent)) is None:
        raise NoAnswerError(UnavailableReason.NO_SUCH_SERIES)


async def require_traces(sources: TelemetrySources, recording: Recording) -> None:
    """Raise `NoAnswerError` when neither the collector nor any trace shows that spans were recorded."""
    if recording.is_checked:
        return
    if not (await read(sources.jaeger.search(recording.window, 1, TraceQuery()))).items:
        raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE)


async def _collector_samples(sources: TelemetrySources, window: TimeWindow) -> list[datetime]:
    return [point.ts for point in await sources.prometheus.range(COLLECTING, window, MIN_STEP_S)]


async def _samples_in_time(
    sources: TelemetrySources, window: TimeWindow, deadline: float
) -> list[datetime] | None:
    try:
        async with asyncio.timeout_at(deadline):
            return await _collector_samples(sources, window)
    except (TelemetrySourceError, TimeoutError) as exc:
        log.warning("recording_not_checked", reason=type(exc).__name__)
        return None


def _from_samples(samples: Sequence[datetime], window: TimeWindow) -> Recording:
    if not samples:
        raise NoAnswerError(UnavailableReason.OUTSIDE_COVERAGE)
    recorded = TimeWindow(start=max(samples[0], window.start), end=window.end)
    return Recording(recorded, _has_gap(samples, recorded))


def _has_gap(samples: Sequence[datetime], window: TimeWindow) -> bool:
    return any(later - earlier > MAX_GAP for earlier, later in pairwise([window.start, *samples, window.end]))
