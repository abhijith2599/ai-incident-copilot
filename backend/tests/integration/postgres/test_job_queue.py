"""The queue with real rows, locks and clocks, and with the rights of the api and the worker."""

import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import transaction
from copilot.engine.agent.contracts import RunStatus
from copilot.engine.agent.store import PostgresRunStore
from copilot.engine.incidents import (
    ATTEMPTS_USED_UP,
    TOO_LATE,
    EndedJob,
    Job,
    JobEnd,
    JobStatus,
    Lease,
    LeaseLostError,
)
from copilot.engine.incidents.queue import PostgresJobQueue
from tests.integration.postgres.workflow_parts import LEASE, Workflow, seconds_ago

pytestmark = pytest.mark.integration
DONE = JobEnd(status=JobStatus.DONE)


async def renew(workflow: Workflow, job: Job, lease: timedelta = LEASE) -> Lease:
    async with transaction(workflow.owner.sessions) as session:
        return await PostgresJobQueue(session).renew(job, lease)


async def finish(workflow: Workflow, job: Job, end: JobEnd = DONE) -> None:
    async with transaction(workflow.owner.sessions) as session:
        await PostgresJobQueue(session).finish(job, end)


async def sweep(workflow: Workflow) -> list[EndedJob]:
    async with transaction(workflow.owner.sessions) as session:
        return list(await PostgresJobQueue(session).sweep())


async def claimed(workflow: Workflow, worker: str = "one") -> Job:
    job = await workflow.claimed(worker)
    assert job is not None
    return job


async def test_the_logins_may_do_their_part(workflow: Workflow) -> None:
    new = await workflow.new_job()
    api, worker = await workflow.login(DatabaseLogin.API), await workflow.login(DatabaseLogin.WORKER)

    async with transaction(api.sessions) as session:
        job_id = await PostgresJobQueue(session).enqueue(new)
    async with transaction(worker.sessions) as session:
        queue = PostgresJobQueue(session)
        assert await queue.sweep() == []
        job = await queue.claim("one", LEASE)
        assert job is not None
        assert await queue.renew(job, LEASE) is Lease.HELD
        await queue.finish(job, DONE)

    assert job_id is not None
    assert (await workflow.job(job_id)).status == "done"


async def test_an_incident_has_one_active_job(workflow: Workflow) -> None:
    new = await workflow.new_job()
    async with (
        transaction(workflow.owner.sessions) as first,
        transaction(workflow.owner.sessions) as second,
    ):
        assert await PostgresJobQueue(first).enqueue(new) is not None
        other = asyncio.create_task(PostgresJobQueue(second).enqueue(new))
        await asyncio.sleep(0.3)
        assert not other.done()  # it waits for the first transaction
        await first.commit()
        assert await other is None

    await finish(workflow, await claimed(workflow))
    assert await workflow.enqueue(new)


async def test_a_claim_gives_everything_the_worker_needs(workflow: Workflow) -> None:
    new = await workflow.new_job()
    job_id = await workflow.enqueue(new)

    job = await claimed(workflow)

    row = await workflow.job(job_id)
    assert (job.id, job.incident_id, job.attempt) == (job_id, new.incident_id, 1)
    assert (job.run_id, job.lease_owner, job.expires_at) == (row.run_id, "one", new.expires_at)
    assert (job.alert.service, job.alert.symptom) == ("gateway", "error_rate")
    assert job.alert.starts_at == new.alert.starts_at


async def test_only_jobs_that_may_start_are_claimed_the_oldest_first(workflow: Workflow) -> None:
    await workflow.waiting("early", not_before=seconds_ago(-60))
    await workflow.expire(await workflow.waiting("late"))
    await workflow.cancel(await workflow.waiting("cancelled"))
    first, second = await workflow.waiting("first"), await workflow.waiting("second")

    found = [await workflow.claimed() for _ in range(3)]

    assert [job and job.id for job in found] == [first, second, None]


async def test_a_locked_job_is_skipped_and_not_waited_for(workflow: Workflow) -> None:
    first, second = await workflow.waiting("first"), await workflow.waiting("second")

    async with transaction(workflow.owner.sessions) as session:
        mine = await PostgresJobQueue(session).claim("one", LEASE)
        async with asyncio.timeout(5):
            other = await workflow.claimed("two")
            assert await workflow.claimed("three") is None
            assert await sweep(workflow) == []

    assert mine is not None
    assert other is not None
    assert (mine.id, other.id) == (first, second)


async def test_many_workers_share_the_jobs_without_a_double(workflow: Workflow) -> None:
    wanted = {await workflow.waiting(f"service-{number}") for number in range(6)}
    worker = await workflow.login(DatabaseLogin.WORKER)

    async def take(name: str) -> list[UUID]:
        taken = []
        for _ in range(4):
            async with transaction(worker.sessions) as session:
                if job := await PostgresJobQueue(session).claim(name, LEASE):
                    taken.append(job.id)
        return taken

    taken = [job for jobs in await asyncio.gather(*(take(f"w{n}") for n in range(4))) for job in jobs]

    assert sorted(taken) == sorted(wanted)


async def test_two_workers_after_the_same_lost_lease_one_gets_it(workflow: Workflow) -> None:
    job_id = await workflow.waiting()
    await claimed(workflow)
    await workflow.end_lease(job_id)

    found = await asyncio.gather(*(workflow.claimed(f"w{number}") for number in range(5)))

    assert [job.attempt for job in found if job] == [2]


