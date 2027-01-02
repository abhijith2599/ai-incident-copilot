"""A person stops a waiting or running job."""

from uuid import UUID

from sqlalchemy import ColumnElement

from copilot.core.db import Database, transaction
from copilot.core.logging import get_logger
from copilot.engine.incidents import ACTIVE, CancelRequested
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.incidents.models import RunJobRow
from copilot.features.incidents import repository
from copilot.features.incidents.errors import JobNotActiveError, JobNotFoundError
from copilot.features.incidents.schemas import CancelAccepted

log = get_logger(__name__)


async def cancel_job(database: Database, job_id: UUID, person: str) -> CancelAccepted:
    """Cancel by the id of the job.

    Raises:
        JobNotFoundError: There is no such job.
        JobNotActiveError: It has ended.
    """
    return await _cancel(database, RunJobRow.id == job_id, person)


async def cancel_run(database: Database, run_id: UUID, person: str) -> CancelAccepted:
    """Cancel by the id of the run that the job's last attempt has. Raises as `cancel_job`."""
    return await _cancel(database, RunJobRow.run_id == run_id, person)


async def _cancel(database: Database, matches: ColumnElement[bool], person: str) -> CancelAccepted:
    # The job is locked before the event locks the incident, the one order of all processes.
    async with transaction(database.sessions) as session:
        marked = await repository.request_cancel(session, matches)
        if marked is None:
            found = await repository.find_job(session, matches)
            if found is None:
                raise JobNotFoundError
            if found.status not in ACTIVE:
                raise JobNotActiveError
            # Asked before: the same answer, and no second event.
            return CancelAccepted(job_id=found.id, incident_id=found.incident_id)
        await PostgresEventLog(session).append(
            marked.incident_id,
            CancelRequested(job_id=marked.id, requested_by=person),
            run_id=marked.run_id,
        )
    log.info("cancel_requested", job_id=str(marked.id), requested_by=person)
    return CancelAccepted(job_id=marked.id, incident_id=marked.incident_id)
