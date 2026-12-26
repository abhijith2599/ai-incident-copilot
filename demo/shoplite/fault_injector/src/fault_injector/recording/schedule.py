"""When which harmless events happen around a fault.

A snapshot always shows two releases and two restarts without a release, the fault included: a bad release
takes the place of a harmless one, a bad restart that of a harmless one, and slowness shows neither. So
neither the number of events nor the presence of a kind says anything about the fault.
"""

import random
from dataclasses import dataclass
from itertools import pairwise
from typing import Final

from fault_injector.constants import DecoyKind, FaultId, Service
from fault_injector.faults.bad_deploy import DeployVariation
from fault_injector.faults.base import Fault
from fault_injector.faults.registry import get_fault

EVENTS_PER_KIND: Final = 2
# Seconds from the fault. The snapshot starts 15 min before the alert, which follows the fault by 1 to 4 min,
# and ends 5 min after it.
BEFORE: Final = range(-600, -59)
AFTER: Final = range(60, 271)
# Far enough apart that the dip of one restart is over before the next event.
MIN_GAP_S: Final = 60


@dataclass(frozen=True)
class Case:
    """One recording to make. The seed fixes its harmless events."""

    fault_id: FaultId
    variation: int
    seed: int

    @classmethod
    def parse(cls, text: str) -> "Case":
        """Read `fault:variation:seed`.

        Raises:
            ValueError: it is malformed, or there is no such variation.
        """
        fault_id, variation, seed = text.split(":")
        case = cls(FaultId(fault_id), int(variation), int(seed))
        if case.variation not in case.fault.variations:
            raise ValueError(f"{fault_id} has no variation {variation}")
        return case

    @property
    def fault(self) -> Fault:
        """The fault to inject."""
        return get_fault(self.fault_id)

    @property
    def name(self) -> str:
        """The key of the case in the private journal."""
        return f"{self.fault_id}-v{self.variation}-s{self.seed}"

    def rng(self) -> random.Random:
        """Return the generator behind every choice of this case; two faults with one seed still differ."""
        return random.Random(self.name)  # noqa: S311 - reproducible choices, not security


@dataclass(frozen=True)
class PlannedDecoy:
    """A harmless event, `offset_s` seconds after the fault (negative: before it)."""

    offset_s: int
    kind: DecoyKind
    service: Service


def plan_decoys(
    rng: random.Random, looks_like: DecoyKind | None, broken: Service | None
) -> list[PlannedDecoy]:
    """Choose the harmless events of one recording, in order of time; at least one on each side of the fault.

    Args:
        rng: decides everything.
        looks_like: the kind of event the fault itself shows.
        broken: the service that runs a broken release after the fault. It gets no release then: that would
            contain the defect too, so it would not be harmless, and the right rollback would be unclear.
    """
    kinds = [kind for kind in DecoyKind for _ in range(EVENTS_PER_KIND - (kind is looks_like))]
    rng.shuffle(kinds)
    planned = []
    for offset, kind in zip(_offsets(rng, len(kinds)), kinds, strict=True):
        is_barred = kind is DecoyKind.RELEASE and offset > 0
        services = [service for service in Service if not (is_barred and service is broken)]
        planned.append(PlannedDecoy(offset, kind, rng.choice(services)))
    return planned


def plan_case(case: Case) -> list[PlannedDecoy]:
    """Return the harmless events of a case."""
    chosen = case.fault.variations[case.variation]
    broken = chosen.service if isinstance(chosen, DeployVariation) else None
    return plan_decoys(case.rng(), case.fault.looks_like, broken)


def _offsets(rng: random.Random, count: int) -> list[int]:
    while True:
        before = rng.randint(1, count - 1)
        offsets = sorted(rng.sample(BEFORE, before) + rng.sample(AFTER, count - before))
        moments = sorted([0, *offsets])
        if all(later - earlier >= MIN_GAP_S for earlier, later in pairwise(moments)):
            return offsets
