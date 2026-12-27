"""What a careful engineer reads out of a metric series and a trace. Used by `walk_tools`."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any, Final

Json = dict[str, Any]  # a parsed answer, whose shape depends on the tool
MARGIN: Final = timedelta(minutes=2)
_ELEVATED_SHARE: Final = 0.25  # of the way from the earlier level to the level at the alert
_MIN_FACTOR: Final = 2


@dataclass(frozen=True)
class Rise:
    """A metric that left its earlier level."""

    onset: datetime
    before: float
    level: float

    @property
    def size(self) -> float:
        """How much was added."""
        return self.level - self.before


@dataclass(frozen=True)
class CostlyStep:
    """The step of a trace with the most time of its own; `target` is set when it waited for an address."""

    service: str
    own_ms: float
    target: str | None


def find_rise(series: Json, around: datetime, smallest: float) -> Rise | None:
    """The rise that leads up to `around`; None when the level there is not clearly above the earlier one."""
    points = [(_at(clock, around), value) for clock, value in series["points"]]
    earlier = sorted(value for at, value in points if at < around - MARGIN)
    near = [value for at, value in points if at >= around - MARGIN]
    if not earlier or not near:
        return None
    # The calmer half: an earlier, unrelated incident must not pass for the normal level.
    before, level = median(earlier[: (len(earlier) + 1) // 2]), max(near)
    if level - before < smallest or level < before * _MIN_FACTOR:
        return None
    onset = around
    for at, value in reversed(points):
        if at <= around and value < before + (level - before) * _ELEVATED_SHARE:
            break
        onset = min(onset, at)
    return Rise(onset, before, level)


def costliest_step(spans: Sequence[Json]) -> CostlyStep | None:
    """The step that no step below it explains. `spans` are in tree order, as `get_trace` lists them."""
    steps = [
        CostlyStep(
            service=span["service"],
            own_ms=round(max(span["ms"] - sum(child["ms"] for child in _children(spans, index)), 0), 1),
            target=span.get("target"),
        )
        for index, span in enumerate(spans)
    ]
    return max(steps, key=lambda step: step.own_ms, default=None)


def edge_to(edges: Iterable[Json], caller: str, address: str) -> Json | None:
    """The calls of `caller` to `address`, a host with or without its port."""
    hits = (edge for edge in edges if edge["caller"] == caller)
    return next((edge for edge in hits if edge.get("target", "").startswith(address)), None)


def time_between(edge: Json) -> float:
    """The p95 at the caller that the called service does not account for."""
    return round(float(edge.get("caller_p95_ms", 0) - edge.get("callee_p95_ms", 0)), 1)


def earlier_time_between(graph: Json, caller: str, address: str) -> float | None:
    """`time_between` in an earlier graph: 0 for a call that is new since, None when that can't be told.

    Missing is not new: the graph may be a sample, or the caller may have had no traffic at all.
    """
    edges = graph.get("edges", [])
    edge = edge_to(edges, caller, address)
    if edge is not None:
        return time_between(edge)
    was_busy = any(other["caller"] == caller for other in edges)
    return 0 if was_busy and not graph.get("truncated") else None


def iso(moment: datetime) -> str:
    """A time as a tool argument."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _children(spans: Sequence[Json], index: int) -> list[Json]:
    depth = spans[index]["depth"]
    children: list[Json] = []
    for span in spans[index + 1 :]:
        if span["depth"] <= depth:
            break
        if span["depth"] == depth + 1:
            children.append(span)
    return children


def _at(clock: str, near: datetime) -> datetime:
    """The full time of a `HH:MM:SS` within half a day of `near`."""
    at = datetime.combine(near.date(), datetime.strptime(clock, "%H:%M:%S").time(), UTC)
    return min((at + timedelta(days=days) for days in (-1, 0, 1)), key=lambda moment: abs(moment - near))


def failed_calls(edge: Json) -> str | None:
    """How many calls on an edge fail, in words; None when none does.

    A live graph that read only a sample may know failures from outside it.
    """
    unsampled = edge.get("unsampled_errors")
    if not edge["errors"] and not unsampled:
        return None
    sampled = f"{edge['errors']} of {edge['calls']} calls fail"
    return f"{sampled} and {unsampled} more outside the sample" if unsampled else sampled
