from collections import Counter
from itertools import pairwise

import pytest

from fault_injector.constants import DecoyKind, FaultId, Service
from fault_injector.faults.bad_deploy import DeployVariation
from fault_injector.faults.registry import FAULTS
from fault_injector.recording.schedule import AFTER, BEFORE, Case, plan_case

CASES = [
    Case(fault_id, variation, seed)
    for fault_id, fault in FAULTS.items()
    for variation in fault.variations
    for seed in range(60)
]


def test_every_snapshot_shows_the_same_events_whatever_the_fault() -> None:
    for case in CASES:
        shown = Counter(decoy.kind for decoy in plan_case(case))
        if case.fault.looks_like is not None:
            assert shown[case.fault.looks_like] >= 1
            shown[case.fault.looks_like] += 1
        assert shown == {DecoyKind.RESTART: 2, DecoyKind.RELEASE: 2}


def test_events_are_apart_in_range_and_on_both_sides() -> None:
    for case in CASES:
        offsets = [decoy.offset_s for decoy in plan_case(case)]
        assert all(later - earlier >= 60 for earlier, later in pairwise(sorted([0, *offsets])))
        assert all(offset in BEFORE or offset in AFTER for offset in offsets)
        assert offsets[0] < 0 < offsets[-1]


def test_a_broken_service_gets_no_harmless_release_afterwards() -> None:
    after = set()
    for case in CASES:
        chosen = case.fault.variations[case.variation]
        if not isinstance(chosen, DeployVariation):
            continue
        for decoy in plan_case(case):
            if decoy.offset_s > 0 and decoy.kind is DecoyKind.RELEASE:
                assert decoy.service is not chosen.service
                after.add(decoy.service)
    assert after == set(Service)


@pytest.mark.parametrize("fault_id", FaultId)
def test_every_service_kind_and_side_occurs(fault_id: FaultId) -> None:
    decoys = [decoy for case in CASES if case.fault_id is fault_id for decoy in plan_case(case)]
    seen = {(decoy.service, decoy.kind, decoy.offset_s > 0) for decoy in decoys}
    assert len(seen) == len(Service) * len(DecoyKind) * 2


def test_the_seed_decides() -> None:
    case = Case.parse("bad_deploy:1:7")
    assert plan_case(case) == plan_case(Case.parse("bad_deploy:1:7"))
    assert plan_case(case) != plan_case(Case.parse("bad_deploy:1:8"))


@pytest.mark.parametrize("text", ["bad_deploy:1", "bad_deploy:9:1", "nothing:1:1", "bad_deploy:x:1"])
def test_malformed_case(text: str) -> None:
    with pytest.raises(ValueError, match=r".+"):
        Case.parse(text)
