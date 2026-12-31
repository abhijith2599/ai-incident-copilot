"""An action has exactly the fields of its type, and the hash covers all that decides what is done."""

from datetime import timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest

from copilot.engine.actions import (
    ActionType,
    Option,
    Proposal,
    ProposalContent,
    Release,
    Scan,
    ScanState,
    action_sha256,
    seal,
)
from copilot.engine.telemetry.health import HealthState, RouteHealth, RouteTraffic
from tests.unit.engine.actions.parts import AS_OF, BAD, EXPIRES, FIELDS, GOOD, action, content

EVERY_FIELD: dict[str, Any] = {
    "service": "orders",
    "from_commit": "c" * 40,
    "to_commit": "d" * 40,
    "setting": "REDIS_URL",
    "address": "redis-upstream:16379",
}


@pytest.mark.parametrize("kind", ActionType)
def test_every_type_takes_its_own_fields_and_no_other(kind: ActionType) -> None:
    assert action(kind).type is kind
    for name, value in EVERY_FIELD.items():
        change = {name: None if name in FIELDS[kind] else value}
        with pytest.raises(ValueError, match="needs exactly these fields"):
            action(kind, **change)


@pytest.mark.parametrize(
    "change",
    [
        {"to_commit": BAD},
        {"to_commit": GOOD[:12]},
        {"to_commit": GOOD.upper()},
        {"to_commit": f"{GOOD}\n"},
        {"service": "shoplite-postgres"},
        {"service": "toxiproxy"},
        {"service": "orders; rm -rf /"},
        {"command": "ls"},
    ],
)
def test_anything_else_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        action(**change)


@pytest.mark.parametrize("address", ["payments-upstream", "http://x:1", "x:123456", "x:1 y:2", ""])
def test_an_address_is_a_host_and_a_port(address: str) -> None:
    with pytest.raises(ValueError, match="address"):
        action(ActionType.RESET_CONNECTION, address=address)


def test_the_hash_stays_the_same_over_time() -> None:
    """Changing it on purpose needs another `HASH_FORMAT`: stored approvals would no longer fit."""
    assert action_sha256(content()) == "a6ff3cbbe23bbd33def7686f80fc9d99a9cba50c71811cff5d0d87752f95f495"


CHANGES: list[dict[str, Any]] = [
    {"id": uuid4()},
    {"incident_id": uuid4()},
    {"run_id": uuid4()},
    {"as_of": AS_OF + timedelta(microseconds=1)},
    {"expires_at": EXPIRES + timedelta(microseconds=1)},
    {"action": action(service="orders")},
    {"action": action(from_commit="c" * 40)},
    {"action": action(to_commit="c" * 40)},
    {"action": action(ActionType.RESTART_SERVICE)},
    {"action": action(ActionType.RESTORE_SETTING)},
    {"action": action(ActionType.RESTORE_SETTING, setting="OTHER_URL")},
    {"action": action(ActionType.RESET_CONNECTION)},
    {"action": action(ActionType.RESET_CONNECTION, address="redis-upstream:16379")},
    {"recommended": False},
    {"later_releases": (Release(commit=GOOD, deployed_at=AS_OF),)},
    {"restored_value": "redis://other:6379/0"},
    {"health": RouteHealth(state=HealthState.UNAVAILABLE, since=AS_OF, until=EXPIRES)},
    {"scan": Scan(state=ScanState.CLEAN)},
    {"scan": Scan(state=ScanState.FLAGGED, evidence_ids=("ev_0123456789abcdef",))},
]


def test_every_field_that_is_shown_is_tried_below() -> None:
    assert {name for change in CHANGES for name in change} == set(ProposalContent.model_fields)


@pytest.mark.parametrize("change", CHANGES)
def test_every_changed_field_gives_another_hash(change: dict[str, Any]) -> None:
    changed = content(**change)

    assert action_sha256(changed) != action_sha256(content())
    # A stored proposal whose content was changed is noticed.
    assert not Proposal(**dict(changed), sha256=action_sha256(content())).is_intact


def test_the_hash_does_not_depend_on_the_time_zone_of_the_driver() -> None:
    india = timezone(timedelta(hours=5, minutes=30))

    assert action_sha256(content(expires_at=EXPIRES.astimezone(india))) == action_sha256(content())


def test_a_sealed_proposal_survives_a_round_trip() -> None:
    proposal = seal(content())

    assert proposal.is_intact
    assert Proposal.model_validate_json(proposal.model_dump_json()) == proposal


def test_a_scan_names_what_it_flagged() -> None:
    assert content().scan.state is ScanState.NOT_SCANNED

    with pytest.raises(ValueError, match="names evidence"):
        Scan(state=ScanState.FLAGGED)
    with pytest.raises(ValueError, match="names evidence"):
        Scan(evidence_ids=("ev_0123456789abcdef",))
    with pytest.raises(ValueError, match="twice"):
        Scan(state=ScanState.FLAGGED, evidence_ids=("ev_0123456789abcdef",) * 2)


def test_a_number_that_json_cannot_hold_is_refused() -> None:
    with pytest.raises(ValueError, match="finite"):
        RouteTraffic(route="/x", requests=1, error_share=0, median_s=float("inf"))


def test_the_details_of_an_option_fit_its_action() -> None:
    release = Release(commit=GOOD, deployed_at=AS_OF)
    assert Option(action=action(), later_releases=(release,)).later_releases == (release,)
    assert Option(action=action(ActionType.RESTORE_SETTING), restored_value="redis://x").restored_value

    with pytest.raises(ValueError, match="only a rollback"):
        Option(action=action(ActionType.NO_ACTION), later_releases=(release,))
    with pytest.raises(ValueError, match="has a value"):
        Option(action=action(), restored_value="x")
    with pytest.raises(ValueError, match="has a value"):
        Option(action=action(ActionType.RESTORE_SETTING))
