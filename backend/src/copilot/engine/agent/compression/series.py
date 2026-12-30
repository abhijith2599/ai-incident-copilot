"""When a metric left its usual level, and whether it came back."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median
from typing import Final

from copilot.engine.agent.compression.answers import MetricView
from copilot.engine.mcp_server.contracts import ToolName

_CLEAR_CHANGE: Final = 0.5  # of the baseline
# With a baseline near zero every sample would be a change. In the unit of each tool.
_SMALLEST_CHANGE: Final = {
    ToolName.ERROR_RATE: 0.01,
    ToolName.LATENCY_P95: 20,
    ToolName.CPU_CORES: 0.05,
    ToolName.DB_CONNECTIONS: 2,
}
_LEFT_BASELINE: Final = 0.25  # of the way to the most distant value
_DAY_S: Final = 86_400


@dataclass(frozen=True, slots=True)
class Change:
    """A clear change of a metric."""

    index: int  # of the first point on the way to the one that is furthest from the usual level
    began_at: datetime  # the start of that point
    is_ongoing: bool  # the last sample is still away from the usual level


def usual_level(view: MetricView, baseline_end: datetime) -> float | None:
    """The median until `baseline_end`; None without a point that early."""
    until = _seconds_until(view, baseline_end)
    earlier = [value for at, value in view.series.points if _offset(view, at) < until]
    return median(earlier) if earlier else None


def find_change(tool: ToolName, view: MetricView, baseline_end: datetime) -> Change | None:
    """The change after `baseline_end`; None when nothing clearly changed or the usual level is unknown."""
    baseline = usual_level(view, baseline_end)
    if baseline is None:
        return None
    until = _seconds_until(view, baseline_end)
    offsets = [_offset(view, at) for at, _ in view.series.points]
    later = [
        (index, value - baseline)
        for index, (_, value) in enumerate(view.series.points)
        if offsets[index] >= until
    ]
    furthest = max((distance for _, distance in later), key=abs, default=0)
    if abs(furthest) < max(abs(baseline) * _CLEAR_CHANGE, _SMALLEST_CHANGE[tool]):
        return None
    # Divided, so that a value on the other side of the baseline does not count.
    first = next(index for index, distance in later if distance / furthest >= _LEFT_BASELINE)
    return Change(
        index=first,
        began_at=view.window.start + timedelta(seconds=offsets[first]),
        is_ongoing=(view.series.last.value - baseline) / furthest >= _LEFT_BASELINE,
    )


def _seconds_until(view: MetricView, moment: datetime) -> float:
    return (moment - view.window.start).total_seconds()


def _offset(view: MetricView, at: str) -> int:
    """Seconds since the start of the window. The points carry no date, and a window can pass midnight."""
    hours, minutes, seconds = (int(part) for part in at.split(":"))
    start = view.window.start
    since_midnight = start.hour * 3600 + start.minute * 60 + start.second
    return (hours * 3600 + minutes * 60 + seconds - since_midnight) % _DAY_S
