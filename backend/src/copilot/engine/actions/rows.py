"""From the rows of the action tables to their contracts."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from copilot.engine.actions.action import Proposal
from copilot.engine.actions.models import ActionDecisionRow, ActionExecutionRow, ActionProposalRow
from copilot.engine.actions.status import ProposalFacts
from copilot.engine.actions.stores import Decision, Execution


@dataclass(frozen=True, slots=True, kw_only=True)
class IncidentMoment:
    """What the status of every proposal of one incident depends on."""

    is_open: bool
    newest_run_id: UUID | None
    now: datetime  # `clock_timestamp()` of the database


def facts_of(
    row: ActionProposalRow,
    moment: IncidentMoment,
    decisions: Sequence[ActionDecisionRow],
    executed: frozenset[UUID],
) -> ProposalFacts:
    """The input of `proposal_status`. `decisions` must hold at least those of the run of the proposal."""
    approved = {item.action_id: item.approved for item in decisions if item.run_id == row.run_id}
    return ProposalFacts(
        expires_at=row.expires_at,
        now=moment.now,
        decision=approved.get(row.id),
        other_approved=any(value for action, value in approved.items() if action != row.id),
        has_execution=row.id in executed,
        incident_is_open=moment.is_open,
        is_newest_run=row.run_id == moment.newest_run_id,
    )


def proposal_of(row: ActionProposalRow) -> Proposal:
    """The stored proposal. Ask `is_intact` before anything is done on its strength."""
    columns = {
        "id": row.id,
        "incident_id": row.incident_id,
        "run_id": row.run_id,
        "recommended": row.recommended,
        "as_of": row.as_of,
        "expires_at": row.expires_at,
        "sha256": row.sha256,
    }
    return Proposal.model_validate({**row.body, **columns})


def decision_of(row: ActionDecisionRow) -> Decision:
    """The stored decision."""
    return Decision(
        action_id=row.action_id,
        run_id=row.run_id,
        approved=row.approved,
        sha256=row.sha256,
        decided_by=row.decided_by,
        decided_at=row.decided_at,
    )


def execution_of(row: ActionExecutionRow) -> Execution:
    """The stored execution."""
    return Execution(
        action_id=row.action_id,
        sha256=row.sha256,
        started_at=row.started_at,
        outcome=row.outcome,
        finished_at=row.finished_at,
        image_id=row.image_id,
    )
