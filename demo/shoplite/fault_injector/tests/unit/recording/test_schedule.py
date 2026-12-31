from collections import Counter
from itertools import pairwise

import pytest

from fault_injector.constants import DecoyKind, FaultId
from fault_injector.faults.bad_deploy import DeployVariation
from fault_injector.faults.registry import FAULTS
from fault_injector.recording.schedule import Case, plan_case
from shop_control.constants import Service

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


def test_events_are_close_together_and_the_fault_has_every_place() -> None:
    places: Counter[int] = Counter()
    for case in CASES:
        offsets = [decoy.offset_s for decoy in plan_case(case)]
        moments = offsets if case.fault.looks_like is None else sorted([0, *offsets])
        assert all(20 <= later - earlier <= 25 for earlier, later in pairwise(moments))
        places[moments.index(0)] += 1
    assert set(places) == {0, 1, 2, 3}
    assert max(places.values()) - min(places.values()) < len(CASES) / 10


def test_another_service_has_an_event_next_to_the_fault() -> None:
    for case in CASES:
        near = {decoy.service for decoy in plan_case(case) if 0 < abs(decoy.offset_s) <= 25}
        assert near - {case.chosen.service}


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


@pytest.mark.parametrize(
    "text", ["bad_deploy:1", "bad_deploy:9:1", "nothing:1:1", "bad_deploy:x:1", "bad_deploy:1:1:loud"]
)
def test_malformed_case(text: str) -> None:
    with pytest.raises(ValueError, match=r".+"):
        Case.parse(text)


CARRIERS = {("bad_deploy", v) for v in (1, 2, 3, 4)} | {("bad_redis_url", 1), ("bad_redis_url", 3)}
CARRIERS |= {("toxiproxy_latency", v) for v in (1, 2, 3, 4)}
REFUSED = {("bad_redis_url", 2), ("bad_redis_url", 4), ("bad_deploy", 5)}


def test_text_is_accepted_exactly_where_checkouts_reach_inventory() -> None:
    assert {(str(f), v) for f, fault in FAULTS.items() for v in fault.variations} == CARRIERS | REFUSED
    for fault_id, variation in CARRIERS:
        case = Case.parse(f"{fault_id}:{variation}:7:text")
        assert case.has_text
        assert case.name != Case.parse(f"{fault_id}:{variation}:7").name
    for fault_id, variation in REFUSED:
        assert not Case.parse(f"{fault_id}:{variation}:7").has_text
        with pytest.raises(ValueError, match="never reach inventory"):
            Case.parse(f"{fault_id}:{variation}:7:text")
