"""The decision of a person on Postgres."""

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.core.logging import get_logger
from copilot.engine.actions.errors import ActionNotFoundError, ActionNotOpenError, ActionOutdatedError
from copilot.engine.actions.models import ActionDecisionRow, ActionExecutionRow, ActionProposalRow
from copilot.engine.actions.rows import IncidentMoment, decision_of, facts_of, proposal_of
from copilot.engine.actions.status import ProposalStatus, proposal_status
from copilot.engine.actions.stores import Decision, DecisionRequest
from copilot.engine.incidents.incident import IncidentStatus
from copilot.engine.incidents.models import IncidentRow, newest_run_id

log = get_logger(__name__)


class PostgresDecisionStore:
    """The `DecisionStore` in the open transaction of the caller, who commits."""

    def __init__(self, session: AsyncSession) -> None:
        """Work in `session`."""
        self._session = session

    async def decide(self, request: DecisionRequest) -> Decision:
        """As `DecisionStore.decide`."""
        row = await self._session.get(ActionProposalRow, request.action_id)
        if row is None:
            raise ActionNotFoundError
        # Decisions of one incident happen one after the other, and nothing closes it or starts a newer run
        # meanwhile, because whoever does either also counts an event. So what is read now stays true.
        status = await self._session.scalar(
            select(IncidentRow.status)
            .where(IncidentRow.id == row.incident_id)
            .with_for_update(key_share=True)
        )
        proposal = proposal_of(row)
        if not proposal.is_intact:
            log.error("proposal_not_intact", action_id=str(row.id))
            raise ActionOutdatedError
        if request.sha256 != proposal.sha256:
            raise ActionOutdatedError
        found = await self._status(row, is_open=status == IncidentStatus.OPEN)
        if found is not ProposalStatus.OPEN:
            raise ActionNotOpenError(found)
        stored = await self._session.scalars(
            insert(ActionDecisionRow)
            .values(run_id=row.run_id, **request.model_dump())
            .returning(ActionDecisionRow)
        )
        return decision_of(stored.one())

    async def _status(self, row: ActionProposalRow, *, is_open: bool) -> ProposalStatus:
        decisions = await self._session.scalars(
            select(ActionDecisionRow).where(ActionDecisionRow.run_id == row.run_id)
        )
        execution = await self._session.get(ActionExecutionRow, row.id)
        moment = IncidentMoment(
            is_open=is_open,
            newest_run_id=await self._session.scalar(select(newest_run_id(row.incident_id))),
            now=(await self._session.scalars(select(func.clock_timestamp()))).one(),
        )
        executed = frozenset() if execution is None else frozenset({row.id})
        return proposal_status(facts_of(row, moment, decisions.all(), executed))
