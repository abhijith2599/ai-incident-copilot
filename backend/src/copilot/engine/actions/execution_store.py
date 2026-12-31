"""What the executor reads and writes about executions, on Postgres.

Not exported by the package: it needs the tables of the incidents, whose contracts need the package.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import ColumnElement, Text, cast, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from copilot.core.logging import get_logger
from copilot.engine.actions import REFUSALS, ActionType, Execution, Outcome, Proposal
from copilot.engine.actions.models import (
    ActionDecisionRow,
    ActionExecutionRow,
    ActionProposalRow,
    ExecutorHeartbeatRow,
)
from copilot.engine.incidents import EventKind, IncidentStatus
from copilot.engine.incidents.models import IncidentEventRow, IncidentRow, newest_run_id

NOT_GOING_ON: Final = "there is no execution of this action without an outcome"
NO_REFUSAL: Final = "a refusal needs one of the outcomes for it"
_BODY: Final = ("action", "later_releases", "restored_value", "health", "scan")
log = get_logger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class CarriedOut:
    """An action that was carried out and whose recovery has no answer yet."""

    action_id: UUID
    incident_id: UUID
    run_id: UUID
    started_at: datetime
    finished_at: datetime
    next_started_at: datetime | None  # of the action after it, which ends the time it is judged by


class PostgresExecutionStore:
    """The `ExecutionStore` in the open transaction of the caller, who commits."""

    def __init__(self, session: AsyncSession) -> None:
        """Work in `session`."""
        self._session = session

    async def next_approved(self) -> Proposal | None:
        """See `ExecutionStore.next_approved`."""
        found = await self._session.execute(
            select(ActionProposalRow, ActionDecisionRow.sha256)
            .join(ActionDecisionRow, ActionDecisionRow.action_id == ActionProposalRow.id)
            .join(IncidentRow, IncidentRow.id == ActionProposalRow.incident_id)
            .where(*_claimable())
            .order_by(ActionDecisionRow.decided_at, ActionProposalRow.id)
        )
        for row, approved_sha256 in found:
            proposal = _read(row)
            if proposal is not None and proposal.is_intact and proposal.sha256 == approved_sha256:
                return proposal
            log.error("proposal_was_altered", action_id=str(row.id))
        return None

    async def claim_execution(self, proposal: Proposal) -> bool:
        """See `ExecutionStore.claim_execution`."""
        return await self._insert(proposal, None)

    async def refuse_execution(self, proposal: Proposal, outcome: Outcome) -> bool:
        """See `ExecutionStore.refuse_execution`."""
        if outcome not in REFUSALS:
            raise ValueError(NO_REFUSAL)
        return await self._insert(proposal, outcome)

    async def _insert(self, proposal: Proposal, outcome: Outcome | None) -> bool:
        if not proposal.is_intact:
            return False
        # Whoever closes the incident or starts a newer run locks it for the event. After waiting for them,
        # the statement below sees what they did; else it would judge by the time before the wait.
        await self._session.execute(
            select(IncidentRow.id)
            .where(IncidentRow.id == proposal.incident_id)
            .with_for_update(key_share=True)
        )
        going_on = exists().where(ActionExecutionRow.outcome.is_(None))
        values: dict[str, Any] = {"action_id": ActionProposalRow.id, "sha256": ActionProposalRow.sha256}
        if outcome is not None:
            values |= {"outcome": cast(outcome.value, Text), "finished_at": func.clock_timestamp()}
        allowed = (
            select(*values.values())
            .join(ActionDecisionRow, ActionDecisionRow.action_id == ActionProposalRow.id)
            .join(IncidentRow, IncidentRow.id == ActionProposalRow.incident_id)
            .where(
                ActionProposalRow.id == proposal.id,
                ActionProposalRow.sha256 == proposal.sha256,
                ActionDecisionRow.sha256 == proposal.sha256,
                ~going_on,
                *_claimable(),
            )
        )
        statement = (
            insert(ActionExecutionRow)
            .from_select(list(values), allowed)
            .on_conflict_do_nothing()  # somebody was faster, with this action or with another one
            .returning(ActionExecutionRow.action_id)
        )
        return await self._session.scalar(statement) is not None

    async def finish_execution(
        self, action_id: UUID, outcome: Outcome, *, image_id: str | None = None
    ) -> None:
        """See `ExecutionStore.finish_execution`."""
        statement = (
            update(ActionExecutionRow)
            .where(ActionExecutionRow.action_id == action_id, ActionExecutionRow.outcome.is_(None))
            .values(outcome=outcome.value, finished_at=func.clock_timestamp(), image_id=image_id)
            .returning(ActionExecutionRow.action_id)
        )
        if await self._session.scalar(statement) is None:
            raise ValueError(NOT_GOING_ON)

    async def close_interrupted(self) -> Sequence[Execution]:
        """See `ExecutionStore.close_interrupted`. Also right after a lost connection, under the lock."""
        rows = await self._session.scalars(
            update(ActionExecutionRow)
            .where(ActionExecutionRow.outcome.is_(None))
            .values(outcome=Outcome.UNKNOWN.value, finished_at=func.clock_timestamp())
            .returning(ActionExecutionRow)
        )
        return [
            Execution(
                action_id=row.action_id,
                sha256=row.sha256,
                started_at=row.started_at,
                outcome=Outcome.UNKNOWN,
                finished_at=row.finished_at,
            )
            for row in rows
        ]

    async def beat(self) -> None:
        """See `ExecutionStore.beat`."""
        now = func.clock_timestamp()
        await self._session.execute(
            insert(ExecutorHeartbeatRow)
            .values(id=1, last_seen=now)
            .on_conflict_do_update(index_elements=[ExecutorHeartbeatRow.id], set_={"last_seen": now})
        )

    async def interrupted_for(self) -> timedelta | None:
        """How long ago the execution without an outcome began; None when there is none."""
        age: timedelta | None = await self._session.scalar(
            select(func.clock_timestamp() - ActionExecutionRow.started_at).where(
                ActionExecutionRow.outcome.is_(None)
            )
        )
        return age

    async def place_of(self, action_id: UUID) -> tuple[UUID, UUID]:
        """The incident and the run of an action that exists."""
        found = await self._session.execute(
            select(ActionProposalRow.incident_id, ActionProposalRow.run_id).where(
                ActionProposalRow.id == action_id
            )
        )
        return found.one()

    async def unchecked(self) -> list[CarriedOut]:
        """The actions that were carried out and have no event about the recovery, oldest first."""
        later = aliased(ActionExecutionRow)
        next_started_at = (
            select(func.min(later.started_at))
            .where(
                later.started_at > ActionExecutionRow.started_at,
                or_(later.outcome.is_(None), later.outcome.not_in(_values(REFUSALS))),
            )
            .scalar_subquery()
        )
        checked = exists().where(
            IncidentEventRow.incident_id == ActionProposalRow.incident_id,
            IncidentEventRow.kind == EventKind.RECOVERY_CHECKED.value,
            IncidentEventRow.data["action_id"].astext == cast(ActionExecutionRow.action_id, Text),
        )
        found = await self._session.execute(
            select(
                ActionExecutionRow, ActionProposalRow.incident_id, ActionProposalRow.run_id, next_started_at
            )
            .join(ActionProposalRow, ActionProposalRow.id == ActionExecutionRow.action_id)
            .where(ActionExecutionRow.outcome == Outcome.SUCCEEDED.value, ~checked)
            .order_by(ActionExecutionRow.started_at)
        )
        return [
            CarriedOut(
                action_id=row.action_id,
                incident_id=incident_id,
                run_id=run_id,
                started_at=row.started_at,
                finished_at=row.finished_at,
                next_started_at=next_at,
            )
            for row, incident_id, run_id, next_at in found
            if row.finished_at is not None
        ]


def _claimable() -> tuple[ColumnElement[bool], ...]:
    """The rule of `proposal_status` for "approved and not claimed", as SQL. `no_action` is nothing to do."""
    return (
        ActionDecisionRow.approved.is_(True),
        ActionProposalRow.expires_at > func.clock_timestamp(),
        ActionProposalRow.body["action"]["type"].astext != ActionType.NO_ACTION.value,
        ActionProposalRow.run_id == newest_run_id(ActionProposalRow.incident_id),
        IncidentRow.status == IncidentStatus.OPEN.value,
        ~exists().where(ActionExecutionRow.action_id == ActionProposalRow.id),
    )


def _values(outcomes: frozenset[Outcome]) -> list[str]:
    return sorted(outcome.value for outcome in outcomes)


def _read(row: ActionProposalRow) -> Proposal | None:
    try:
        return Proposal.model_validate(
            {name: row.body.get(name) for name in _BODY if name in row.body}
            | {
                "id": row.id,
                "incident_id": row.incident_id,
                "run_id": row.run_id,
                "recommended": row.recommended,
                "as_of": row.as_of,
                "expires_at": row.expires_at,
                "sha256": row.sha256,
            }
        )
    except ValidationError:
        return None
