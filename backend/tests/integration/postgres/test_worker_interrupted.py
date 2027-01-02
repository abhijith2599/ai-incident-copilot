"""Jobs that are too old, killed, cancelled or given back: each ends once, and no run stays `running`."""

import asyncio
from uuid import UUID

import pytest

from copilot.engine.agent.contracts import RunReport
from copilot.engine.incidents import EventKind, IncidentStatus, RunEnded
from copilot.engine.incidents.models import IncidentRow
from copilot.worker.parts import Offer, Results
from tests.integration.postgres.worker_parts import Shop, offer
from tests.integration.postgres.workflow_parts import Workflow

pytestmark = pytest.mark.integration
STARTED, ENDED = EventKind.RUN_STARTED, EventKind.RUN_ENDED


async def test_jobs_of_a_stopped_worker_are_skipped_when_too_old(shop: Shop, workflow: Workflow) -> None:
    job_id = await shop.firing_job()
    await workflow.expire(job_id)

    assert not await shop.work()

    (incident,) = await workflow.incidents()
    (ended,) = await workflow.events(incident.id)
    assert isinstance(ended, RunEnded)
    assert (ended.end.status, ended.end.code, ended.run_status) == ("skipped", "too_late", None)
    assert shop.model.asked == []


async def test_a_closed_incident_needs_no_run(shop: Shop, workflow: Workflow) -> None:
    await shop.firing_job()
    await workflow.change(IncidentRow, status=IncidentStatus.RESOLVED.value)

    assert not await shop.work()

    assert await workflow.ends() == [("skipped", "incident_closed")]
    assert shop.model.asked == []


async def test_after_a_kill_the_second_attempt_finishes(shop: Shop, workflow: Workflow) -> None:
    job_id = await shop.firing_job()
    first = await workflow.claimed("killed")
    assert first is not None
    await workflow.start_run(first.run_id)
    assert not await shop.work()  # its lease is live
    await workflow.end_lease(job_id)

    assert await shop.work()

    assert [run.status for run in await workflow.runs()] == ["deferred", "not_enough_evidence"]
    job = await workflow.job(job_id)
    assert (job.status, job.attempts) == ("done", 2)


async def asked(shop: Shop, stop: asyncio.Event | None = None) -> asyncio.Task[bool]:
    """A worker that waits for the model."""
    shop.model.may_answer.clear()
    working = asyncio.create_task(shop.work(stop))
    await asyncio.wait_for(shop.model.was_asked.wait(), 20)
    return working


async def test_a_lost_lease_stops_the_run_and_stores_nothing_more(shop: Shop, workflow: Workflow) -> None:
    job_id = await shop.firing_job()
    working = await asked(shop)
    (incident,) = await workflow.incidents()
    before = await workflow.kinds(incident.id)

    await workflow.end_lease(job_id)
    await asyncio.wait_for(working, 20)

    assert shop.model.at_once == 0  # the call was stopped, not left alone
    assert await workflow.kinds(incident.id) == before
    assert [(run.status, run.stop_code) for run in await workflow.runs()] == [("running", None)]
    shop.model.may_answer.set()
    assert await shop.work(name="two")
    assert [run.status for run in await workflow.runs()] == ["deferred", "not_enough_evidence"]


async def test_a_lease_lost_at_the_last_moment_stores_nothing(
    shop: Shop, workflow: Workflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("copilot.worker.lease.RENEW_EVERY_S", 30)
    job_id = await shop.firing_job()
    working = await asked(shop)
    await workflow.end_lease(job_id)

    shop.model.may_answer.set()
    await asyncio.wait_for(working, 20)

    (run,) = await workflow.runs()
    assert (run.status, run.report, len(await shop.proposals())) == ("running", None, 0)


async def test_a_person_can_cancel_a_run(shop: Shop, workflow: Workflow) -> None:
    job_id = await shop.firing_job()
    working = await asked(shop)

    await workflow.cancel(job_id)
    await asyncio.wait_for(working, 20)

    (incident,), (run,) = await workflow.incidents(), await workflow.runs()
    assert (await workflow.ends(), run.status) == ([("cancelled", None)], "deferred")
    assert await workflow.kinds(incident.id) == [STARTED, ENDED]


async def test_a_worker_that_stops_gives_its_job_back(shop: Shop, workflow: Workflow) -> None:
    await shop.firing_job()
    stop = asyncio.Event()
    working = await asked(shop, stop)

    stop.set()
    await asyncio.wait_for(working, 20)

    (run,) = await workflow.runs()
    assert (run.status, run.stop_code) == ("deferred", "interrupted")
    shop.model.may_answer.set()
    assert await shop.work(name="two")  # at once, not after the lease
    (job,) = await workflow.jobs()
    assert (job.status, job.attempts) == ("done", 2)


async def test_a_worker_that_stops_still_stores_a_finished_report(shop: Shop, workflow: Workflow) -> None:
    stop = asyncio.Event()

    async def stopped_meanwhile(run_id: UUID, report: RunReport, results: Results) -> Offer:
        stop.set()
        await asyncio.sleep(0.2)
        return await offer(run_id, report, results)

    shop.changes["make_offer"] = stopped_meanwhile
    await shop.firing_job()

    await shop.work(stop)

    assert (await workflow.ends(), len(await shop.proposals())) == ([("done", None)], 2)


async def test_an_incident_that_closed_meanwhile_gets_no_options(shop: Shop, workflow: Workflow) -> None:
    await shop.firing_job()
    working = await asked(shop)
    await workflow.change(IncidentRow, status=IncidentStatus.RESOLVED.value)

    shop.model.may_answer.set()
    await asyncio.wait_for(working, 20)

    assert (await workflow.ends(), await shop.proposals()) == ([("done", None)], [])


async def test_a_run_cancelled_just_before_its_end_offers_nothing(
    shop: Shop, workflow: Workflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("copilot.worker.lease.RENEW_EVERY_S", 30)
    job_id = await shop.firing_job()
    working = await asked(shop)
    await workflow.cancel(job_id)

    shop.model.may_answer.set()
    await asyncio.wait_for(working, 20)

    (run,) = await workflow.runs()
    assert (await workflow.ends(), await shop.proposals()) == ([("cancelled", None)], [])
    assert run.report is not None  # it is there, so it may be read


async def test_a_stop_does_not_wait_long_for_the_options_of_a_report(
    shop: Shop, workflow: Workflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("copilot.worker.working.FINISH_WITHIN_S", 0.1)
    stop = asyncio.Event()

    async def slow(*_: object) -> Offer:
        stop.set()
        await asyncio.Event().wait()
        raise AssertionError

    shop.changes["make_offer"] = slow
    await shop.firing_job()

    await asyncio.wait_for(shop.work(stop), 20)

    (run,) = await workflow.runs()
    assert (await workflow.ends(), await shop.proposals()) == ([("done", None)], [])
    assert run.report is not None
