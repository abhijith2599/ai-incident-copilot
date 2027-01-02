"""One job from the claim to its stored end, on the real tables with the rights of the worker."""

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from copilot.core.database_logins import DatabaseLogin
from copilot.core.errors import DatabaseLostError
from copilot.engine.actions import NewProposals, Proposal
from copilot.engine.actions.postgres import PostgresProposalStore
from copilot.engine.incidents import (
    ActionsProposed,
    EventData,
    EventKind,
    JobTrigger,
)
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.telemetry.health import HealthState
from copilot.engine.telemetry.sources.timestamps import utc_now
from copilot.features.alerts.schemas import Notification
from copilot.features.alerts.service import AlertParts, take_notification
from copilot.worker.closing import IncidentWatch
from copilot.worker.constants import HEALTHY_LOOKS
from tests.integration.postgres.worker_parts import Shop
from tests.integration.postgres.workflow_parts import ERRORS, LATENCY, Workflow, seconds_ago
from tests.unit.features.alerts.notifications import alert, body, rfc3339

pytestmark = pytest.mark.integration
STARTED, ENDED, PROPOSED = EventKind.RUN_STARTED, EventKind.RUN_ENDED, EventKind.ACTIONS_PROPOSED


async def notify(workflow: Workflow, name: str, began: float, **changes: Any) -> dict[str, Any]:
    """What Alertmanager, or somebody with its token, sends to the api."""
    api = await workflow.login(DatabaseLogin.API)
    start = {"startsAt": rfc3339(seconds_ago(began)), "fingerprint": uuid4().hex[:16]}
    sent = alert(name, **(start | changes))
    parts = AlertParts(api.sessions, PostgresEventLog, runs_enabled=True)
    await take_notification(parts, Notification.model_validate(body(sent)))
    return sent


async def test_an_alert_becomes_a_report_and_options(shop: Shop, workflow: Workflow) -> None:
    await shop.firing_job()

    assert await shop.work()

    (job,), (run,), (incident,) = await workflow.jobs(), await workflow.runs(), await workflow.incidents()
    assert (job.status, run.id, run.status) == ("done", job.run_id, "not_enough_evidence")
    assert (run.scope, run.pinned, incident.status) == ("live", False, "open")
    assert timedelta(seconds=15) <= utc_now() - run.as_of < timedelta(seconds=60)
    started, ended, proposed = await workflow.events(incident.id)
    assert (started.kind, ended.kind) == (STARTED, ENDED)
    assert isinstance(proposed, ActionsProposed)
    restart, nothing = await shop.proposals()
    assert proposed.action_ids == (restart.id, nothing.id)
    assert proposed.recommended == restart.id


async def test_everything_about_an_end_is_stored_together(shop: Shop, workflow: Workflow) -> None:
    seen: list[tuple[str, str, int]] = []

    class FailsOnce(PostgresEventLog):
        async def append(self, incident_id: UUID, data: EventData, *, run_id: UUID | None = None) -> int:
            number = await super().append(incident_id, data, run_id=run_id)
            if data.kind is PROPOSED and not seen:
                await self._session.rollback()
                (job,), (run,) = await workflow.jobs(), await workflow.runs()
                seen.append((job.status, run.status, len(await shop.proposals())))
                raise DatabaseLostError
            return number

    shop.changes["events"] = FailsOnce
    await shop.firing_job()

    await shop.work()

    assert seen == [("running", "running", 0)]
    (incident,) = await workflow.incidents()
    assert await workflow.kinds(incident.id) == [STARTED, ENDED, PROPOSED]
    assert (await workflow.ends(), len(await shop.proposals())) == ([("done", None)], 2)


async def test_a_report_is_stored_without_options_that_fail(shop: Shop, workflow: Workflow) -> None:
    class Broken(PostgresProposalStore):
        async def propose(self, new: NewProposals) -> tuple[Proposal, ...]:
            await super().propose(new)
            raise ValueError("odd")

    async def no_offer(*_: object) -> None:
        raise OSError("no git")

    for change in ({"proposals": Broken}, {"make_offer": no_offer}):
        shop.changes = change | {"cooldown": timedelta()}
        await shop.firing_job(f"service-{len(shop.requests)}")
        await shop.work()

    assert await workflow.ends() == [("done", None)] * 2
    assert {run.status for run in await workflow.runs()} == {"not_enough_evidence"}
    assert await shop.proposals() == []


async def test_forged_alerts_cost_nothing_and_do_not_block_a_real_one(shop: Shop, workflow: Workflow) -> None:
    shop.changes["max_runs_per_day"] = 1
    for began in (70, 71, 72):
        await notify(workflow, ERRORS, began)
        assert await shop.work()

    assert shop.model.asked == []
    assert await workflow.ends() == [("skipped", "not_confirmed")] * 3
    assert [incident.status for incident in await workflow.incidents()] == ["not_confirmed"] * 3
    closed = (await workflow.incidents())[0]
    assert (await workflow.kinds(closed.id))[-1] is EventKind.INCIDENT_CLOSED

    real = await notify(workflow, ERRORS, 80)
    shop.prometheus.fires(ERRORS, seconds_ago(80))
    await shop.work()

    assert (await workflow.ends())[-1] == ("done", None)
    assert rfc3339(shop.requests[0].alert.starts_at) == real["startsAt"]


