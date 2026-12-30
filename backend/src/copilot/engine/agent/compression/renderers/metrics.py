"""Metrics and process starts."""

from datetime import datetime
from statistics import median
from typing import Final

from copilot.engine.agent.compression.answers import Counter, MetricView, RestartsView
from copilot.engine.agent.compression.blocks import Answer, Block, Facts, Rank
from copilot.engine.agent.compression.scene import Scene
from copilot.engine.agent.compression.text import clock, number, quoted
from copilot.engine.agent.compression.titles import title, whole_answer
from copilot.engine.mcp_server.contracts import ToolName

_SHOWN_BEFORE_CHANGE: Final = 3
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


def metric(answer: Answer[MetricView], scene: Scene) -> Block:
    """The usual level, the extremes and the values around the change."""
    series = answer.view.series
    values = [value for _, value in series.points]
    baseline = _baseline(answer.view, scene)
    change = None if baseline is None else _change(answer, baseline, scene)
    first = max(change - _SHOWN_BEFORE_CHANGE, 0) if change is not None else 0
    parts = [f"unit {quoted(series.unit)}"]
    if baseline is not None:
        parts.append(f"baseline {number(baseline)}")
        parts += ["no clear change"] if change is None else []
    parts.append(f"max {number(series.max.value)} at {clock(series.max.at, scene.start)}")
    parts.append(f"last {number(series.last.value)}")
    if values:
        shown = " ".join(number(value) for value in values[first:])
        parts.append(f"every {series.step_s} s from {series.points[first][0]}: {shown}")
    is_alerted = answer.service == scene.alert.service
    rank = Rank.CORE if is_alerted else Rank.USEFUL
    return Block(
        title=f"{title(answer, scene)}: {'; '.join(parts)}",
        ids=(answer.id,),
        about=Facts.of(answer.service),
        units=(whole_answer(answer, scene, rank),),
        asked_by_model=answer.item.request.asked_by_model,
    )


def restarts(answer: Answer[RestartsView], scene: Scene) -> Block:
    """Every start of a process, whoever caused it, and the restarts that Docker made."""
    view = answer.view
    made, last = _docker_restarts(view.restarts)
    parts = [_starts(view, scene)] if view.process_starts is not None else []
    if made:
        parts.append(f"Docker restarts {number(made)}{f', last {clock(last, scene.start)}' if last else ''}")
    elif view.process_starts is None:
        parts.append("process starts not known" if made is None else "Docker restarts 0")
    times = [*(view.process_starts or ()), *([last] if last else [])]
    if any(scene.baseline_end <= time <= scene.start for time in times):
        rank = Rank.CORE  # what the alert may come from
    else:
        rank = Rank.STRONG if times or made else Rank.USEFUL
    return Block(
        title=f"{title(answer, scene)}: {'; '.join(parts)}",
        ids=(answer.id,),
        about=Facts.of(answer.service),
        units=(whole_answer(answer, scene, rank),),
        asked_by_model=answer.item.request.asked_by_model,
    )


def _starts(view: RestartsView, scene: Scene) -> str:
    starts, total = view.process_starts, view.process_starts_total
    if not starts:
        return "no process starts"
    text = f"process starts {', '.join(clock(start, scene.start) for start in starts)}"
    return f"{text} (the first and last of {total})" if total and total > len(starts) else text


def _docker_restarts(count: Counter | None) -> tuple[float | None, datetime | None]:
    """How many restarts the window saw, and when the last one was. Older ones are in the count as well."""
    if count is None:
        return None, None
    if count.max.at < count.min.at:  # a new container starts again at zero
        return count.last.value - count.min.value, None
    made = count.max.value - count.min.value
    return made, count.max.at if made else None


def _baseline(view: MetricView, scene: Scene) -> float | None:
    until = _baseline_end(view, scene)
    earlier = [value for at, value in view.series.points if _offset(view, at) < until]
    return median(earlier) if earlier else None


def _change(answer: Answer[MetricView], baseline: float, scene: Scene) -> int | None:
    """The index of the first value on the way to the one that is furthest from the baseline."""
    view = answer.view
    until = _baseline_end(view, scene)
    later = [
        (index, value - baseline)
        for index, (at, value) in enumerate(view.series.points)
        if _offset(view, at) >= until
    ]
    furthest = max((distance for _, distance in later), key=abs, default=0)
    if abs(furthest) < max(abs(baseline) * _CLEAR_CHANGE, _SMALLEST_CHANGE[answer.item.request.tool]):
        return None
    # Divided, so that a value on the other side of the baseline does not count.
    return next(index for index, distance in later if distance / furthest >= _LEFT_BASELINE)


def _baseline_end(view: MetricView, scene: Scene) -> float:
    return (scene.baseline_end - view.window.start).total_seconds()


def _offset(view: MetricView, at: str) -> int:
    """Seconds since the start of the window. The points carry no date, and a window can pass midnight."""
    hours, minutes, seconds = (int(part) for part in at.split(":"))
    start = view.window.start
    since_midnight = start.hour * 3600 + start.minute * 60 + start.second
    return (hours * 3600 + minutes * 60 + seconds - since_midnight) % _DAY_S
