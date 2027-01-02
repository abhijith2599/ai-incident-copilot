"""Stores how a job ends: the job, its run, the events and the options together or not at all."""

import asyncio
import time
from dataclasses import replace
from datetime import timedelta
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from copilot.core.db import transaction
from copilot.core.errors import DatabaseLostError
from copilot.core.logging import get_logger
from copilot.engine.actions import NewProposals
from copilot.engine.agent.contracts import RunStatus
from copilot.engine.agent.errors import RunEndedElsewhereError
from copilot.engine.agent.store.postgres import end_run
from copilot.engine.incidents import (
    ActionsProposed,
    EventLog,
    IncidentStatus,
    Job,
    JobEnd,
    JobStatus,
    Lease,
    LeaseLostError,
    RunEnded,
)
from copilot.engine.incidents.queue import PostgresJobQueue
from copilot.worker.attempt import AttemptEnd
from copilot.worker.constants import LEASE, STORE_AGAIN_S
from copilot.worker.held_run import RunEnd
from copilot.worker.parts import WorkerParts
from copilot.worker.queries import close_incident, has_other_run, is_open, known_alerts, run_status

_CANCELLED: Final = JobEnd(status=JobStatus.CANCELLED)
log = get_logger(__name__)


class AlertJoinedMeanwhileError(Exception):
    """An alert joined after Prometheus was asked. Nothing is stored; it has to be asked again."""


async def store_end(parts: WorkerParts, job: Job, end: AttemptEnd) -> None:
    """Store it, again and again while the database is away and the lease can still be ours.

    Raises:
        AlertJoinedMeanwhileError: See there.
        DatabaseLostError: The database was away for as long as a lease lasts.
        LeaseLostError: Another worker has the job, or it was stored when the connection broke.
    """
    give_up = time.monotonic() + LEASE.total_seconds()
    while True:
        try:
            async with transaction(parts.sessions) as session:
                await _store(parts, session, job, end)
            log.info("job_ended", status=end.job.status.value, code=end.job.code)
            return
        except (AlertJoinedMeanwhileError, LeaseLostError):
            raise
        except DatabaseLostError:
            if time.monotonic() >= give_up:
                raise
            await asyncio.sleep(STORE_AGAIN_S)
        except RunEndedElsewhereError as error:
            end = AttemptEnd(JobEnd(status=JobStatus.FAILED, code=error.code))
        except Exception as error:
            if end.proposals is None:
                raise
            log.error("options_not_stored", error=type(error).__name__)
            end = replace(end, proposals=None)


async def give_back(parts: WorkerParts, job: Job, run: RunEnd) -> None:
    """End the run and let the next attempt begin at once, because this worker stops."""
    async with transaction(parts.sessions) as session:
        lease = await PostgresJobQueue(session).renew(job, timedelta())
        if lease is Lease.HELD:
            await _end_run(session, job, run)
    if lease is Lease.CANCEL_REQUESTED:
        # The lease is over already, so the next sweep of any worker ends the job as cancelled.
        log.info("job_left_to_the_sweep")


async def _store(parts: WorkerParts, session: AsyncSession, job: Job, end: AttemptEnd) -> None:
    events, queue = parts.events(session), PostgresJobQueue(session)
    # The keeper of the lease asks only every 20 s. Somebody who cancelled since then gets no options.
    if await queue.renew(job, LEASE) is Lease.CANCEL_REQUESTED:
        end = replace(end, job=_CANCELLED, proposals=None)
    await queue.finish(job, end.job)
    status = await _end_run(session, job, end.run)
    ended = RunEnded(job_id=job.id, end=end.job, run_status=status)
    await events.append(job.incident_id, ended, run_id=job.run_id)
    if end.proposals is not None and end.proposals.options and await is_open(session, job.incident_id):
        await _propose(parts, session, end.proposals)
    if end.unconfirmed is not None:
        await _close_unconfirmed(session, events, job, end.unconfirmed)


async def _close_unconfirmed(session: AsyncSession, events: EventLog, job: Job, alerts: int) -> None:
    """Close the incident, unless the agent ran for it before: then its trouble was real."""
    if not await is_open(session, job.incident_id):
        return
    if len(await known_alerts(session, job.incident_id)) != alerts:
        raise AlertJoinedMeanwhileError
    if not await has_other_run(session, job):
        await close_incident(session, events, job.incident_id, IncidentStatus.NOT_CONFIRMED)


async def _end_run(session: AsyncSession, job: Job, end: RunEnd | None) -> RunStatus | None:
    """End the stored run; None if there is none, as when it stopped before its start.

    Raises:
        RunEndedElsewhereError: There is a report for a run that has ended already.
    """
    status = await run_status(session, job.run_id)
    if status is not RunStatus.RUNNING or end is None:
        if end is not None and end.report is not None:
            raise RunEndedElsewhereError
        return status
    await end_run(session, job.run_id, end.status, report=end.report, stop=end.stop)
    return end.status


async def _propose(parts: WorkerParts, session: AsyncSession, new: NewProposals) -> None:
    proposals = await parts.proposals(session).propose(new)
    proposed = ActionsProposed(
        action_ids=tuple(proposal.id for proposal in proposals),
        recommended=next((proposal.id for proposal in proposals if proposal.recommended), None),
        expires_at=min(proposal.expires_at for proposal in proposals),
    )
    await parts.events(session).append(new.incident_id, proposed, run_id=new.run_id)
