"""The loops of the worker: free places, stopping, and incidents that are over."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime

import pytest

from copilot.core.config import get_settings
from copilot.core.errors import WrongDatabaseLoginError
from copilot.engine.incidents import EventKind
from copilot.engine.telemetry.health import HealthState, RouteHealth
from copilot.worker.closing import IncidentWatch
from copilot.worker.constants import HEALTHY_LOOKS
from copilot.worker.service import Worker
from copilot.worker.wiring import open_worker
from tests.integration.postgres.worker_parts import Shop
from tests.integration.postgres.workflow_parts import LATENCY, Workflow

pytestmark = pytest.mark.integration


@asynccontextmanager
async def running(shop: Shop, *names: str, runs_enabled: bool = True) -> AsyncIterator[list[int]]:
    """Workers until the block ends, and how often they went round."""
    stop, rounds = asyncio.Event(), [0]

    def beat() -> None:
        rounds[0] += 1

    workers = [Worker(shop.parts, name, beat=beat, runs_enabled=runs_enabled) for name in names]
    tasks = [asyncio.create_task(worker.run(stop)) for worker in workers]
    try:
        yield rounds
    finally:
        stop.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 30)


async def until(is_true: Callable[[], bool]) -> None:
    async with asyncio.timeout(30):
        while not is_true():  # noqa: ASYNC110  what it asks has no event
            await asyncio.sleep(0.02)


async def test_one_worker_runs_two_jobs_at_once(shop: Shop, workflow: Workflow) -> None:
    shop.changes["cooldown"] = get_settings().prom_retention * 0
    shop.model.may_answer.clear()
    for service in ("one", "two", "three"):
        await shop.firing_job(service)

    async with running(shop, "worker") as rounds:
        await until(lambda: shop.model.at_once == 2)
        seen = rounds[0]
        await until(lambda: rounds[0] > seen + 5)
        assert [job.status for job in await workflow.jobs()] == ["running", "running", "waiting"]
        shop.model.may_answer.set()
        await until(lambda: len(shop.model.asked) == 3)

    assert shop.model.most_at_once == 2


async def test_two_workers_and_a_stop_leave_nothing_running(shop: Shop, workflow: Workflow) -> None:
    shop.model.may_answer.clear()
    await shop.firing_job()

    async with running(shop, "one", "two"):
        await until(lambda: shop.model.at_once == 1)

    assert [run.status for run in await workflow.runs()] == ["deferred"]
    shop.model.may_answer.set()
    async with running(shop, "three"):
        await until(lambda: len(shop.model.asked) == 1)
        while (await workflow.jobs())[0].status == "running":  # noqa: ASYNC110  the end is in the database
            await asyncio.sleep(0.02)
    assert [(job.status, job.attempts) for job in await workflow.jobs()] == [("done", 2)]


async def test_with_runs_switched_off_only_the_tidying_goes_on(shop: Shop, workflow: Workflow) -> None:
    waiting, old = await shop.firing_job("one"), await shop.firing_job("two")
    await workflow.expire(old)

    async with running(shop, "worker", runs_enabled=False) as rounds:
        await until(lambda: rounds[0] > 5)

    statuses = {job.id: job.status for job in await workflow.jobs()}
    assert statuses == {waiting: "waiting", old: "skipped"}


async def test_a_recovered_shop_closes_the_incident(shop: Shop, workflow: Workflow) -> None:
    incident_id = await workflow.incident()
    await workflow.alert(incident_id)
    watch = IncidentWatch(shop.parts)
    shop.health.state = HealthState.HEALTHY

    for _ in range(HEALTHY_LOOKS - 1):
        await watch.look()
    assert (await workflow.incidents())[0].status == "open"
    await watch.look()

    assert (await workflow.incidents())[0].status == "resolved"
    assert await workflow.kinds(incident_id) == [EventKind.INCIDENT_CLOSED]
    looks = shop.health.looks
    await watch.look()
    assert shop.health.looks == looks  # without an incident Prometheus is left alone


async def test_an_alert_that_joins_during_the_last_look_keeps_it_open(
    shop: Shop, workflow: Workflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id = await workflow.incident()
    await workflow.alert(incident_id)
    watch = IncidentWatch(shop.parts)
    shop.health.state = HealthState.HEALTHY
    for _ in range(HEALTHY_LOOKS - 1):
        await watch.look()

    measured = shop.health.worst_route

    async def joined(since: datetime) -> RouteHealth:
        await workflow.alert(incident_id, LATENCY)
        return await measured(since)

    monkeypatch.setattr(shop.health, "worst_route", joined)
    await watch.look()

    assert (await workflow.incidents())[0].status == "open"


async def test_a_worker_that_was_told_to_stop_claims_nothing(
    shop: Shop, workflow: Workflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = asyncio.Event()

    async def stopped_meanwhile(_: object) -> None:
        stop.set()

    monkeypatch.setattr("copilot.worker.service.sweep", stopped_meanwhile)
    await shop.firing_job()

    await asyncio.wait_for(Worker(shop.parts, "one", beat=lambda: None).run(stop), 20)

    (job,) = await workflow.jobs()
    assert (job.status, job.attempts) == ("waiting", 0)


@pytest.mark.parametrize("state", [HealthState.UNHEALTHY, HealthState.UNCLEAR, HealthState.UNAVAILABLE])
async def test_every_other_look_starts_the_count_again(
    shop: Shop, workflow: Workflow, state: HealthState
) -> None:
    await workflow.alert(await workflow.incident())
    watch = IncidentWatch(shop.parts)

    healthy = [HealthState.HEALTHY] * (HEALTHY_LOOKS - 1)
    for shop.health.state in [*healthy, state, *healthy]:
        await watch.look()

    assert (await workflow.incidents())[0].status == "open"


async def test_a_new_alert_starts_the_count_again(shop: Shop, workflow: Workflow) -> None:
    incident_id = await workflow.incident()
    await workflow.alert(incident_id)
    watch = IncidentWatch(shop.parts)
    shop.health.state = HealthState.HEALTHY
    for _ in range(HEALTHY_LOOKS - 1):
        await watch.look()

    await workflow.alert(incident_id, LATENCY)
    await watch.look()

    assert (await workflow.incidents())[0].status == "open"


async def test_the_owner_of_the_database_is_refused(
    workflow: Workflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(WrongDatabaseLoginError):
        async with open_worker(get_settings()):
            pass

    monkeypatch.setenv("DEV_ALLOW_DATABASE_OWNER", "true")
    get_settings.cache_clear()
    async with open_worker(get_settings()) as worker:
        assert isinstance(worker, Worker)
