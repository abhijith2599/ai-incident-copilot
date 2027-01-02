"""Works on one claimed job: runs the attempt, keeps the lease, and stops when it has to."""

import asyncio
from typing import Any

from copilot.core.db import transaction
from copilot.core.errors import DatabaseLostError
from copilot.core.logging import bind_log_context, get_logger
from copilot.engine.incidents import Job, JobEnd, JobStatus, Lease, LeaseLostError
from copilot.engine.tracing import read_trace
from copilot.worker.attempt import Attempt, AttemptEnd
from copilot.worker.constants import FINISH_WITHIN_S, STOP_WITHIN_S
from copilot.worker.ending import AlertJoinedMeanwhileError, give_back, store_end
from copilot.worker.lease import keep_lease
from copilot.worker.parts import WorkerParts
from copilot.worker.taking import Claimed

log = get_logger(__name__)


async def work_on(parts: WorkerParts, claimed: Claimed, stop: asyncio.Event) -> None:
    """See a job through. A failure is logged and not raised: its lease ends, and another attempt follows."""
    job = claimed.job
    bind_log_context(run_id=str(job.run_id), incident_id=str(job.incident_id))
    log.info("job_claimed", job_id=str(job.id), attempt=job.attempt)
    keeper = asyncio.create_task(keep_lease(parts, job, claimed.asked_at))
    stopping = asyncio.create_task(stop.wait())
    try:
        while not await _is_over(parts, job, keeper, stopping):
            log.info("alert_joined_meanwhile")
        await _trace(parts, job)
    except LeaseLostError:
        log.warning("lease_lost_at_the_end")
    except DatabaseLostError:
        log.error("job_left_behind", reason="database_lost")
    except Exception as error:  # one job must not end the others; its text can hold anything
        log.error("job_left_behind", reason=type(error).__name__)
    finally:
        await _cancelled(keeper, stopping)


async def _trace(parts: WorkerParts, job: Job) -> None:
    """After everything is stored. Whatever goes wrong here changes nothing about the job."""
    if parts.traces is None:
        return
    try:
        async with transaction(parts.sessions) as session:
            trace = await read_trace(session, job.run_id, job.incident_id)
        if trace is not None:
            await parts.traces.send(trace)
    except Exception as error:
        log.warning("trace_not_read", error=type(error).__name__)


async def _is_over(
    parts: WorkerParts, job: Job, keeper: asyncio.Task[Lease], stopping: asyncio.Task[Any]
) -> bool:
    """One try; False when it has to be repeated for an alert that joined meanwhile."""
    attempt = Attempt(parts, job)
    running = asyncio.create_task(attempt.run())
    try:
        await asyncio.wait({running, keeper, stopping}, return_when=asyncio.FIRST_COMPLETED)
        if attempt.has_report and not keeper.done():  # too dear to be done again for a stop
            await asyncio.wait(
                {running, keeper}, timeout=FINISH_WITHIN_S, return_when=asyncio.FIRST_COMPLETED
            )
    finally:
        was_finished = running.done()
        await _cancelled(running)
    if was_finished:
        end = running.result()
    elif not keeper.done() and attempt.has_report:
        end = attempt.without_options()
    elif not keeper.done():
        await give_back(parts, job, attempt.stopped())
        log.info("job_given_back")
        return True
    elif keeper.result() is Lease.LOST:
        log.warning("lease_lost")
        return True
    else:
        end = AttemptEnd(JobEnd(status=JobStatus.CANCELLED), attempt.stopped())
    try:
        await store_end(parts, job, end)
    except AlertJoinedMeanwhileError:
        return False
    return True


async def _cancelled(*tasks: asyncio.Task[Any]) -> None:
    """Cancel what still runs and wait for it, but not for ever."""
    for task in tasks:
        task.cancel()
    _, pending = await asyncio.wait(tasks, timeout=STOP_WITHIN_S)
    if pending:
        log.error("task_does_not_stop", tasks=len(pending))
