"""Tell a quiet window from one that nobody recorded.

An empty answer is only "nothing happened" if the backend was collecting at the time: the laptop sleeps, and
the stack is not always up. So the checks here run when a query found nothing.
"""

from collections.abc import Set as AbstractSet
from datetime import datetime, timedelta
from typing import Final

from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.limits import MAX_WINDOW, MIN_STEP_S
from copilot.engine.telemetry.live.reading import read
from copilot.engine.telemetry.models import TimeWindow, TraceQuery, UnavailableReason
from copilot.engine.telemetry.sources import TelemetrySources

# Metrics and spans both arrive through the collector. Two scrapes fit into the range; a plain `up` would look
# back over five minutes and cover the start of an outage.
COLLECTING: Final = 'count(max_over_time(up{job="otel-collector"}[30s]) == 1)'
_LOOKBACK: Final = "present_over_time(({promql})[{minutes}m:1m])"


async def require_series(sources: TelemetrySources, promql: str, now: datetime) -> None:
    """Raise `NoAnswerError` unless the query had a value, NaN included, at any time within the retention."""
    lookback = _LOOKBACK.format(promql=promql, minutes=sources.metric_retention // timedelta(minutes=1))
    latest = TimeWindow(start=now - timedelta(seconds=MIN_STEP_S), end=now)
    if not await read(sources.prometheus.range(lookback, latest, MIN_STEP_S)):
        raise NoAnswerError(UnavailableReason.NO_SUCH_SERIES)


async def require_metrics(sources: TelemetrySources, window: TimeWindow) -> None:
    """Raise `NoAnswerError` when no metrics were collected in `window`."""
    if not await read(sources.prometheus.range(COLLECTING, window, MIN_STEP_S)):
        raise NoAnswerError(UnavailableReason.OUTSIDE_COVERAGE)


async def require_lines(
    sources: TelemetrySources, services: AbstractSet[str], service: str, window: TimeWindow
) -> None:
    """Raise `NoAnswerError` when no logs were collected in `window`, or never any of `service`.

    A running system always logs something, so a window without a line of any service was not recorded. For
    `service` alone it looks as far back as a snapshot reaches: Redis only ever logs its own start.
    """
    if not await read(sources.loki.has_lines(services, window)):
        raise NoAnswerError(UnavailableReason.OUTSIDE_COVERAGE)
    recent = TimeWindow(start=window.end - MAX_WINDOW, end=window.end)
    if not await read(sources.loki.has_lines({service}, recent)):
        raise NoAnswerError(UnavailableReason.NO_SUCH_SERIES)


async def require_traces(sources: TelemetrySources, window: TimeWindow) -> None:
    """Raise `NoAnswerError` when no spans were collected in `window`.

    Without requests there are no spans, so the collector itself is the second witness.
    """
    if not (await read(sources.jaeger.search(window, 1, TraceQuery()))).items:
        await require_metrics(sources, window)
