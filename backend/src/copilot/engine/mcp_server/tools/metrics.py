"""The metric tools: a short series with its extremes. They state values and draw no conclusion."""

from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from datetime import datetime, timedelta
from typing import Final

from pydantic import BaseModel

from copilot.engine.mcp_server.contracts import ServiceWindowArgs
from copilot.engine.mcp_server.tools.answer import Moment, Part, Period, Unavailable, WindowAnswer
from copilot.engine.telemetry.analysis.series import resample
from copilot.engine.telemetry.limits import MIN_STEP_S
from copilot.engine.telemetry.models import MetricName, MetricPoint, UnavailableReason
from copilot.engine.telemetry.provider import TelemetryProvider

MAX_SHOWN_POINTS: Final = 30
MAX_SHOWN_STARTS: Final = 10
_STEPS_S: Final = (15, 30, 60, 120, 240)
_DIGITS: Final = 4


class MetricUnit(BaseModel):
    """How a stored metric is shown."""

    name: str
    factor: float = 1


UNITS: Final[dict[MetricName, MetricUnit]] = {
    MetricName.ERROR_RATE: MetricUnit(name="share of requests answered 5xx, 0 to 1"),
    MetricName.LATENCY_P95: MetricUnit(name="ms", factor=1000),
    MetricName.SATURATION: MetricUnit(name="CPU cores"),
    MetricName.DB_CONNECTIONS: MetricUnit(name="open connections"),
    MetricName.CONTAINER_RESTARTS: MetricUnit(name="restarts since the container was created"),
}


class Reading(Part):
    """One value and its time."""

    value: float
    at: Moment


class Series(Part):
    """`points` are averages over `step_s` seconds; the readings are single samples."""

    unit: str
    min: Reading
    max: Reading
    last: Reading
    step_s: int
    points: list[tuple[str, float]]


class MetricAnswer(WindowAnswer):
    """One metric of one service."""

    service: str
    series: Series


class RestartsAnswer(WindowAnswer):
    """Restarts made by Docker, and every start of a process, whoever caused it."""

    service: str
    process_starts: list[Moment] | None = None
    process_starts_total: int | None = None
    process_starts_unavailable: UnavailableReason | None = None
    restarts: Series | None = None
    restarts_unavailable: UnavailableReason | None = None


async def metric(
    provider: TelemetryProvider, args: ServiceWindowArgs, services: AbstractSet[str], name: MetricName
) -> MetricAnswer | Unavailable:
    """One metric of one service."""
    if args.service not in services:
        return Unavailable(reason=UnavailableReason.NO_SUCH_SERVICE)
    result = await provider.metric_range(args.service, name, args.window, MIN_STEP_S)
    if result.reason is not None:
        return Unavailable(reason=result.reason)
    if not result.items:  # no sample in this window: nobody can tell the value
        return Unavailable(reason=UnavailableReason.NO_SUCH_SERIES)
    window = Period.of(result, args.window)
    return MetricAnswer(
        window=window,
        truncated=result.truncated,
        service=args.service,
        series=_series(result.items, window, UNITS[name]),
    )


async def container_restarts(
    provider: TelemetryProvider, args: ServiceWindowArgs, services: AbstractSet[str]
) -> RestartsAnswer | Unavailable:
    """Restarts and process starts; one can be known without the other."""
    if args.service not in services:
        return Unavailable(reason=UnavailableReason.NO_SUCH_SERVICE)
    restarts = await metric(provider, args, services, MetricName.CONTAINER_RESTARTS)
    starts = await provider.process_starts(args.service, args.window)
    answer = RestartsAnswer(
        window=Period.of(starts, args.window),
        truncated=starts.truncated or len(starts.items) > MAX_SHOWN_STARTS,
        service=args.service,
        process_starts=None if starts.reason else _first_and_last(starts.items),
        process_starts_total=None if starts.reason else len(starts.items),
        process_starts_unavailable=starts.reason,
    )
    if isinstance(restarts, MetricAnswer):
        return answer.model_copy(update={"window": restarts.window, "restarts": restarts.series})
    if starts.reason is not None:
        return restarts
    return answer.model_copy(update={"restarts_unavailable": restarts.reason})


def _series(samples: Sequence[MetricPoint], window: Period, unit: MetricUnit) -> Series:
    step_s = _step_for(window.end - window.start)
    averages = resample(samples, window.start, step_s)
    return Series(
        unit=unit.name,
        # The first of several equal samples, so `max.at` says when a level was reached.
        min=_reading(min(samples, key=lambda point: point.value), unit),
        max=_reading(max(samples, key=lambda point: point.value), unit),
        last=_reading(samples[-1], unit),
        step_s=step_s,
        points=[(f"{point.ts:%H:%M:%S}", _shown(point.value, unit)) for point in averages],
    )


def _step_for(span: timedelta) -> int:
    return next(step for step in _STEPS_S if span <= timedelta(seconds=step) * MAX_SHOWN_POINTS)


def _reading(point: MetricPoint, unit: MetricUnit) -> Reading:
    return Reading(value=_shown(point.value, unit), at=point.ts)


def _shown(value: float, unit: MetricUnit) -> float:
    return float(f"{value * unit.factor:.{_DIGITS}g}")


def _first_and_last(starts: Sequence[datetime]) -> list[datetime]:
    """In a crash loop the first starts show when it began and the last ones whether it goes on."""
    if len(starts) <= MAX_SHOWN_STARTS:
        return list(starts)
    half = MAX_SHOWN_STARTS // 2
    return [*starts[:half], *starts[-half:]]
