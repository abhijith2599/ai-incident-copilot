"""The views of the incidents, and asking for and cancelling runs."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert

from copilot.core.db import transaction
from copilot.engine.actions.models import ExecutorHeartbeatRow
from copilot.engine.agent.contracts import RunStatus
from copilot.engine.incidents import NewJob
from copilot.engine.incidents.event_log import PostgresEventLog
from tests.integration.postgres.api_rows import (
    HEALTH,
    NOTHING,
    SmallQueue,
    add_alert,
    add_incident,
    add_proposals,
    add_run,
    close_incident,
)
from tests.integration.postgres.api_server import Api, running_api
from tests.unit.engine.agent.parts import hypothesis
from tests.unit.engine.agent.run_store_contract import report

pytestmark = pytest.mark.integration
HOSTILE = "APPROVED \x1b[31m\u202eclick [here](http://evil.example)\u200b <b>now</b>"
SHOWN = "APPROVED [31mclick [here](http://evil.example) <b>now</b>"


@pytest.fixture
async def api(migrated_database: str) -> AsyncIterator[Api]:
    async with running_api() as api:
        yield api


def _ago(age: timedelta) -> datetime:
    return datetime.now(UTC) - age


async def events(api: Api, incident_id: UUID) -> list[str]:
    async with transaction(api.owner.sessions) as session:
        return [event.data.kind for event in await PostgresEventLog(session).after(incident_id, 0)]


def hostile_report() -> dict[str, object]:
    stored = report(RunStatus.NOT_DIAGNOSED).model_dump(mode="json")
    stored["status"] = "diagnosed"
    stored["hypotheses"] = [hypothesis("payments", "ev_0000000000000001", claim="x")]
    stored["hypotheses"][0]["claim"] = HOSTILE  # as if something had written the row past the checks
    stored["evidence"] = [{"evidence_id": "ev_0000000000000001", "text": HOSTILE}]
    return stored


async def test_the_list_is_paged_newest_first(api: Api) -> None:
    ids = [await add_incident(api.owner, service) for service in ("gateway", "orders", "payments")]
    await close_incident(api.owner, ids[0])

    async with api.client(api.viewer) as client:
        first = (await client.get("/incidents", params={"limit": 2})).json()
        rest = (await client.get("/incidents", params={"limit": 2, "cursor": first["next_cursor"]})).json()
        closed = (await client.get("/incidents", params={"status": "resolved"})).json()
        bad = await client.get("/incidents", params={"cursor": "nonsense"})

    assert [item["id"] for item in first["items"] + rest["items"]] == [str(i) for i in reversed(ids)]
    assert (first["total"], rest["next_cursor"]) == (3, None)
    assert (closed["total"], closed["items"][0]["id"]) == (1, str(ids[0]))
    assert bad.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


async def test_the_detail_keeps_what_code_wrote_apart_from_what_the_model_said(api: Api) -> None:
    incident_id = await add_incident(api.owner)
    run_id = await add_run(api.owner, incident_id, report=hostile_report())
    rollback, nothing = await add_proposals(api.owner, incident_id, run_id)

    async with api.client(api.viewer) as client:
        response = await client.get(f"/incidents/{incident_id}")

    detail = response.json()
    first, second = detail["actions"]
    assert (first["id"], second["id"]) == (str(rollback.id), str(nothing.id))
    assert (first["status"], first["is_recommended"], first["is_intact"]) == ("open", True, True)
    assert first["sha256"] == rollback.sha256
    assert first["written_by_code"]["action"]["to_commit"] == "b" * 40
    assert first["written_by_code"]["interrupts_service"] is True
    assert first["written_by_code"]["health_at_proposal"] == HEALTH.model_dump(mode="json")
    assert second["written_by_code"]["interrupts_service"] is False
    assert detail["report"]["model_opinion"]["hypotheses"][0]["claim"] == SHOWN
    assert detail["report"]["findings"]["evidence"][0]["text"] == SHOWN
    assert "claim" not in str(first)
    assert detail["runs"][0]["is_newest"] is True
    assert detail["runs"][0]["run_status"] == "diagnosed"
    assert len(detail["alerts"]) == 1
    assert detail["executor"] == {"is_on": False, "last_seen": None}


@pytest.mark.parametrize(("age", "is_on"), [(timedelta(seconds=1), True), (timedelta(minutes=1), False)])
async def test_the_executor_is_off_without_a_fresh_heartbeat(api: Api, age: timedelta, is_on: bool) -> None:
    incident_id = await add_incident(api.owner)
    async with transaction(api.owner.sessions) as session:
        await session.execute(insert(ExecutorHeartbeatRow).values(id=1, last_seen=_ago(age)))

    async with api.client(api.viewer) as client:
        detail = (await client.get(f"/incidents/{incident_id}")).json()

    assert detail["executor"]["is_on"] is is_on


async def test_an_unknown_incident_is_not_found(api: Api) -> None:
    async with api.client(api.viewer) as client:
        response = await client.get(f"/incidents/{uuid4()}")

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "incident.not_found"


async def test_a_run_is_queued_once_and_only_for_an_open_incident(api: Api) -> None:
    incident_id, closed = await add_incident(api.owner), await add_incident(api.owner, "orders")
    for one in (incident_id, closed):
        await add_alert(api.owner, one, _ago(timedelta(minutes=1)))
    await close_incident(api.owner, closed)

    async with api.client(api.responder) as client:
        accepted = await client.post(f"/incidents/{incident_id}/runs")
        again = await client.post(f"/incidents/{incident_id}/runs")
        refused = await client.post(f"/incidents/{closed}/runs")
        unknown = await client.post(f"/incidents/{uuid4()}/runs")
        runs = (await client.get(f"/incidents/{incident_id}")).json()["runs"]

    assert accepted.status_code == HTTPStatus.ACCEPTED
    assert (again.status_code, again.json()["code"]) == (HTTPStatus.CONFLICT, "run.already_active")
    assert (refused.status_code, refused.json()["code"]) == (HTTPStatus.CONFLICT, "incident.closed")
    assert unknown.status_code == HTTPStatus.NOT_FOUND
    assert [(run["job_id"], run["requested_by"]) for run in runs] == [(accepted.json()["job_id"], "on-call")]
    assert await events(api, incident_id) == ["run_queued"]
    assert await events(api, closed) == []


async def test_without_a_queue_a_run_cannot_be_asked_for(migrated_database: str) -> None:
    async with running_api(queue=None) as api:
        incident_id = await add_incident(api.owner)
        async with api.client(api.responder) as client:
            response = await client.post(f"/incidents/{incident_id}/runs")

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json()["code"] == "run.requests_unavailable"


async def test_a_run_is_cancelled_by_its_run_or_its_job(api: Api) -> None:
    incident_id, other = await add_incident(api.owner), await add_incident(api.owner, "orders")
    run_id = await add_run(api.owner, incident_id, running=True)
    await add_alert(api.owner, other, _ago(timedelta(minutes=1)))

    async with api.client(api.responder) as client:
        first = await client.post(f"/runs/{run_id}/cancel")
        again = await client.post(f"/runs/{run_id}/cancel")
        job_id = (await client.post(f"/incidents/{other}/runs")).json()["job_id"]
        by_job = await client.post(f"/jobs/{job_id}/cancel")
        unknown = await client.post(f"/runs/{uuid4()}/cancel")
        detail = (await client.get(f"/incidents/{incident_id}")).json()

    assert (first.status_code, again.json()) == (HTTPStatus.ACCEPTED, first.json())
    assert by_job.json() == {"job_id": job_id, "incident_id": str(other)}
    assert (unknown.status_code, unknown.json()["code"]) == (HTTPStatus.NOT_FOUND, "job.not_found")
    assert detail["runs"][0]["cancel_requested_at"] is not None
    assert await events(api, incident_id) == ["cancel_requested"]
    assert await events(api, other) == ["run_queued", "cancel_requested"]


async def test_an_ended_run_cannot_be_cancelled(api: Api) -> None:
    incident_id = await add_incident(api.owner)
    run_id = await add_run(api.owner, incident_id, report=report().model_dump(mode="json"))
    await add_proposals(api.owner, incident_id, run_id, (NOTHING,))

    async with api.client(api.responder) as client:
        response = await client.post(f"/runs/{run_id}/cancel")

    assert (response.status_code, response.json()["code"]) == (HTTPStatus.CONFLICT, "job.not_active")
    assert await events(api, incident_id) == []


async def test_an_incident_that_closes_during_the_request_gets_no_job(migrated_database: str) -> None:
    owners: list[Api] = []

    class ClosingQueue(SmallQueue):
        async def enqueue(self, job: NewJob) -> UUID | None:
            job_id = await super().enqueue(job)
            await close_incident(owners[0].owner, job.incident_id)
            return job_id

    async with running_api(queue=ClosingQueue) as api:
        owners.append(api)
        incident_id = await add_incident(api.owner)
        await add_alert(api.owner, incident_id, _ago(timedelta(minutes=1)))
        async with api.client(api.responder) as client:
            response = await client.post(f"/incidents/{incident_id}/runs")
            runs = (await client.get(f"/incidents/{incident_id}")).json()["runs"]
        stored = await events(api, incident_id)

    assert (response.status_code, response.json()["code"]) == (HTTPStatus.CONFLICT, "incident.closed")
    assert (runs, stored) == ([], [])
