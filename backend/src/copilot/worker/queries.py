"""What the worker reads in the open transaction of its caller."""

from collections.abc import Sequence
from datetime import timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.engine.agent.contracts import AlertFacts, RunStatus
from copilot.engine.agent.store.models import Run
from copilot.engine.incidents import ACTIVE, EventLog, IncidentClosed, IncidentStatus, Job, JobStatus
from copilot.engine.incidents.models import IncidentAlertRow, IncidentRow, RunJobRow
from copilot.engine.incidents.queue import alert_facts
from copilot.engine.mcp_server.contracts import LIVE_SCOPE

_OPEN = IncidentStatus.OPEN.value


async def is_open(session: AsyncSession, incident_id: UUID) -> bool:
    """Final once an event was appended, which locks the incident."""
    status = select(IncidentRow.status).where(IncidentRow.id == incident_id)
    return await session.scalar(status) == _OPEN


async def open_incidents(session: AsyncSession) -> Sequence[tuple[UUID, str, int]]:
    """Every open incident with its service and the number of its alerts."""
    alerts = select(func.count()).where(IncidentAlertRow.incident_id == IncidentRow.id).scalar_subquery()
    rows = select(IncidentRow.id, IncidentRow.service, alerts).where(IncidentRow.status == _OPEN)
    return [(row[0], row[1], row[2]) for row in await session.execute(rows)]


async def lock_incident(session: AsyncSession, incident_id: UUID) -> None:
    """Keep alerts and closing out until the commit, as appending an event does."""
    await session.execute(
        select(IncidentRow.id).where(IncidentRow.id == incident_id).with_for_update(key_share=True)
    )


async def close_incident(
    session: AsyncSession,
    events: EventLog,
    incident_id: UUID,
    status: Literal[IncidentStatus.RESOLVED, IncidentStatus.NOT_CONFIRMED],
) -> None:
    """Close an open incident that the caller has locked.

    An alert that is joining at this moment sees that after its own lock, and opens a new incident.
    """
    await session.execute(
        update(IncidentRow).where(IncidentRow.id == incident_id).values(status=status.value)
    )
    await events.append(incident_id, IncidentClosed(status=status))


async def known_alerts(session: AsyncSession, incident_id: UUID) -> list[AlertFacts]:
    """The alerts of an incident, the newest first."""
    rows = await session.execute(
        select(IncidentAlertRow, IncidentRow.service)
        .join(IncidentRow, IncidentRow.id == IncidentAlertRow.incident_id)
        .where(IncidentAlertRow.incident_id == incident_id)
        .order_by(IncidentAlertRow.starts_at.desc())
    )
    return [alert_facts(alert, service) for alert, service in rows]


async def has_other_run(session: AsyncSession, job: Job) -> bool:
    """Whether the agent ran for this incident before, which only a confirmed alert makes possible."""
    other = exists().where(
        RunJobRow.incident_id == job.incident_id,
        or_(RunJobRow.id != job.id, RunJobRow.attempts > 1),
        RunJobRow.attempts > 0,
        RunJobRow.status != JobStatus.SKIPPED.value,
    )
    return bool(await session.scalar(select(other)))


async def is_unproven(session: AsyncSession, incident_id: UUID) -> bool:
    """Whether the first job of an incident has yet to confirm that there was an alert."""
    jobs = exists().where(RunJobRow.incident_id == incident_id)
    active = jobs.where(RunJobRow.status.in_([status.value for status in ACTIVE]))
    ran = jobs.where(RunJobRow.run_id == Run.id)
    return bool(await session.scalar(select(and_(active, ~ran))))


async def is_cooling_down(session: AsyncSession, job: Job, name: str, cooldown: timedelta) -> bool:
    """Whether another job ran the agent for an alert with this name a short time ago.

    A run is stored only after its alert was confirmed, so a forged alert uses up nothing.
    """
    recent = exists().where(
        RunJobRow.run_id == Run.id,
        RunJobRow.id != job.id,
        Run.alert["name"].astext == name,
        Run.created_at > func.clock_timestamp() - cooldown,
    )
    return bool(await session.scalar(select(recent)))


async def runs_of_a_day(session: AsyncSession) -> int:
    """How many live runs began in the last 24 hours, second attempts included."""
    since = func.clock_timestamp() - timedelta(days=1)
    count = select(func.count()).where(Run.scope == LIVE_SCOPE, Run.created_at > since)
    return await session.scalar(count) or 0


async def run_status(session: AsyncSession, run_id: UUID | None) -> RunStatus | None:
    """The status of a stored run; None when there is none."""
    status = await session.scalar(select(Run.status).where(Run.id == run_id))
    return None if status is None else RunStatus(status)