@pytest.mark.parametrize("forged", [ERRORS, LATENCY])
async def test_a_real_alert_that_joined_a_forged_one_gets_the_run(
    shop: Shop, workflow: Workflow, forged: str
) -> None:
    await notify(workflow, forged, 400)
    real = await notify(workflow, ERRORS, 70)
    shop.prometheus.fires(ERRORS, seconds_ago(70))

    await shop.work()

    (request,) = shop.requests
    assert (request.alert.name, rfc3339(request.alert.starts_at)) == (ERRORS, real["startsAt"])
    assert await workflow.ends() == [("done", None)]


async def test_a_forged_alert_that_is_almost_too_old_takes_no_place(shop: Shop, workflow: Workflow) -> None:
    await notify(workflow, ERRORS, 595)
    assert await workflow.jobs() == []

    await notify(workflow, ERRORS, 90)
    shop.prometheus.fires(ERRORS, seconds_ago(90))
    await shop.work()

    assert await workflow.ends() == [("done", None)]


async def test_a_forged_alert_of_a_healthy_shop_is_not_called_recovered(
    shop: Shop, workflow: Workflow
) -> None:
    await notify(workflow, ERRORS, 70)
    watch = IncidentWatch(shop.parts)
    shop.health.state = HealthState.HEALTHY

    for _ in range(HEALTHY_LOOKS + 1):
        await watch.look()
    assert (await workflow.incidents())[0].status == "open"
    await shop.work()

    assert (await workflow.incidents())[0].status == "not_confirmed"


async def test_an_alert_that_joins_during_the_check_is_not_closed_away(
    shop: Shop, workflow: Workflow
) -> None:
    await notify(workflow, LATENCY, 70)

    async def join_late() -> None:
        if shop.prometheus.looks == 2:  # the last look at the forged one
            await notify(workflow, ERRORS, 65)
        if shop.prometheus.looks == 3:
            shop.prometheus.fires(ERRORS, seconds_ago(65))

    shop.prometheus.on_look = join_late
    await shop.work()

    (incident,) = await workflow.incidents()
    assert (incident.status, await workflow.ends()) == ("open", [("done", None)])


async def test_a_forged_end_stops_nothing(shop: Shop, workflow: Workflow) -> None:
    sent = await notify(workflow, ERRORS, 70)
    shop.prometheus.fires(ERRORS, seconds_ago(70))
    ended = {"status": "resolved", "endsAt": rfc3339(seconds_ago(1))}
    await notify(workflow, ERRORS, 0, **(sent | ended))

    await shop.work()

    (incident,) = await workflow.incidents()
    assert (incident.status, await workflow.ends()) == ("open", [("done", None)])


async def test_without_prometheus_nobody_knows(shop: Shop, workflow: Workflow) -> None:
    shop.prometheus.is_down = True
    await shop.firing_job()

    await shop.work()

    (incident,) = await workflow.incidents()
    assert (incident.status, shop.model.asked) == ("open", [])
    assert await workflow.ends() == [("skipped", "prometheus_unavailable")]


async def test_an_incident_with_an_earlier_run_was_real(shop: Shop, workflow: Workflow) -> None:
    await shop.firing_job()
    await shop.work()
    (incident,) = await workflow.incidents()
    shop.prometheus.since.clear()
    key = await workflow.alert(incident.id, LATENCY)
    request = {"trigger": JobTrigger.REQUEST, "requested_by": "someone"}
    first = await workflow.new_job("other", **request)
    await workflow.enqueue(first.model_copy(update={"incident_id": incident.id, "alert": key}))

    await shop.work()

    assert (await workflow.incidents())[0].status == "open"
    assert (await workflow.ends())[-1] == ("skipped", "not_confirmed")


async def test_the_cooldown_is_for_alerts_of_one_name(shop: Shop, workflow: Workflow) -> None:
    await shop.firing_job("one")
    await shop.work()

    await shop.firing_job("two")
    await shop.work()
    await shop.firing_job("three", trigger=JobTrigger.REQUEST, requested_by="someone")
    await shop.work()
    shop.changes["cooldown"] = timedelta()
    await shop.firing_job("four")
    await shop.work()

    done = ("done", None)
    assert await workflow.ends() == [done, ("skipped", "cooldown"), done, done]


async def test_the_cap_is_for_requests_too(shop: Shop, workflow: Workflow) -> None:
    shop.changes["max_runs_per_day"] = 1
    await shop.firing_job("one")
    await shop.work()

    await shop.firing_job("two", trigger=JobTrigger.REQUEST, requested_by="someone")
    await shop.work()

    assert (await workflow.ends())[-1] == ("skipped", "over_cap")
    assert len(shop.model.asked) == 1


async def test_a_run_that_fails_ends_its_job(shop: Shop, workflow: Workflow) -> None:
    def broken(_: object) -> Any:
        raise RuntimeError("hostile text")

    shop.changes["open_run"] = broken
    await shop.firing_job()

    await shop.work()

    assert await workflow.ends() == [("failed", "internal_error")]


async def test_the_health_of_a_proposal_is_measured(shop: Shop) -> None:
    shop.health.state = HealthState.UNHEALTHY
    await shop.firing_job()

    await shop.work()

    assert (await shop.proposals())[0].body["health"]["state"] == "unhealthy"
