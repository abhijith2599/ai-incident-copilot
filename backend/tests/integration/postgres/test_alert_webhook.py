"""What a notification leaves in the database, with the rights of the api."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select, text, update

from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import transaction
from copilot.engine.actions import Outcome
from copilot.engine.actions.models import ActionDecisionRow, ActionExecutionRow, ActionProposalRow
from copilot.engine.incidents import EventKind, IncidentStatus
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.incidents.models import IncidentAlertRow, IncidentRow, RunJobRow
from copilot.features.alerts.repository import AlertRepository
from copilot.features.alerts.schemas import Notification
from copilot.features.alerts.service import AlertParts, take_notification
from tests.integration.postgres.workflow_parts import ERRORS, LATENCY, Workflow, seconds_ago
from tests.integration.postgres.workflow_rows import DECISION, EXECUTION, PROPOSAL
from tests.unit.features.alerts.notifications import alert, body, rfc3339

pytestmark = pytest.mark.integration
OPENED, JOINED, QUEUED = EventKind.INCIDENT_OPENED, EventKind.ALERT_JOINED, EventKind.RUN_QUEUED


class Webhook:
    """The webhook behind its door."""

    def __init__(self, workflow: Workflow, parts: AlertParts) -> None:
        self.workflow, self.parts = workflow, parts

    async def send(self, *alerts: dict[str, Any], runs_enabled: bool = True) -> int:
        parts = AlertParts(self.parts.sessions, self.parts.events, runs_enabled)
        return (await take_notification(parts, Notification.model_validate(body(*alerts)))).taken

    async def alerts(self) -> list[IncidentAlertRow]:
        async with self.workflow.owner.sessions() as session:
            return list(
                await session.scalars(select(IncidentAlertRow).order_by(IncidentAlertRow.received_at))
            )


@pytest.fixture
async def webhook(workflow: Workflow) -> Webhook:
    api = await workflow.login(DatabaseLogin.API)
    return Webhook(workflow, AlertParts(api.sessions, PostgresEventLog, runs_enabled=True))


def firing(name: str = ERRORS, began: float = 70, **changes: Any) -> dict[str, Any]:
    start = {"startsAt": rfc3339(seconds_ago(began)), "fingerprint": uuid4().hex[:16]}
    return alert(name, **(start | changes))


async def test_an_alert_opens_an_incident_and_queues_a_run(webhook: Webhook, workflow: Workflow) -> None:
    sent = firing()

    assert await webhook.send(sent) == 1

    (incident,), (job,) = await workflow.incidents(), await workflow.jobs()
    assert (incident.service, incident.status) == ("gateway", "open")
    assert await workflow.kinds(incident.id) == [OPENED, JOINED, QUEUED]
    began = datetime.fromisoformat(sent["startsAt"])
    assert (job.not_before, job.expires_at) == (began + timedelta(seconds=60), began + timedelta(minutes=10))
    assert (job.incident_id, job.trigger, job.alert_starts_at) == (incident.id, "alert", began)


async def test_a_repeated_notification_changes_nothing(webhook: Webhook, workflow: Workflow) -> None:
    sent = firing()
    await webhook.send(sent)
    (before,) = await workflow.incidents()

    assert await webhook.send(sent, sent) == 2
    assert await asyncio.gather(*(webhook.send(sent) for _ in range(5))) == [1] * 5

    (after,) = await workflow.incidents()
    assert after.last_event == before.last_event
    assert len(await workflow.jobs()) == len(await webhook.alerts()) == 1


async def test_the_same_alert_many_times_at_once_is_one(webhook: Webhook, workflow: Workflow) -> None:
    sent = firing()

    await asyncio.gather(*(webhook.send(sent) for _ in range(8)))

    (incident,) = await workflow.incidents()
    assert await workflow.kinds(incident.id) == [OPENED, JOINED, QUEUED]


async def test_two_alerts_of_one_fault_are_one_incident_and_one_run(
    webhook: Webhook, workflow: Workflow
) -> None:
    await asyncio.gather(webhook.send(firing(ERRORS)), webhook.send(firing(LATENCY)))

    (incident,) = await workflow.incidents()
    kinds = await workflow.kinds(incident.id)
    assert (kinds.count(OPENED), kinds.count(JOINED), kinds.count(QUEUED)) == (1, 2, 1)
    assert len(await workflow.jobs()) == 1


@pytest.mark.parametrize(
    ("end", "jobs"),
    [
        ({"status": "done", "finished_at": seconds_ago(5)}, 1),
        ({"status": "cancelled", "finished_at": seconds_ago(5)}, 1),
        ({"status": "done", "finished_at": seconds_ago(1000)}, 2),  # its options are over
        ({"status": "failed", "finished_at": seconds_ago(5), "end_code": "x"}, 2),
        ({"status": "skipped", "finished_at": seconds_ago(5), "end_code": "x"}, 2),
    ],
)
async def test_a_later_alert_does_not_withdraw_fresh_options(
    webhook: Webhook, workflow: Workflow, end: dict[str, Any], jobs: int
) -> None:
    await webhook.send(firing(ERRORS))
    await workflow.change(RunJobRow, attempts=1, run_id=uuid4(), **end)

    await webhook.send(firing(LATENCY))

    assert len(await workflow.incidents()) == 1
    assert len(await workflow.jobs()) == jobs


async def test_a_job_that_is_skipped_at_this_moment_does_not_count(
    webhook: Webhook, workflow: Workflow
) -> None:
    await webhook.send(firing(ERRORS))
    skipped = {"status": "skipped", "finished_at": seconds_ago(0), "end_code": "cooldown"}

    async with transaction(workflow.owner.sessions) as session:
        await session.execute(update(RunJobRow).values(**skipped))
        sending = asyncio.create_task(webhook.send(firing(LATENCY)))
        await asyncio.sleep(0.5)
        # The incident is free: a worker takes its lock after the one of the job.
        await session.execute(text("SET LOCAL lock_timeout = '1s'"))
        await session.execute(update(IncidentRow).values(last_event=IncidentRow.last_event))
    await sending

    assert [job.status for job in await workflow.jobs()] == ["skipped", "waiting"]


async def test_an_alert_that_joins_a_closing_incident_opens_a_new_one(
    webhook: Webhook, workflow: Workflow
) -> None:
    await webhook.send(firing(ERRORS))

    async with transaction(workflow.owner.sessions) as session:
        await session.execute(update(IncidentRow).values(status="resolved"))
        sending = asyncio.create_task(webhook.send(firing(LATENCY)))
        await asyncio.sleep(0.5)
    await sending

    old, new = await workflow.incidents()
    assert [old.status, new.status] == ["resolved", "open"]
    assert (await workflow.kinds(old.id)).count(JOINED) == 1
    assert await workflow.kinds(new.id) == [OPENED, JOINED, QUEUED]


async def test_an_incident_that_closes_before_the_alert_is_stored_is_noticed(
    webhook: Webhook, workflow: Workflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = await workflow.incident()
    follows_an_action = AlertRepository.follows_an_action

    async def closed_first(rows: AlertRepository, starts_at: datetime) -> bool:
        closed = IncidentStatus.RESOLVED.value
        await workflow.change(IncidentRow, IncidentRow.id == old, status=closed)
        return await follows_an_action(rows, starts_at)

    monkeypatch.setattr(AlertRepository, "follows_an_action", closed_first)

    await webhook.send(firing())

    _, new = await workflow.incidents()
    assert await workflow.kinds(old) == []
    assert await workflow.kinds(new.id) == [OPENED, JOINED, QUEUED]


async def test_a_late_firing_does_not_reopen(webhook: Webhook, workflow: Workflow) -> None:
    sent = firing()
    await webhook.send(sent)
    await webhook.send(sent | {"status": "resolved", "endsAt": rfc3339(seconds_ago(1))})
    await workflow.change(IncidentRow, status=IncidentStatus.RESOLVED.value)

    await webhook.send(sent)

    assert [incident.status for incident in await workflow.incidents()] == ["resolved"]


async def test_a_resolved_notification_is_only_noted(webhook: Webhook, workflow: Workflow) -> None:
    sent, ended = firing(), rfc3339(seconds_ago(1))
    await webhook.send(sent)

    assert await webhook.send(sent | {"status": "resolved", "endsAt": ended}) == 1
    assert await webhook.send(sent | {"status": "resolved", "endsAt": rfc3339(seconds_ago(0))}) == 1

    (incident,), (job,), (stored,) = (
        await workflow.incidents(),
        await workflow.jobs(),
        await webhook.alerts(),
    )
    assert (incident.status, job.status, job.cancel_requested_at) == ("open", "waiting", None)
    assert stored.ends_at == datetime.fromisoformat(ended)
    assert await workflow.kinds(incident.id) == [OPENED, JOINED, QUEUED, EventKind.ALERT_ENDED]


async def test_alerts_of_no_use_leave_nothing(webhook: Webhook, workflow: Workflow) -> None:
    unknown_end = firing(status="resolved", endsAt=rfc3339(seconds_ago(1)))
    future_end = firing(status="resolved", endsAt=rfc3339(seconds_ago(-60)))

    assert await webhook.send(firing(began=-40), firing(name="Other"), unknown_end, future_end) == 0

    assert (await workflow.incidents(), await webhook.alerts()) == ([], [])


async def test_a_clock_that_runs_a_little_ahead_is_fine(webhook: Webhook) -> None:
    assert await webhook.send(firing(began=-20)) == 1


async def test_an_alert_that_began_long_ago_starts_no_run(webhook: Webhook, workflow: Workflow) -> None:
    await webhook.send(firing(began=601))

    (incident,) = await workflow.incidents()
    assert await workflow.kinds(incident.id) == [OPENED, JOINED]


async def test_the_switch_keeps_the_incident_and_starts_no_run(webhook: Webhook, workflow: Workflow) -> None:
    await webhook.send(firing(), runs_enabled=False)

    (incident,) = await workflow.incidents()
    assert await workflow.kinds(incident.id) == [OPENED, JOINED]
    assert await workflow.jobs() == []


async def carried_out(workflow: Workflow, seconds: float, outcome: Outcome | None) -> UUID:
    """An action that began so long ago, in an incident that is closed by now."""
    incident_id, run_id, action_id = await workflow.incident(status=IncidentStatus.RESOLVED), uuid4(), uuid4()
    await workflow.start_run(run_id)
    ids = {"run_id": run_id}
    ended = None if outcome is None else datetime.now(UTC)
    values = {"started_at": seconds_ago(seconds), "outcome": outcome, "finished_at": ended}
    async with transaction(workflow.owner.sessions) as session:
        proposal = PROPOSAL | ids | {"id": action_id, "incident_id": incident_id}
        await session.execute(insert(ActionProposalRow).values(**proposal))
        await session.execute(insert(ActionDecisionRow).values(**DECISION | ids | {"action_id": action_id}))
        await session.execute(
            insert(ActionExecutionRow).values(**EXECUTION | values | {"action_id": action_id})
        )
    return incident_id


@pytest.mark.parametrize(
    ("seconds", "outcome", "belongs"),
    [
        (300, Outcome.SUCCEEDED, True),
        (300, Outcome.UNKNOWN, True),
        (300, None, True),
        (300, Outcome.REFUSED_STALE, False),  # nothing was done
        (440, Outcome.SUCCEEDED, False),
        (60, Outcome.SUCCEEDED, False),  # the alert is older than the action
    ],
)
async def test_alerts_after_an_action_belong_to_it(
    webhook: Webhook, workflow: Workflow, seconds: float, outcome: Outcome | None, belongs: bool
) -> None:
    await carried_out(workflow, seconds, outcome)

    await webhook.send(firing(began=70))

    (stored,) = await webhook.alerts()
    assert stored.after_action is belongs
    assert len(await workflow.jobs()) == (0 if belongs else 1)


async def test_an_impossible_start_does_not_cost_the_alerts_beside_it(
    webhook: Webhook, workflow: Workflow
) -> None:
    assert await webhook.send(firing(startsAt="0001-01-01T00:00:00Z"), firing()) == 1

    assert len(await workflow.jobs()) == 1
