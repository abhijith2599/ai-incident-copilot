"""What the executor stores. Every change and the event about it are one transaction."""

from collections.abc import Callable
from datetime import timedelta
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from copilot.core.db import transaction
from copilot.core.logging import get_logger
from copilot.engine.actions import Outcome, Proposal
from copilot.engine.actions.execution_store import CarriedOut, PostgresExecutionStore
from copilot.engine.incidents import ActionEnded, ActionStarted, EventLog, Recovery, RecoveryChecked
from copilot.engine.telemetry.health import RouteHealth

log = get_logger(__name__)


class Journal(Protocol):
    """Implemented by `PostgresJournal`. Every method may raise `DatabaseLostError`."""

    async def next_approved(self) -> Proposal | None:
        """The oldest approval that can be claimed."""
        ...

    async def claim(self, proposal: Proposal) -> bool:
        """Take the right to carry it out. True means that it is stored."""
        ...

    async def refuse(self, proposal: Proposal, outcome: Outcome) -> bool:
        """Store that nothing was done."""
        ...

    async def finish(self, proposal: Proposal, outcome: Outcome, image_id: str | None) -> None:
        """Store how a claimed action ended."""
        ...

    async def interrupted_for(self) -> timedelta | None:
        """How long ago an action began that has no outcome."""
        ...

    async def close_interrupted(self) -> int:
        """Give it the outcome `UNKNOWN`; return how many there were. Only under the lock of the shop."""
        ...

    async def unchecked(self) -> list[CarriedOut]:
        """The actions that were carried out and have no answer about the recovery."""
        ...

    async def record_recovery(self, done: CarriedOut, recovery: Recovery, health: RouteHealth) -> None:
        """Store that answer."""
        ...

    async def beat(self) -> None:
        """Say that the executor is there."""
        ...


class PostgresJournal:
    """The `Journal` on the tables of the actions and the incidents."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], events: Callable[[AsyncSession], EventLog]
    ) -> None:
        """`events` opens the log of events in a transaction."""
        self._sessions = sessions
        self._events = events

    async def next_approved(self) -> Proposal | None:
        """See `Journal.next_approved`."""
        async with transaction(self._sessions) as session:
            return await PostgresExecutionStore(session).next_approved()

    async def claim(self, proposal: Proposal) -> bool:
        """See `Journal.claim`."""
        async with transaction(self._sessions) as session:
            if not await PostgresExecutionStore(session).claim_execution(proposal):
                return False
            started = ActionStarted(action_id=proposal.id, action=proposal.action.type)
            await self._events(session).append(proposal.incident_id, started, run_id=proposal.run_id)
        log.info("action_started", action_id=str(proposal.id), action=proposal.action.type.value)
        return True

    async def refuse(self, proposal: Proposal, outcome: Outcome) -> bool:
        """See `Journal.refuse`."""
        async with transaction(self._sessions) as session:
            if not await PostgresExecutionStore(session).refuse_execution(proposal, outcome):
                return False
            await self._append_end(session, proposal.id, outcome)
        log.info("action_refused", action_id=str(proposal.id), outcome=outcome.value)
        return True

    async def finish(self, proposal: Proposal, outcome: Outcome, image_id: str | None) -> None:
        """See `Journal.finish`."""
        async with transaction(self._sessions) as session:
            store = PostgresExecutionStore(session)
            await store.finish_execution(proposal.id, outcome, image_id=image_id)
            await self._append_end(session, proposal.id, outcome)
        log.info("action_ended", action_id=str(proposal.id), outcome=outcome.value)

    async def interrupted_for(self) -> timedelta | None:
        """See `Journal.interrupted_for`."""
        async with transaction(self._sessions) as session:
            return await PostgresExecutionStore(session).interrupted_for()

    async def close_interrupted(self) -> int:
        """See `Journal.close_interrupted`."""
        async with transaction(self._sessions) as session:
            closed = await PostgresExecutionStore(session).close_interrupted()
            for execution in closed:
                await self._append_end(session, execution.action_id, Outcome.UNKNOWN)
        for execution in closed:
            log.warning("action_ended", action_id=str(execution.action_id), outcome=Outcome.UNKNOWN.value)
        return len(closed)

    async def unchecked(self) -> list[CarriedOut]:
        """See `Journal.unchecked`."""
        async with transaction(self._sessions) as session:
            return await PostgresExecutionStore(session).unchecked()

    async def record_recovery(self, done: CarriedOut, recovery: Recovery, health: RouteHealth) -> None:
        """See `Journal.record_recovery`."""
        checked = RecoveryChecked(action_id=done.action_id, recovery=recovery, health=health)
        async with transaction(self._sessions) as session:
            await self._events(session).append(done.incident_id, checked, run_id=done.run_id)

    async def beat(self) -> None:
        """See `Journal.beat`."""
        async with transaction(self._sessions) as session:
            await PostgresExecutionStore(session).beat()

    async def _append_end(self, session: AsyncSession, action_id: UUID, outcome: Outcome) -> None:
        incident_id, run_id = await PostgresExecutionStore(session).place_of(action_id)
        ended = ActionEnded(action_id=action_id, outcome=outcome)
        await self._events(session).append(incident_id, ended, run_id=run_id)
