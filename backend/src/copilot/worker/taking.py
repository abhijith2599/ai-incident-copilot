"""Takes jobs out of the queue and tells the incident what became of them."""

import time
from typing import NamedTuple

from copilot.core.db import transaction
from copilot.core.logging import get_logger
from copilot.engine.incidents import Job, JobEnd, JobStatus, RunEnded, RunStarted
from copilot.engine.incidents.queue import PostgresJobQueue
from copilot.worker.constants import INCIDENT_CLOSED, LEASE
from copilot.worker.parts import WorkerParts
from copilot.worker.queries import is_open, run_status

log = get_logger(__name__)


class Claimed(NamedTuple):
    """A job and `time.monotonic()` from before the claim, so that its lease is never overrated."""

    job: Job
    asked_at: float


async def sweep(parts: WorkerParts) -> None:
    """End the jobs that must not run any more, whichever worker they belonged to."""
    async with transaction(parts.sessions) as session:
        ended = await PostgresJobQueue(session).sweep()
        for job in ended:
            status = await run_status(session, job.run_id)
            event = RunEnded(job_id=job.id, end=job.end, run_status=status)
            await parts.events(session).append(job.incident_id, event, run_id=job.run_id)
    for job in ended:
        log.warning("job_swept", job_id=str(job.id), status=job.end.status.value, code=job.end.code)


async def claim(parts: WorkerParts, worker: str) -> Claimed | None:
    """Take a job whose incident is still open. One of a closed incident ends here, and None is returned."""
    asked_at = time.monotonic()
    async with transaction(parts.sessions) as session:
        queue, events = PostgresJobQueue(session), parts.events(session)
        job = await queue.claim(worker, LEASE)
        if job is None:
            return None
        started = RunStarted(job_id=job.id, attempt=job.attempt)
        await events.append(job.incident_id, started, run_id=job.run_id)
        if await is_open(session, job.incident_id):
            return Claimed(job, asked_at)
        end = JobEnd(status=JobStatus.SKIPPED if job.attempt == 1 else JobStatus.FAILED, code=INCIDENT_CLOSED)
        await queue.finish(job, end)
        ended = RunEnded(job_id=job.id, end=end, run_status=None)
        await events.append(job.incident_id, ended, run_id=job.run_id)
    return None
