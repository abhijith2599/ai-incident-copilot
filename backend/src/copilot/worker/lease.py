"""Keeps the lease of a job while its run goes on."""

import asyncio
import time

from copilot.core.db import transaction
from copilot.core.errors import DatabaseLostError
from copilot.core.logging import get_logger
from copilot.engine.incidents import Job, Lease
from copilot.engine.incidents.queue import PostgresJobQueue
from copilot.worker.constants import LEASE, RENEW_AGAIN_S, RENEW_EVERY_S
from copilot.worker.parts import WorkerParts

log = get_logger(__name__)


async def keep_lease(parts: WorkerParts, job: Job, claimed_at: float) -> Lease:
    """Renew it until it is lost or somebody asks to cancel; return which of the two.

    `claimed_at` is `time.monotonic()` from before the claim. Without the database the lease is taken for
    lost when it must be over there, because another worker may have the job then.
    """
    over_at = claimed_at + LEASE.total_seconds()
    pause = RENEW_EVERY_S
    while True:
        await asyncio.sleep(max(min(pause, over_at - time.monotonic()), 0))
        asked_at = time.monotonic()
        try:
            async with asyncio.timeout(max(over_at - asked_at, 0)), transaction(parts.sessions) as session:
                lease = await PostgresJobQueue(session).renew(job, LEASE)
        except (DatabaseLostError, TimeoutError):
            if time.monotonic() >= over_at:
                log.warning("lease_not_renewed_in_time", job_id=str(job.id))
                return Lease.LOST
            pause = RENEW_AGAIN_S
            continue
        if lease is not Lease.HELD:
            return lease
        over_at, pause = asked_at + LEASE.total_seconds(), RENEW_EVERY_S
