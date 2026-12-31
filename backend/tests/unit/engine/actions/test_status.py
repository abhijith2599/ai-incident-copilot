"""One rule says what can still happen to a proposal."""

from datetime import timedelta
from typing import Any

import pytest

from copilot.engine.actions import ProposalFacts, ProposalStatus, ShopCatalogue, proposal_status
from copilot.engine.actions.options import KnownDeploy
from tests.unit.engine.actions.parts import AS_OF, BAD, GOOD

FRESH: dict[str, Any] = {
    "expires_at": AS_OF,
    "now": AS_OF - timedelta(microseconds=1),
    "decision": None,
    "other_approved": False,
    "has_execution": False,
    "incident_is_open": True,
    "is_newest_run": True,
}
LATE = {"now": AS_OF}
OVER = {"incident_is_open": False}


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({}, ProposalStatus.OPEN),
        (LATE, ProposalStatus.EXPIRED),
        (OVER, ProposalStatus.WITHDRAWN),
        ({"is_newest_run": False}, ProposalStatus.WITHDRAWN),
        (OVER | LATE, ProposalStatus.WITHDRAWN),
        ({"other_approved": True}, ProposalStatus.NOT_CHOSEN),
        ({"other_approved": True} | LATE | OVER, ProposalStatus.NOT_CHOSEN),
        ({"decision": False}, ProposalStatus.REJECTED),
        ({"decision": False, "other_approved": True} | LATE, ProposalStatus.REJECTED),
        ({"decision": True}, ProposalStatus.APPROVED),
        # Approved, but nobody claimed it: nothing may be done any more.
        ({"decision": True} | LATE, ProposalStatus.EXPIRED),
        ({"decision": True} | OVER, ProposalStatus.WITHDRAWN),
        ({"decision": True, "is_newest_run": False}, ProposalStatus.WITHDRAWN),
        ({"decision": True, "has_execution": True} | LATE | OVER, ProposalStatus.APPROVED),
    ],
)
def test_the_status_follows_from_the_facts(changes: dict[str, Any], status: ProposalStatus) -> None:
    assert proposal_status(ProposalFacts(**FRESH | changes)) is status


def test_the_last_deploy_of_a_service_should_run() -> None:
    def deploy(service: str, commit: str) -> KnownDeploy:
        return KnownDeploy(service=service, commit=commit, previous_commit=None, deployed_at=AS_OF)

    deploys = (deploy("orders", GOOD), deploy("orders", BAD), deploy("payments", GOOD))
    catalogue = ShopCatalogue(deploys=deploys, settings=(), addresses=frozenset())

    assert catalogue.running("orders") == BAD
    assert catalogue.running("gateway") is None
