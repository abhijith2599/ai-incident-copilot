"""Deciding about an action: what was shown, once, and only while it is open."""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from http import HTTPStatus
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, text, update

from copilot.core.db import transaction
from copilot.engine.actions import Proposal
from copilot.engine.actions.models import ActionDecisionRow
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.incidents.models import IncidentRow
from tests.integration.postgres.api_rows import (
    add_execution,
    add_incident,
    add_proposals,
    add_run,
    close_incident,
)
from tests.integration.postgres.api_server import Api, running_api
from tests.unit.engine.agent.run_store_contract import report

pytestmark = pytest.mark.integration
REPORT = report().model_dump(mode="json")
ALTER_COMMIT = (
    "UPDATE action_proposals SET body = jsonb_set(body, '{action,to_commit}', CAST(:commit AS jsonb)) "
    "WHERE body #>> '{action,type}' = 'rollback_service'"
)


@pytest.fixture
async def api(migrated_database: str) -> AsyncIterator[Api]:
    async with running_api() as api:
        yield api


async def offer(api: Api, **options: Any) -> tuple[UUID, list[Proposal]]:
    incident_id = await add_incident(api.owner)
    run_id = await add_run(api.owner, incident_id, report=REPORT)
    return incident_id, await add_proposals(api.owner, incident_id, run_id, **options)


async def decide(
    client: httpx.AsyncClient, proposal: Proposal, approved: bool = True, sha256: str | None = None
) -> httpx.Response:
    body = {"approved": approved, "sha256": sha256 or proposal.sha256}
    return await client.post(f"/actions/{proposal.id}/decision", json=body)


async def stored(api: Api) -> list[tuple[UUID, bool, str]]:
    async with transaction(api.owner.sessions) as session:
        rows = await session.scalars(select(ActionDecisionRow))
        return [(row.action_id, row.approved, row.decided_by) for row in rows]


def problem(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


NOT_OPEN = (HTTPStatus.CONFLICT, "action.not_open")
OUTDATED = (HTTPStatus.CONFLICT, "action.outdated")


async def test_a_decision_is_stored_with_its_event(api: Api) -> None:
    incident_id, (rollback, _) = await offer(api)

    async with api.client(api.responder) as client:
        response = await decide(client, rollback)
        detail = (await client.get(f"/incidents/{incident_id}")).json()

    assert response.status_code == HTTPStatus.OK
    assert response.json()["decided_by"] == "on-call"
    assert await stored(api) == [(rollback.id, True, "on-call")]
    assert [action["status"] for action in detail["actions"]] == ["approved", "not_chosen"]
    async with transaction(api.owner.sessions) as session:
        [event] = await PostgresEventLog(session).after(incident_id, 0)
    assert (event.data.kind, event.run_id) == ("action_decided", rollback.run_id)


async def test_an_outdated_hash_and_an_unknown_action_are_refused(api: Api) -> None:
    _, (rollback, nothing) = await offer(api)
    unknown = rollback.model_copy(update={"id": uuid4()})

    async with api.client(api.responder) as client:
        assert problem(await decide(client, rollback, sha256=nothing.sha256)) == OUTDATED
        assert problem(await decide(client, unknown)) == (HTTPStatus.NOT_FOUND, "action.not_found")
        assert (await decide(client, rollback, sha256="1" * 63)).status_code == 422

    assert await stored(api) == []


async def test_an_altered_proposal_cannot_be_approved(api: Api) -> None:
    incident_id, (rollback, _) = await offer(api)
    async with transaction(api.owner.sessions) as session:
        # Only somebody who can switch the trigger off can do this; the hash still tells.
        await session.execute(text("ALTER TABLE action_proposals DISABLE TRIGGER ALL"))
        await session.execute(text(ALTER_COMMIT).bindparams(commit=f'"{"c" * 40}"'))

    async with api.client(api.responder) as client:
        assert problem(await decide(client, rollback)) == OUTDATED
        detail = (await client.get(f"/incidents/{incident_id}")).json()

    assert detail["actions"][0]["is_intact"] is False


@pytest.mark.parametrize("second", [True, False])
async def test_of_two_decisions_at_once_one_wins(api: Api, second: bool) -> None:
    _, (rollback, _) = await offer(api)

    async with api.client(api.responder) as client:
        answers = await asyncio.gather(*(decide(client, rollback, approved) for approved in (True, second)))

    assert sorted(answer.status_code for answer in answers) == [HTTPStatus.OK, HTTPStatus.CONFLICT]
    assert len(await stored(api)) == 1


async def test_of_two_options_approved_at_once_one_wins(api: Api) -> None:
    for _ in range(5):
        incident_id, proposals = await offer(api)
        async with api.client(api.responder) as client:
            answers = await asyncio.gather(*(decide(client, proposal) for proposal in proposals))

        assert sorted(answer.status_code for answer in answers) == [HTTPStatus.OK, HTTPStatus.CONFLICT]
        await close_incident(api.owner, incident_id)

    assert len(await stored(api)) == 5


async def test_what_is_no_longer_open_cannot_be_decided(api: Api) -> None:
    async with api.client(api.responder) as client:
        incident_id, (expired, _) = await offer(api, lifetime=timedelta(seconds=1))
        await asyncio.sleep(1.1)
        assert problem(await decide(client, expired)) == NOT_OPEN
        await close_incident(api.owner, incident_id)

        incident_id, (withdrawn, _) = await offer(api)
        await close_incident(api.owner, incident_id)
        assert problem(await decide(client, withdrawn)) == NOT_OPEN

        incident_id, (older, _) = await offer(api)
        await add_run(api.owner, incident_id, running=True)
        assert problem(await decide(client, older, approved=False)) == NOT_OPEN
        await close_incident(api.owner, incident_id)

        _, (claimed, _) = await offer(api)
        assert (await decide(client, claimed)).status_code == HTTPStatus.OK
        await add_execution(api.owner, claimed)
        assert problem(await decide(client, claimed)) == NOT_OPEN


async def test_a_decision_waits_for_a_close_that_is_under_way(api: Api) -> None:
    incident_id, (rollback, _) = await offer(api)
    closed = update(IncidentRow).where(IncidentRow.id == incident_id).values(status="resolved")

    async with api.client(api.responder) as client:
        async with transaction(api.owner.sessions) as session:
            await session.execute(closed)
            answer = asyncio.create_task(decide(client, rollback))
            await asyncio.sleep(0.5)
            assert not answer.done()
        assert problem(await answer) == NOT_OPEN

    assert await stored(api) == []
