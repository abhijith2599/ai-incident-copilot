"""Resampling of metric samples."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta
from statistics import fmean

from copilot.engine.telemetry.limits import MIN_STEP_S
from copilot.engine.telemetry.models import MetricPoint


def resample(points: Iterable[MetricPoint], origin: datetime, step_s: int) -> list[MetricPoint]:
    """Averages over buckets of at least `MIN_STEP_S` seconds that start at `origin`, oldest first."""
    step = timedelta(seconds=max(step_s, MIN_STEP_S))
    buckets: dict[int, list[float]] = defaultdict(list)
    for point in points:
        # A backend that rounds to milliseconds can put the first sample just before the origin.
        buckets[max((point.ts - origin) // step, 0)].append(point.value)
    return [MetricPoint(ts=origin + step * index, value=fmean(buckets[index])) for index in sorted(buckets)]
