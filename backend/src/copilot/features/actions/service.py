"""Store a decision and tell the incident about it."""

from uuid import UUID

from copilot.core.db import Database, transaction
from copilot.core.logging import get_logger
from copilot.engine.actions import Decision, DecisionRequest
from copilot.engine.actions.decisions import PostgresDecisionStore
from copilot.engine.actions.models import ActionProposalRow
from copilot.engine.actions.rows import proposal_of
from copilot.engine.incidents import ActionDecided
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.features.actions.schemas import DecisionCreate

log = get_logger(__name__)


async def decide_action(database: Database, action_id: UUID, body: DecisionCreate, person: str) -> Decision:
    """The decision and its event, in one transaction.

    Raises:
        ActionNotFoundError: There is no such action.
        ActionOutdatedError: The hash is another one.
        ActionNotOpenError: It can no longer be decided.
    """
    request = DecisionRequest(
        action_id=action_id, approved=body.approved, sha256=body.sha256, decided_by=person
    )
    async with transaction(database.sessions) as session:
        decision = await PostgresDecisionStore(session).decide(request)
        proposal = proposal_of(await session.get_one(ActionProposalRow, action_id))
        event = ActionDecided(
            action_id=action_id, action=proposal.action.type, approved=body.approved, decided_by=person
        )
        await PostgresEventLog(session).append(proposal.incident_id, event, run_id=proposal.run_id)
    log.info("action_decided", action_id=str(action_id), approved=body.approved, decided_by=person)
    return decision
