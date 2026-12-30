"""Puts answers about the time before the alert next to those about the time since."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Final, NamedTuple

from copilot.engine.agent.compression.answers import Edge, GraphView, WindowView
from copilot.engine.agent.compression.blocks import Answer

# Below these, a difference between two samples of requests says nothing.
_MIN_GROWTH_MS: Final = 20
_MIN_GROWTH_FACTOR: Final = 1.5
_MIN_TRAFFIC_FACTOR: Final = 2


@dataclass(frozen=True, slots=True)
class Pair[V: WindowView]:
    """The same question for two windows. Without `before`, `now` is any single answer."""

    now: Answer[V]
    before: Answer[V] | None = None


class EdgeState(Enum):
    """How a connection differs from before."""

    NEW = "NEW"
    GONE = "GONE"
    CHANGED = "changed"
    UNCHANGED = "unchanged"
    UNKNOWN = "unknown"  # one of the two lists is missing or incomplete


@dataclass(frozen=True, slots=True)
class ComparedEdge:
    """One connection in both windows; at least one side is set."""

    now: Edge | None
    before: Edge | None
    state: EdgeState


def pair_up[V: WindowView](answers: Sequence[Answer[V]], alert_start: datetime) -> list[Pair[V]]:
    """The first answer that ends before the alert belongs to the first that does not; others stand alone."""
    before = next((answer for answer in answers if answer.view.window.end <= alert_start), None)
    now = next((answer for answer in answers if answer.view.window.end > alert_start), None)
    if before is None or now is None:
        return [Pair(answer) for answer in answers]
    return [Pair(now, before), *(Pair(answer) for answer in answers if answer not in (now, before))]


def compare_edges(pair: Pair[GraphView]) -> tuple[ComparedEdge, ...]:
    """Every connection of both answers, in the order of `now` and then those that are gone."""
    current = pair.now.view
    if pair.before is None:
        return tuple(ComparedEdge(edge, None, EdgeState.UNKNOWN) for edge in current.edges)
    earlier = pair.before.view
    compared = []
    for edge in current.edges:
        old = _same_connection(edge, earlier.edges)
        if old is not None:
            state = EdgeState.CHANGED if _is_changed(edge, old, pair) else EdgeState.UNCHANGED
        else:
            state = EdgeState.UNKNOWN if is_incomplete(earlier) else EdgeState.NEW
        compared.append(ComparedEdge(edge, old, state))
    lost = EdgeState.UNKNOWN if is_incomplete(current) else EdgeState.GONE
    gone = [edge for edge in earlier.edges if _same_connection(edge, current.edges) is None]
    return (*compared, *(ComparedEdge(None, edge, lost) for edge in gone))


class OwnTime(NamedTuple):
    """How long a service answered before, and how long it would now if its own calls had not changed."""

    before: float
    now: float

    @property
    def has_grown(self) -> bool:
        """Whether the service itself became clearly slower."""
        return _has_grown(self.before, self.now)


def own_time(
    service: str, edges: Iterable[ComparedEdge], answered: tuple[float, float] | None = None
) -> OwnTime | None:
    """The growth seen by the callers of a service minus the largest growth among its own calls.

    `answered` is its response time before and now, for a service that nobody calls. None: not known.
    """
    edges = tuple(edges)
    served = [
        (edge.before.callee_p95_ms, edge.now.callee_p95_ms)
        for edge in edges
        if edge.now and edge.before and edge.now.callee == service
    ]
    called = [edge for edge in edges if edge.now and edge.now.caller == service]
    waits = [
        (edge.before.caller_p95_ms if edge.before else None, edge.now.caller_p95_ms)
        for edge in called
        if edge.now
    ]
    known_served = [(old, new) for old, new in served if old is not None and new is not None]
    known_waits = [(old, new) for old, new in waits if old is not None and new is not None]
    if len(known_served) < len(served) or len(known_waits) < len(waits):
        return None
    if answered is not None and not known_served:
        known_served = [answered]
    if not known_served:
        return None
    old, new = max(known_served, key=lambda times: times[1] - times[0])
    explained = max((later - earlier for earlier, later in known_waits), default=0)
    return OwnTime(old, new - max(explained, 0))


def is_incomplete(view: GraphView) -> bool:
    """Whether a connection can exist without being in the answer."""
    return view.truncated or view.omitted_edges > 0


def _same_connection(edge: Edge, others: Iterable[Edge]) -> Edge | None:
    """The callee is unknown while no call arrives, so then the address alone decides."""
    same_address = [other for other in others if other.address == edge.address]
    exact = [other for other in same_address if other.callee == edge.callee]
    loose = [other for other in same_address if other.callee is None or edge.callee is None]
    return next(iter([*exact, *loose]), None)


def _is_changed(now: Edge, before: Edge, pair: Pair[GraphView]) -> bool:
    if pair.before is None:
        return False
    rate = now.calls / pair.now.view.window.minutes
    earlier_rate = before.calls / pair.before.view.window.minutes
    low, high = sorted((rate, earlier_rate))
    return (
        _failed_share(now) > _failed_share(before)
        or now.unsampled_errors > before.unsampled_errors
        or _has_grown(before.caller_p95_ms, now.caller_p95_ms)
        or _has_grown(before.callee_p95_ms, now.callee_p95_ms)
        or high >= low * _MIN_TRAFFIC_FACTOR
    )


def _failed_share(edge: Edge) -> float:
    return edge.errors / edge.calls if edge.calls else 0


def _has_grown(before: float | None, now: float | None) -> bool:
    if before is None or now is None:
        return False
    return now - before >= _MIN_GROWTH_MS and now >= before * _MIN_GROWTH_FACTOR
