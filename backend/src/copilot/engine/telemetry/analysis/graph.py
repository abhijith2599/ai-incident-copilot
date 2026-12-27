"""The service graph: calls added up per caller, callee and address."""

import math
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from itertools import chain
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
        self._failures: list[Call] = []

    def add(self, spans: Iterable[Span]) -> None:
        """Add one trace."""
        self._calls.extend(calls_of(spans))

    def add_failure(self, spans: Iterable[Span]) -> None:
        """Add a failed trace from outside the sample: only its failed calls count, and they count apart."""
        self._failures.extend(calls_of(spans))

    def edges(self, allowed: AbstractSet[str], known: AbstractSet[str]) -> list[ServiceEdge]:
        """The edges between `allowed` services, ordered by name.

        `known` lists every service of the system: an address that belongs to one outside `allowed` is hidden
        as well. Other addresses stay visible, because no service name stands behind them.
        """
        callees: dict[str | None, set[str]] = defaultdict(set)
        for call in chain(self._calls, self._failures):
            if call.target and call.callee:
                callees[call.target].add(call.callee)
        sampled = _group(self._calls, callees, allowed, known - allowed)
        failed = _group([c for c in self._failures if c.error], callees, allowed, known - allowed)
        keys = sorted(sampled.keys() | failed.keys(), key=lambda key: [part or "" for part in key])
        return [_edge(key, sampled.get(key, []), failed.get(key, [])) for key in keys]


def is_address_of(target: str, services: AbstractSet[str]) -> bool:
    """Whether `target` (a host, port or URL) belongs to one of `services`, going by its first host label."""
    host = target.strip().rpartition("://")[2].partition("/")[0].rpartition("@")[2]
    label = re.split(r"[.:]", host.lower(), maxsplit=1)[0]
    return label.removesuffix(_ALIAS_SUFFIX) in services


def _group(
    calls: Iterable[Call],
    callees: Mapping[str | None, AbstractSet[str]],
    allowed: AbstractSet[str],
    hidden: AbstractSet[str],
) -> dict[_EdgeKey, list[Call]]:
    """The visible calls by edge; `callees` tells which services answered at an address."""
    groups: dict[_EdgeKey, list[Call]] = defaultdict(list)
    for call in calls:
        # A call that died on the way has no callee span; other calls to the address tell who lives there.
        residents = callees.get(call.target, frozenset())
        callee = call.callee or (min(residents) if len(residents) == 1 else None)
        # A lost call to a shared address may have been meant for a hidden service.
        is_safe = callee is not None or residents <= allowed
        if call.caller in allowed and is_safe and _is_visible(callee, call.target, allowed, hidden):
            groups[call.caller, callee, call.target].append(call)
    return groups


def _is_visible(
    callee: str | None, target: str | None, allowed: AbstractSet[str], hidden: AbstractSet[str]
) -> bool:
    if callee is not None:
        return callee in allowed
    return not is_address_of(target or "", hidden)


def _edge(key: _EdgeKey, calls: Sequence[Call], failed: Sequence[Call]) -> ServiceEdge:
    caller, callee, target = key
    seen = [*calls, *failed]
    return ServiceEdge(
        caller=caller,
        callee=callee,
        target=target,
        calls=len(calls),
        errors=sum(call.error for call in calls),
        unsampled_errors=len(failed) or None,
        caller_p95_ms=_p95([call.caller_ms for call in calls if call.caller_ms is not None]),
        callee_p95_ms=_p95([call.callee_ms for call in calls if call.callee_ms is not None]),
        first_seen=min(call.start for call in seen),
        last_seen=max(call.start for call in seen),
    )


def _p95(values: list[float]) -> float | None:
    """Nearest-rank percentile: always a duration that was really measured."""
    if not values:
        return None
    return round(sorted(values)[math.ceil(_P95 * len(values)) - 1], _DECIMALS)
