"""Runs in Postgres. Every method is one short transaction."""

from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from copilot.core.db import transaction
from copilot.engine.agent.contracts import Evidence, RunReport, RunRequest, RunStatus, RunStop
from copilot.engine.agent.errors import RunEndedElsewhereError
from copilot.engine.agent.report import ABANDONED
from copilot.engine.agent.store.models import EvidenceRow, Run
from copilot.engine.agent.store.rules import EXISTS, check_end, check_evidence
from copilot.engine.incidents.jobs import JobStatus
from copilot.engine.incidents.models import RunJobRow
from copilot.engine.llm_gateway.contracts import Route


class PostgresRunStore:
    """A `RunStore` on the tables `runs` and `evidence`."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        """Use `sessions` for every write."""
        self._sessions = sessions

    async def start(self, request: RunRequest, route: Route) -> None:
        """See `RunStore.start`."""
        statement = insert(Run).values(
            id=request.run_id,
            status=RunStatus.RUNNING.value,
            scope=request.scope,
            as_of=request.as_of,
            pinned=request.pinned,
            alert=request.alert.model_dump(mode="json"),
            models=list(route.models),
        )
        # Only a used id is skipped; any other broken rule still raises.
        once = statement.on_conflict_do_nothing(index_elements=[Run.id]).returning(Run.id)
        async with transaction(self._sessions) as session:
            if await session.scalar(once) is None:
                raise ValueError(EXISTS)

    async def add_evidence(self, run_id: UUID, items: Sequence[Evidence]) -> None:
        """See `RunStore.add_evidence`."""
        check_evidence(items)
        async with transaction(self._sessions) as session:
            # The lock makes two writers of one run take turns, or they would choose the same positions.
            locked = select(Run.status).where(Run.id == run_id).with_for_update()
            if await session.scalar(locked) != RunStatus.RUNNING:
                raise RunEndedElsewhereError
            stored = select(EvidenceRow.evidence_id, EvidenceRow.position).where(EvidenceRow.run_id == run_id)
            known: dict[str, int] = {row.evidence_id: row.position for row in await session.execute(stored)}
            position = max(known.values(), default=0)
            for item in items:
                if item.evidence_id in known:
                    continue
                position += 1
                known[item.evidence_id] = position
                session.add(_row(run_id, position, item))

    async def finish(
        self, run_id: UUID, status: RunStatus, *, report: RunReport | None = None, stop: RunStop | None = None
    ) -> None:
        """See `RunStore.finish`."""
        async with transaction(self._sessions) as session:
            await end_run(session, run_id, status, report=report, stop=stop)

    async def close_abandoned(self, older_than: timedelta) -> int:
        """End the runs that are `running` for longer than any run can take; return how many there were.

        Their process was killed or lost the database, so nobody else will end them. A run whose worker still
        holds the lease of its job is not one of them, however old it is.
        """
        is_old = Run.created_at < func.clock_timestamp() - older_than
        is_leased = exists().where(
            RunJobRow.run_id == Run.id,
            RunJobRow.status == JobStatus.RUNNING.value,
            RunJobRow.lease_until > func.clock_timestamp(),
        )
        async with transaction(self._sessions) as session:
            return await _abandon(session, is_old, ~is_leased)

    async def load_end(self, run_id: UUID) -> tuple[RunStatus, str | None] | None:
        """The status of a run and its stop code; None when there is no such run."""
        async with transaction(self._sessions) as session:
            run = await session.get(Run, run_id)
        return None if run is None else (RunStatus(run.status), run.stop_code)

    async def load_report(self, run_id: UUID) -> tuple[RunRequest, RunReport] | None:
        """A finished run and its report; None when there is no such run or it ended without one."""
        async with transaction(self._sessions) as session:
            run = await session.get(Run, run_id)
        if run is None or run.report is None:
            return None
        request = {"run_id": run.id, "alert": run.alert, "scope": run.scope, "as_of": run.as_of}
        return (
            RunRequest.model_validate({**request, "pinned": run.pinned}),
            RunReport.model_validate(run.report),
        )


async def end_run(
    session: AsyncSession,
    run_id: UUID,
    status: RunStatus,
    *,
    report: RunReport | None = None,
    stop: RunStop | None = None,
) -> None:
    """End a run as `RunStore.finish` does, in the open transaction of the caller."""
    check_end(status, report, stop)
    statement = (
        update(Run)
        .where(Run.id == run_id, Run.status == RunStatus.RUNNING.value)
        .values(
            status=status.value,
            finished_at=func.clock_timestamp(),
            report=None if report is None else report.model_dump(mode="json"),
            stop_code=None if stop is None else stop.code,
            retry_at=None if stop is None else stop.retry_at,
        )
        .returning(Run.id)
    )
    if await session.scalar(statement) is None:
        raise RunEndedElsewhereError


async def end_lost_runs(session: AsyncSession, run_ids: Sequence[UUID]) -> None:
    """End those of these runs that are still `running`: the caller knows that their worker is lost."""
    if run_ids:
        await _abandon(session, Run.id.in_(run_ids))


async def _abandon(session: AsyncSession, *which: ColumnElement[bool]) -> int:
    statement = (
        update(Run)
        .where(Run.status == RunStatus.RUNNING.value, *which)
        .values(status=RunStatus.DEFERRED.value, finished_at=func.clock_timestamp(), stop_code=ABANDONED)
        .returning(Run.id)
        .execution_options(synchronize_session=False)
    )
    return len((await session.scalars(statement)).all())


def _row(run_id: UUID, position: int, item: Evidence) -> EvidenceRow:
    return EvidenceRow(
        run_id=run_id,
        evidence_id=item.evidence_id,
        position=position,
        tool=item.request.tool.value,
        arguments=item.request.arguments,
        asked_by_model=item.request.asked_by_model,
        status=item.status,
        answer=item.text,
    )
