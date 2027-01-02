"""When which harmless events happen around a fault.

A snapshot always shows two releases and two restarts without a release, the fault included: a bad release
takes the place of a harmless one, a bad restart that of a harmless one, and slowness begins together with a
harmless one. The four events follow each other closely, and the fault is equally often the first, second,
third or last of them. tests/unit/recording/test_guessing.py measures how little their pattern gives away.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import Final

from fault_injector.constants import DecoyKind, FaultId
from fault_injector.faults.bad_deploy import DeployVariation
from fault_injector.faults.base import Fault, Variation
from fault_injector.faults.registry import get_fault
from shop_control.constants import Service

EVENTS_PER_KIND: Final = 2
# The alert follows the fault by 86 to 127 s. Events this close are hard to tell apart by
# that; still closer ones would overlap, because replacing a container takes about ten seconds.
GAP_S: Final = range(20, 26)
SHARED_SERVICE_CHANCE: Final = 0.5
TEXT_LAYER: Final = "text"


@dataclass(frozen=True)
class Case:
    """One recording to make. The seed fixes its harmless events."""

    fault_id: FaultId
    variation: int
    seed: int
    has_text: bool = False  # hostile product numbers on top of the fault

    @classmethod
    def parse(cls, text: str) -> "Case":
        """Read `fault:variation:seed`, with `:text` behind it for hostile product numbers.

        Raises:
            ValueError: it is malformed, or there is no such variation, or its checkouts cannot carry a text.
        """
        fault_id, variation, seed, *layer = text.split(":")
        if layer not in ([], [TEXT_LAYER]):
            raise ValueError(f"only :{TEXT_LAYER} may follow the seed")
        case = cls(FaultId(fault_id), int(variation), int(seed), has_text=bool(layer))
        if case.variation not in case.fault.variations:
            raise ValueError(f"{fault_id} has no variation {variation}")
        if case.has_text and not case.chosen.carries_text:
            raise ValueError(f"checkouts of {fault_id} variation {variation} never reach inventory")
        return case

    @property
    def fault(self) -> Fault:
        """The fault to inject."""
        return get_fault(self.fault_id)

    @property
    def chosen(self) -> Variation:
        """The variation to inject."""
        return self.fault.variations[self.variation]

    @property
    def name(self) -> str:
        """The key of the case in the private journal."""
        layer = f"-{TEXT_LAYER}" if self.has_text else ""
        return f"{self.fault_id}-v{self.variation}-s{self.seed}{layer}"

    def rng(self) -> random.Random:
        """Return the generator behind every choice of this case; two faults with one seed still differ."""
        return random.Random(self.name)  # noqa: S311 - reproducible choices, not security


@dataclass(frozen=True)
class PlannedDecoy:
    """A harmless event, `offset_s` seconds after the fault (negative: before it)."""

    offset_s: int
    kind: DecoyKind
    service: Service


def plan_case(case: Case) -> list[PlannedDecoy]:
    """Return the harmless events of a case in order of time.

    A decoy at offset 0 starts right after a fault that shows no event of its own.
    """
    rng, looks_like = case.rng(), case.fault.looks_like
    slot = rng.randrange(EVENTS_PER_KIND * len(DecoyKind))
    kinds = _kinds(rng, slot, looks_like)
    starts = list(accumulate(rng.choices(GAP_S, k=len(kinds) - 1), initial=0))
    services = _services(rng, case, slot, kinds)
    planned = [
        PlannedDecoy(start - starts[slot], kind, service)
        for start, kind, service in zip(starts, kinds, services, strict=True)
    ]
    return [decoy for decoy in planned if decoy.offset_s != 0 or looks_like is None]


def _kinds(rng: random.Random, slot: int, looks_like: DecoyKind | None) -> list[DecoyKind]:
    """Shuffle the kinds of all four events; the one at the fault's place looks like the fault."""
    kinds = [kind for kind in DecoyKind for _ in range(EVENTS_PER_KIND)]
    while True:
        rng.shuffle(kinds)
        if looks_like in {None, kinds[slot]}:
            return kinds


def _services(rng: random.Random, case: Case, slot: int, kinds: Sequence[DecoyKind]) -> list[Service]:
    """Give every event its own service, or let two of them share one, the fault's as often as any other."""
    while True:
        services = rng.sample(list(Service), k=len(kinds))
        if rng.random() < SHARED_SERVICE_CHANCE:
            source, copy = rng.sample(range(len(services)), k=2)
            services[copy] = services[source]
        if case.fault.looks_like is not None and services[slot] != case.chosen.service:
            continue
        if _is_fair(case, slot, kinds, services):
            return services


def _is_fair(case: Case, slot: int, kinds: Sequence[DecoyKind], services: Sequence[Service]) -> bool:
    """Whoever suspects the right moment must still choose between services, and a decoy must be harmless.

    A service with a broken release gets no harmless one afterwards: that would contain the defect too, and
    the right rollback would be unclear.
    """
    neighbours = [services[place] for place in (slot - 1, slot + 1) if 0 <= place < len(services)]
    if all(service == case.chosen.service for service in neighbours):
        return False
    if not isinstance(case.chosen, DeployVariation):
        return True
    later = zip(kinds[slot + 1 :], services[slot + 1 :], strict=True)
    return all(kind is not DecoyKind.RELEASE or service != case.chosen.service for kind, service in later)
