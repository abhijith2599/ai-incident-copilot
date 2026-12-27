"""The service graph: calls added up per caller, callee and address."""

import math
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet
from typing import Final

from copilot.engine.telemetry.analysis.calls import Call, calls_of
from copilot.engine.telemetry.evidence import ServiceEdge
from copilot.engine.telemetry.models import Span

_ALIAS_SUFFIX: Final = "-upstream"
_P95: Final = 0.95
_DECIMALS: Final = 3
_EdgeKey = tuple[str, str | None, str | None]


class ServiceGraph:
    """Collects traces one by one, so a caller never has to hold all of them."""

    def __init__(self) -> None:
        """Start without calls."""
        self._calls: list[Call] = []

    def add(self, spans: Iterable[Span]) -> None:
        """Add one trace."""
        self._calls.extend(calls_of(spans))

    def edges(self, allowed: AbstractSet[str], known: AbstractSet[str]) -> list[ServiceEdge]:
        """The edges between `allowed` services, ordered by name.

        `known` lists every service of the system: an address that belongs to one outside `allowed` is hidden
        as well. Other addresses stay visible, because no service name stands behind them.
        """
        hidden = known - allowed
        callees: dict[str | None, set[str]] = defaultdict(set)
        for call in self._calls:
            if call.target and call.callee:
                callees[call.target].add(call.callee)
        groups: dict[_EdgeKey, list[Call]] = defaultdict(list)
        for call in self._calls:
            # A call that died on the way has no callee span; other calls to the address tell who lives there.
            residents = callees[call.target]
            callee = call.callee or (min(residents) if len(residents) == 1 else None)
            # A lost call to a shared address may have been meant for a hidden service.
            is_safe = callee is not None or residents <= allowed
            if call.caller in allowed and is_safe and _is_visible(callee, call.target, allowed, hidden):
                groups[call.caller, callee, call.target].append(call)
        return [
            _edge(key, groups[key]) for key in sorted(groups, key=lambda key: [part or "" for part in key])
        ]


def is_address_of(target: str, services: AbstractSet[str]) -> bool:
    """Whether `target` (a host, port or URL) belongs to one of `services`, going by its first host label."""
    host = target.strip().rpartition("://")[2].partition("/")[0].rpartition("@")[2]
    label = re.split(r"[.:]", host.lower(), maxsplit=1)[0]
    return label.removesuffix(_ALIAS_SUFFIX) in services


def _is_visible(
    callee: str | None, target: str | None, allowed: AbstractSet[str], hidden: AbstractSet[str]
) -> bool:
    if callee is not None:
        return callee in allowed
    return not is_address_of(target or "", hidden)


def _edge(key: _EdgeKey, calls: Sequence[Call]) -> ServiceEdge:
    caller, callee, target = key
    return ServiceEdge(
        caller=caller,
        callee=callee,
        target=target,
        calls=len(calls),
        errors=sum(call.error for call in calls),
        caller_p95_ms=_p95([call.caller_ms for call in calls if call.caller_ms is not None]),
        callee_p95_ms=_p95([call.callee_ms for call in calls if call.callee_ms is not None]),
        first_seen=min(call.start for call in calls),
        last_seen=max(call.start for call in calls),
    )


def _p95(values: list[float]) -> float | None:
    """Nearest-rank percentile: always a duration that was really measured."""
    if not values:
        return None
    return round(sorted(values)[math.ceil(_P95 * len(values)) - 1], _DECIMALS)