async def test_the_second_attempt_is_a_new_run_and_ends_the_first(workflow: Workflow) -> None:
    job_id = await workflow.waiting()
    first = await claimed(workflow)
    await workflow.start_run(first.run_id)
    await workflow.end_lease(job_id)

    async with workflow.owner.sessions() as session:
        await PostgresJobQueue(session).claim("two", LEASE)
        await session.rollback()
    assert [run.status for run in await workflow.runs()] == ["running"]  # both or nothing

    second = await claimed(workflow, "two")
    assert (second.attempt, second.run_id != first.run_id) == (2, True)
    assert [(run.status, run.stop_code) for run in await workflow.runs()] == [("deferred", "abandoned")]


async def test_a_lost_lease_stays_lost(workflow: Workflow) -> None:
    job_id = await workflow.waiting()
    first = await claimed(workflow)
    assert await renew(workflow, first) is Lease.HELD
    await workflow.end_lease(job_id)

    # Nobody has it yet, and still it is no longer his.
    assert await renew(workflow, first) is Lease.LOST
    with pytest.raises(LeaseLostError):
        await finish(workflow, first)

    second = await claimed(workflow)  # the same worker name after a restart
    assert await renew(workflow, first) is Lease.LOST
    with pytest.raises(LeaseLostError):
        await finish(workflow, first)
    assert await renew(workflow, second) is Lease.HELD

    await finish(workflow, second)
    assert await renew(workflow, second) is Lease.LOST
    with pytest.raises(LeaseLostError):
        await finish(workflow, second)


async def test_a_lease_that_ends_while_waiting_for_the_row_is_lost(workflow: Workflow) -> None:
    job_id = await workflow.waiting()
    first = await claimed(workflow)
    await workflow.end_lease(job_id)
    async with transaction(workflow.owner.sessions) as session:
        assert await PostgresJobQueue(session).claim("two", LEASE) is not None
        renewing = asyncio.create_task(renew(workflow, first))
        await asyncio.sleep(0.3)
    assert await renewing is Lease.LOST


async def test_a_renewed_lease_runs_from_now(workflow: Workflow) -> None:
    job_id = await workflow.waiting()
    job = await claimed(workflow)
    before = (await workflow.job(job_id)).lease_until

    await renew(workflow, job)

    after = (await workflow.job(job_id)).lease_until
    assert before is not None
    assert after is not None
    assert after > before


async def test_a_job_that_is_given_back_can_be_claimed_at_once(workflow: Workflow) -> None:
    await workflow.waiting()
    job = await claimed(workflow)
    assert await workflow.claimed("two") is None

    assert await renew(workflow, job, timedelta()) is Lease.HELD

    assert (await claimed(workflow, "two")).attempt == 2


async def test_a_request_to_cancel_is_seen_and_the_lease_is_kept(workflow: Workflow) -> None:
    job_id = await workflow.waiting()
    job = await claimed(workflow)
    await workflow.cancel(job_id)

    assert await renew(workflow, job) is Lease.CANCEL_REQUESTED
    assert await sweep(workflow) == []  # its worker is alive and ends it itself
    await finish(workflow, job, JobEnd(status=JobStatus.CANCELLED))

    row = await workflow.job(job_id)
    assert (row.status, row.lease_until, row.lease_owner) == ("cancelled", None, None)


async def test_a_sweep_ends_what_must_not_run(workflow: Workflow) -> None:
    fine, waits_too_long, unwanted = [await workflow.waiting(name) for name in ("fine", "old", "unwanted")]
    await workflow.expire(waits_too_long)
    await workflow.cancel(unwanted)

    ended = {job.id: job for job in await sweep(workflow)}

    assert {job_id: job.end for job_id, job in ended.items()} == {
        waits_too_long: JobEnd(status=JobStatus.SKIPPED, code=TOO_LATE),
        unwanted: JobEnd(status=JobStatus.CANCELLED),
    }
    assert (await workflow.job(fine)).status == "waiting"
    assert await sweep(workflow) == []


async def test_a_sweep_ends_lost_jobs_and_their_runs(workflow: Workflow) -> None:
    job_id = await workflow.waiting()
    for _ in range(2):
        job = await claimed(workflow)
        await workflow.start_run(job.run_id)
        assert await sweep(workflow) == []  # the lease is live
        await workflow.end_lease(job_id)
    assert await workflow.claimed() is None

    (ended,) = await sweep(workflow)

    assert ended.end == JobEnd(status=JobStatus.FAILED, code=ATTEMPTS_USED_UP)
    assert ended.run_id == job.run_id
    assert {run.status for run in await workflow.runs()} == {"deferred"}


async def test_a_run_with_a_live_lease_is_never_taken_for_abandoned(workflow: Workflow) -> None:
    job_id = await workflow.waiting()
    job = await claimed(workflow)
    alone = uuid4()
    await workflow.start_run(job.run_id)
    await workflow.start_run(alone)
    store = PostgresRunStore((await workflow.login(DatabaseLogin.WORKER)).sessions)

    assert await store.close_abandoned(timedelta()) == 1
    assert await store.load_end(alone) == (RunStatus.DEFERRED, "abandoned")
    assert await store.load_end(job.run_id) == (RunStatus.RUNNING, None)

    await workflow.end_lease(job_id)
    assert await store.close_abandoned(timedelta()) == 1
