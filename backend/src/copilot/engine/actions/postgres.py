"""Proposals in Postgres."""

from uuid import uuid4

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.engine.actions.action import Proposal, ProposalContent, seal
from copilot.engine.actions.models import ActionProposalRow
from copilot.engine.actions.stores import PROPOSAL_LIFETIME, NewProposals
from copilot.engine.agent.contracts import REPORTED
from copilot.engine.agent.store.models import Run

NO_REPORT = "only a run that ended with a report has proposals"
_BODY = {"action", "later_releases", "restored_value", "health", "scan"}


class PostgresProposalStore:
    """A `ProposalStore` in the open transaction of its caller."""

    def __init__(self, session: AsyncSession) -> None:
        """Write through `session`; the caller commits."""
        self._session = session

    async def propose(self, new: NewProposals) -> tuple[Proposal, ...]:
        """See `ProposalStore.propose`.

        Raises:
            ValueError: The run did not end with a report.
        """
        status = await self._session.scalar(select(Run.status).where(Run.id == new.run_id))
        if status not in REPORTED:
            raise ValueError(NO_REPORT)
        # Read before the rows get their `created_at`, so the offer never lasts longer than the table allows.
        now = (await self._session.execute(select(func.clock_timestamp()))).scalar_one()
        proposals = tuple(
            seal(
                ProposalContent(
                    id=uuid4(),
                    incident_id=new.incident_id,
                    run_id=new.run_id,
                    action=option.action,
                    recommended=option.recommended,
                    as_of=new.as_of,
                    expires_at=now + PROPOSAL_LIFETIME,
                    later_releases=option.later_releases,
                    restored_value=option.restored_value,
                    health=new.health,
                    scan=new.scan,
                )
            )
            for option in new.options
        )
        for position, proposal in enumerate(proposals, start=1):
            await self._session.execute(insert(ActionProposalRow).values(**_row(position, proposal)))
        return proposals


def _row(position: int, proposal: Proposal) -> dict[str, object]:
    columns = proposal.model_dump(exclude=_BODY)
    return {**columns, "position": position, "body": proposal.model_dump(mode="json", include=_BODY)}


def proposal_of(row: ActionProposalRow) -> Proposal:
    """The stored proposal. Whoever acts on it or shows it checks `is_intact`."""
    columns = {name: getattr(row, name) for name in Proposal.model_fields if name not in _BODY}
    return Proposal.model_validate({**columns, **row.body})
