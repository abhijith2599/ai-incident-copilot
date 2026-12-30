"""Which services are looked at when there are too many for all of them."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Final, NamedTuple

from copilot.engine.agent.compression.answers import Edge
from copilot.engine.agent.compression.compare import ComparedEdge
from copilot.engine.agent.overview import Overview, callee_of, caller_of

MAX_APP_SERVICES: Final = 6
MAX_SILENT_SERVICES: Final = 6


class Suspicion(NamedTuple):
    """How much points to a service. Compared from left to right, so failures count before time."""

    failures: float  # more per minute than before that its own failing calls do not explain
    gap_ms: float  # growth of the time between the two ends of one of its calls
    own_ms: float  # growth of its own time


@dataclass(frozen=True, slots=True)
class Selection:
    """The services to ask about, and those that there is no room for."""

    chosen: tuple[str, ...]
    skipped: tuple[str, ...]


def select_services(overview: Overview, known: Collection[str]) -> Selection:
    """The alerted service, the most suspicious others, and what reports no requests, like a database."""
    alerted = overview.alert.service
    app = overview.app_services | {alerted}

    def order(service: str) -> tuple[bool, float, float, float, str]:
        failures, gap_ms, own_ms = suspicion_of(overview, service)
        return service != alerted, -failures, -gap_ms, -own_ms, service

    ranked = sorted(app, key=order)
    silent = sorted(set(known) - app)
    return Selection(
        chosen=tuple(sorted([*ranked[:MAX_APP_SERVICES], *silent[:MAX_SILENT_SERVICES]])),
        skipped=tuple(sorted([*ranked[MAX_APP_SERVICES:], *silent[MAX_SILENT_SERVICES:]])),
    )


def suspicion_of(overview: Overview, service: str) -> Suspicion:
    """What the service graph says against one service."""
    edges = overview.edges
    served = sum(_new_failures(overview, edge) for edge in edges if callee_of(edge) == service)
    passed_on = sum(_new_failures(overview, edge) for edge in edges if caller_of(edge) == service)
    gaps = [_gap_growth(edge) for edge in edges if service in (caller_of(edge), callee_of(edge))]
    own = overview.own_time(service)
    return Suspicion(
        failures=max(served - max(passed_on, 0), 0),
        gap_ms=max(gaps, default=0),
        own_ms=max(own.now - own.before, 0) if own else 0,
    )


def _new_failures(overview: Overview, edge: ComparedEdge) -> float:
    now, before = overview.minutes
    return _failures(edge.now) / now - _failures(edge.before) / before


def _failures(edge: Edge | None) -> float:
    return edge.errors + edge.unsampled_errors if edge else 0


def _gap_growth(edge: ComparedEdge) -> float:
    now, before = _gap(edge.now), _gap(edge.before)
    return 0 if now is None or before is None else max(now - before, 0)


def _gap(edge: Edge | None) -> float | None:
    if edge is None or edge.caller_p95_ms is None or edge.callee_p95_ms is None:
        return None
    return edge.caller_p95_ms - edge.callee_p95_ms
