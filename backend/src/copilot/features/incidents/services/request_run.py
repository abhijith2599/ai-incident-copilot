"""A person asks for a new run, for example after an action whose outcome is unknown.

No cooldown. The cap per day is the worker's.
"""

from collections.abc import Callable
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from copilot.core.db import Database, transaction
from copilot.core.logging import get_logger
from copilot.engine.incidents import (
    AlertKey,
    IncidentNotFoundError,
    IncidentStatus,
    JobTrigger,
    NewJob,
    RunQueued,
)
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.features.incidents import repository
from copilot.features.incidents.constants import REQUEST_EXPIRES_AFTER
from copilot.features.incidents.errors import IncidentClosedError, RunAlreadyActiveError
from copilot.features.incidents.schemas import RunRequested


class RunQueue(Protocol):
    """The part of a `JobQueue` that the api needs."""

    async def enqueue(self, job: NewJob) -> UUID | None:
        """As `JobQueue.enqueue`."""
        ...


# Gives the queue that works in the given transaction.
JobQueueFactory = Callable[[AsyncSession], RunQueue]
log = get_logger(__name__)


async def request_run(
    database: Database, queue: JobQueueFactory, incident_id: UUID, person: str
) -> RunRequested:
    """Queue a run for the newest alert of an open incident.

    Raises:
        IncidentNotFoundError: There is no such incident.
        IncidentClosedError: It is closed.
        RunAlreadyActiveError: A job of it is waiting or running.
    """
    async with transaction(database.sessions) as session:
        status = await repository.incident_status(session, incident_id)
        alert = await repository.newest_alert(session, incident_id)
        if status is None:
            raise IncidentNotFoundError
        if status != IncidentStatus.OPEN or alert is None:
            raise IncidentClosedError
        now = await repository.read_clock(session)
        job = NewJob(
            incident_id=incident_id,
            alert=AlertKey(fingerprint=alert.fingerprint, starts_at=alert.starts_at),
            trigger=JobTrigger.REQUEST,
            requested_by=person,
            not_before=now,
            expires_at=now + REQUEST_EXPIRES_AFTER,
        )
        job_id = await queue(session).enqueue(job)
        if job_id is None:
            raise RunAlreadyActiveError
        await _announce(session, job_id, job)
    log.info("run_requested", job_id=str(job_id), requested_by=person)
    return RunRequested(job_id=job_id)


async def _announce(session: AsyncSession, job_id: UUID, job: NewJob) -> None:
    await PostgresEventLog(session).append(
        job.incident_id,
        RunQueued(
            job_id=job_id,
            trigger=job.trigger,
            requested_by=job.requested_by,
            not_before=job.not_before,
            expires_at=job.expires_at,
        ),
    )
    # The event locked the incident: it cannot close any more, but it may have done so just before.
    if await repository.incident_status(session, job.incident_id) != IncidentStatus.OPEN:
        raise IncidentClosedError
