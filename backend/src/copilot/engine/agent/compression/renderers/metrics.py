"""Metrics and process starts."""

from datetime import datetime, timedelta
from statistics import median
from typing import Final

from copilot.engine.agent.compression.answers import MetricView, RestartsView
from copilot.engine.agent.compression.blocks import Answer, Block, Facts, Rank, Unit
from copilot.engine.agent.compression.scene import Scene
from copilot.engine.agent.compression.text import clock, number, question, quoted
from copilot.engine.agent.compression.titles import title

# What breaks a service starts a few minutes before its alert, so the normal level is taken from earlier.
_BASELINE_ENDS: Final = timedelta(minutes=5)
_SHOWN_BEFORE_CHANGE: Final = 3
_CLEAR_CHANGE: Final = 0.5  # of the baseline
_LEFT_BASELINE: Final = 0.25  # of the way to the most distant value
_DAY_S: Final = 86_400


def metric(answer: Answer[MetricView], scene: Scene) -> Block:
    """The usual level, the extremes and the values around the change."""
    series = answer.view.series
    values = [value for _, value in series.points]
    baseline = _baseline(answer.view, scene.start)
    change = None if baseline is None else _change(answer.view, baseline, scene.start)
    first = max(change - _SHOWN_BEFORE_CHANGE, 0) if change is not None else 0
    parts = [f"unit {quoted(series.unit)}"]
    if baseline is not None:
        parts.append(f"baseline {number(baseline)}")
        left = f"first left it at {series.points[change][0]}" if change is not None else "no clear change"
        parts.append(left)
    parts.append(f"max {number(series.max.value)} at {clock(series.max.at, scene.start)}")
    parts.append(f"last {number(series.last.value)}")
    if values:
        shown = " ".join(number(value) for value in values[first:])
        parts.append(f"every {series.step_s} s from {series.points[first][0]}: {shown}")
    is_alerted = answer.service == scene.alert.service
    unit = Unit(
        text="",
        rank=Rank.CORE if is_alerted else Rank.USEFUL,
        kind=f"values of {question(answer.item.request, scene.start)}",
    )
    return Block(
        title=f"{title(answer, scene.start)}: {'; '.join(parts)}",
        ids=(answer.id,),
        about=Facts.of(answer.service),
        units=(unit,),
        asked_by_model=answer.item.request.asked_by_model,
    )


def restarts(answer: Answer[RestartsView], scene: Scene) -> Block:
    """Every start of a process, whoever caused it."""
    view = answer.view
    starts, total = view.process_starts, view.process_starts_total
    if starts is None:
        text = "process starts not known"
    elif not starts:
        text = "no process starts"
    else:
        text = f"process starts {', '.join(clock(start, scene.start) for start in starts)}"
        if total is not None and total > len(starts):
            text += f" (the first and last of {total})"
    return Block(
        title=f"{title(answer, scene.start)}: {text}",
        ids=(answer.id,),
        about=Facts.of(answer.service),
        units=(
            Unit(
                text="",
                rank=Rank.STRONG if starts else Rank.USEFUL,
                kind=f"list of {question(answer.item.request, scene.start)}",
            ),
        ),
        asked_by_model=answer.item.request.asked_by_model,
    )


def _baseline(view: MetricView, alert_start: datetime) -> float | None:
    until = _baseline_end(view, alert_start)
    earlier = [value for at, value in view.series.points if _offset(view, at) < until]
    return median(earlier) if earlier else None


def _change(view: MetricView, baseline: float, alert_start: datetime) -> int | None:
    """The index of the first value on the way to the one that is furthest from the baseline."""
    until = _baseline_end(view, alert_start)
    later = [
        (index, value - baseline)
        for index, (at, value) in enumerate(view.series.points)
        if _offset(view, at) >= until
    ]
    furthest = max((distance for _, distance in later), key=abs, default=0)
    if furthest == 0 or abs(furthest) < abs(baseline) * _CLEAR_CHANGE:
        return None
    # Divided, so that a value on the other side of the baseline does not count.
    return next(index for index, distance in later if distance / furthest >= _LEFT_BASELINE)


def _baseline_end(view: MetricView, alert_start: datetime) -> float:
    return (alert_start - view.window.start - _BASELINE_ENDS).total_seconds()


def _offset(view: MetricView, at: str) -> int:
    """Seconds since the start of the window. The points carry no date, and a window can pass midnight."""
    hours, minutes, seconds = (int(part) for part in at.split(":"))
    start = view.window.start
    since_midnight = start.hour * 3600 + start.minute * 60 + start.second
    return (hours * 3600 + minutes * 60 + seconds - since_midnight) % _DAY_S
