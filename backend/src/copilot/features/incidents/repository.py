"""The queries of the incident views and of the run requests."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, func, select, tuple_, update
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.engine.actions.models import (
    ActionDecisionRow,
    ActionExecutionRow,
    ActionProposalRow,
    ExecutorHeartbeatRow,
)
from copilot.engine.agent.store.models import Run
from copilot.engine.incidents import ACTIVE, EventKind, IncidentStatus
from copilot.engine.incidents.models import (
    IncidentAlertRow,
    IncidentEventRow,
    IncidentRow,
    RunJobRow,
    newest_run_id,
)
from copilot.features.incidents.constants import MAX_ACTIONS, MAX_ALERTS, MAX_RUNS


async def read_clock(session: AsyncSession) -> datetime:
    """The time of the database."""
    now: datetime = (await session.scalars(select(func.clock_timestamp()))).one()
    return now


async def find_incident(session: AsyncSession, incident_id: UUID) -> IncidentRow | None:
    """The incident."""
    return await session.get(IncidentRow, incident_id)


async def incident_status(session: AsyncSession, incident_id: UUID) -> str | None:
    """Its status now, past whatever the session remembers."""
    return await session.scalar(select(IncidentRow.status).where(IncidentRow.id == incident_id))


async def list_incidents(
    session: AsyncSession,
    status: IncidentStatus | None,
    after: tuple[datetime, UUID] | None,
    limit: int,
) -> tuple[Sequence[IncidentRow], int]:
    """The newest incidents behind the cursor, and how many the filter matches in all."""
    wanted = [] if status is None else [IncidentRow.status == status.value]
    total = (await session.scalars(select(func.count()).select_from(IncidentRow).where(*wanted))).one()
    if after is not None:
        wanted.append(tuple_(IncidentRow.opened_at, IncidentRow.id) < after)
    rows = await session.scalars(
        select(IncidentRow)
        .where(*wanted)
        .order_by(IncidentRow.opened_at.desc(), IncidentRow.id.desc())
        .limit(limit)
    )
    return rows.all(), total


async def list_alerts(session: AsyncSession, incident_id: UUID) -> Sequence[IncidentAlertRow]:
    """Newest first."""
    rows = await session.scalars(
        select(IncidentAlertRow)
        .where(IncidentAlertRow.incident_id == incident_id)
        .order_by(IncidentAlertRow.starts_at.desc(), IncidentAlertRow.fingerprint)
        .limit(MAX_ALERTS)
    )
    return rows.all()


async def list_jobs_with_runs(session: AsyncSession, incident_id: UUID) -> list[tuple[RunJobRow, Run | None]]:
    """Newest first; the run is None for a job that has none stored."""
    statement = (
        select(RunJobRow, Run)
        .outerjoin(Run, Run.id == RunJobRow.run_id)
        .where(RunJobRow.incident_id == incident_id)
        .order_by(RunJobRow.created_at.desc())
        .limit(MAX_RUNS)
    )
    return [(job, run) for job, run in await session.execute(statement)]


async def find_newest_run_id(session: AsyncSession, incident_id: UUID) -> UUID | None:
    """The run whose actions count."""
    return await session.scalar(select(newest_run_id(incident_id)))


async def list_proposals(session: AsyncSession, incident_id: UUID) -> Sequence[ActionProposalRow]:
    """Newest run first, within a run as offered."""
    # Every row has a time of its own, so a run is placed by its latest one.
    run_stored_at = func.max(ActionProposalRow.created_at).over(partition_by=ActionProposalRow.run_id)
    rows = await session.scalars(
        select(ActionProposalRow)
        .where(ActionProposalRow.incident_id == incident_id)
        .order_by(run_stored_at.desc(), ActionProposalRow.run_id, ActionProposalRow.position)
        .limit(MAX_ACTIONS)
    )
    return rows.all()


async def list_decisions(session: AsyncSession, run_ids: set[UUID]) -> Sequence[ActionDecisionRow]:
    """Every decision about an option of these runs."""
    rows = await session.scalars(select(ActionDecisionRow).where(ActionDecisionRow.run_id.in_(run_ids)))
    return rows.all()


async def list_executions(session: AsyncSession, action_ids: set[UUID]) -> Sequence[ActionExecutionRow]:
    """The executions of these actions."""
    rows = await session.scalars(
        select(ActionExecutionRow).where(ActionExecutionRow.action_id.in_(action_ids))
    )
    return rows.all()


async def list_recovery_events(session: AsyncSession, incident_id: UUID) -> Sequence[IncidentEventRow]:
    """What the executor saw after its actions."""
    rows = await session.scalars(
        select(IncidentEventRow)
        .where(
            IncidentEventRow.incident_id == incident_id,
            IncidentEventRow.kind == EventKind.RECOVERY_CHECKED.value,
        )
        .order_by(IncidentEventRow.number)
    )
    return rows.all()


async def find_heartbeat(session: AsyncSession) -> datetime | None:
    """When the executor was last there."""
    return await session.scalar(select(ExecutorHeartbeatRow.last_seen))


async def newest_alert(session: AsyncSession, incident_id: UUID) -> IncidentAlertRow | None:
    """The alert that a requested run looks at."""
    return await session.scalar(
        select(IncidentAlertRow)
        .where(IncidentAlertRow.incident_id == incident_id)
        .order_by(IncidentAlertRow.starts_at.desc())
        .limit(1)
    )


async def find_job(session: AsyncSession, matches: ColumnElement[bool]) -> Row[UUID, UUID, str] | None:
    """Id, incident and status of the job."""
    statement = select(RunJobRow.id, RunJobRow.incident_id, RunJobRow.status).where(matches)
    return (await session.execute(statement)).first()


async def request_cancel(
    session: AsyncSession, matches: ColumnElement[bool]
) -> Row[UUID, UUID, UUID | None] | None:
    """Mark an active job that has no cancel request yet; id, incident and run of the marked one."""
    statement = (
        update(RunJobRow)
        .where(
            matches,
            RunJobRow.status.in_([status.value for status in ACTIVE]),
            RunJobRow.cancel_requested_at.is_(None),
        )
        .values(cancel_requested_at=func.clock_timestamp())
        .returning(RunJobRow.id, RunJobRow.incident_id, RunJobRow.run_id)
        .execution_options(synchronize_session=False)
    )
    return (await session.execute(statement)).first()
