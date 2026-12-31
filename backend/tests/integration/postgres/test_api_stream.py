"""The event stream: every event once, also after a lost connection, and no longer than its token."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from http import HTTPStatus
from uuid import UUID, uuid4

import pytest

from copilot.core.db import transaction
from copilot.engine.incidents import IncidentOpened
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.features.access import ApiRole
from copilot.features.access.constants import MAX_STREAMS_PER_TOKEN
from copilot.features.access.service import revoke_token
from copilot.features.incidents.services import stream_events
from tests.integration.postgres.api_rows import add_incident
from tests.integration.postgres.api_server import Api, add_token, running_api

pytestmark = pytest.mark.integration


@pytest.fixture
async def api(migrated_database: str) -> AsyncIterator[Api]:
    async with running_api() as api:
        yield api


async def write(api: Api, incident_id: UUID, count: int = 1) -> None:
    for _ in range(count):
        async with transaction(api.owner.sessions) as session:
            await PostgresEventLog(session).append(incident_id, IncidentOpened(service="gateway"))
            await asyncio.sleep(0.01)


@asynccontextmanager
async def stream(
    api: Api, incident_id: UUID, token: str, last: int | None = None
) -> AsyncIterator[AsyncIterator[str]]:
    headers = {} if last is None else {"Last-Event-ID": str(last)}
    path = f"/incidents/{incident_id}/events"
    async with api.client(token) as client, client.stream("GET", path, headers=headers) as response:
        assert response.status_code == HTTPStatus.OK
        assert response.headers["content-type"].startswith("text/event-stream")
        yield response.aiter_lines()


async def read(lines: AsyncIterator[str], count: int) -> list[int]:
    numbers: list[int] = []
    async with asyncio.timeout(15):
        async for line in lines:
            if line.startswith("id: "):
                numbers.append(int(line.removeprefix("id: ")))
            if line.startswith("data: "):
                data = json.loads(line.removeprefix("data: "))
                assert data["number"] == numbers[-1]
                if len(numbers) == count:
                    break
    return numbers


async def test_a_client_that_connects_again_gets_every_event_once(api: Api) -> None:
    incident_id = await add_incident(api.owner)
    await write(api, incident_id, 2)
    writers = [asyncio.create_task(write(api, incident_id, 10)) for _ in range(3)]

    async with stream(api, incident_id, api.viewer) as lines:
        seen = await read(lines, 7)
    async with stream(api, incident_id, api.viewer, last=seen[-1]) as lines:
        seen += await read(lines, 32 - len(seen))
    await asyncio.gather(*writers)

    assert seen == list(range(1, 33))


async def test_a_new_event_arrives_without_waiting_for_the_poll(api: Api) -> None:
    incident_id = await add_incident(api.owner)

    async with stream(api, incident_id, api.viewer) as lines:
        assert await anext(lines) == ": keep-alive"
        await write(api, incident_id)
        async with asyncio.timeout(2):  # the poll comes after 5 s
            assert await read(lines, 1) == [1]


async def test_a_quiet_stream_sends_heartbeats(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_events, "HEARTBEAT_S", 0.2)
    incident_id = await add_incident(api.owner)

    async with stream(api, incident_id, api.viewer) as lines, asyncio.timeout(3):
        beats = 0
        async for line in lines:
            beats += line == ": keep-alive"
            if beats == 3:
                break


@pytest.mark.parametrize("end", ["revoked", "expired"])
async def test_a_token_that_ends_ends_its_stream(api: Api, monkeypatch: pytest.MonkeyPatch, end: str) -> None:
    monkeypatch.setattr(stream_events, "HEARTBEAT_S", 0.2)
    incident_id = await add_incident(api.owner)
    lifetime = timedelta(seconds=2) if end == "expired" else timedelta(days=1)
    token = await add_token(api.owner, "short", ApiRole.VIEWER, lifetime)

    async with stream(api, incident_id, token) as lines:
        await anext(lines)
        if end == "revoked":
            async with transaction(api.owner.sessions) as session:
                assert await revoke_token(session, "short")
        async with asyncio.timeout(6):
            rest = [line async for line in lines]

    assert not [line for line in rest if line.startswith("data:")]


async def test_events_after_the_revocation_are_not_sent(api: Api) -> None:
    incident_id = await add_incident(api.owner)

    async with stream(api, incident_id, api.viewer) as lines:
        await anext(lines)
        async with transaction(api.owner.sessions) as session:
            await revoke_token(session, "watcher")
        await write(api, incident_id)
        async with asyncio.timeout(6):
            rest = [line async for line in lines]

    assert not [line for line in rest if line.startswith("data:")]


async def test_a_token_has_only_a_few_streams_and_gets_them_back(api: Api) -> None:
    incident_id = await add_incident(api.owner)
    path = f"/incidents/{incident_id}/events"

    async with contextlib.AsyncExitStack() as open_streams:
        for _ in range(MAX_STREAMS_PER_TOKEN):
            await open_streams.enter_async_context(stream(api, incident_id, api.viewer))
        async with api.client(api.viewer) as client:
            refused = await client.get(path)
        async with stream(api, incident_id, api.responder):
            pass  # counted per token

    assert (refused.status_code, refused.json()["code"]) == (429, "access.too_many_streams")
    # The server notices that the clients are gone within moments, not at once.
    for _ in range(50):
        if await _status(api, path) == HTTPStatus.OK:
            break
        await asyncio.sleep(0.2)
    assert await _status(api, path) == HTTPStatus.OK


async def _status(api: Api, path: str) -> int:
    async with api.client(api.viewer) as client, client.stream("GET", path) as response:
        status: int = response.status_code
    return status


async def test_an_unknown_incident_has_no_stream(api: Api) -> None:
    async with api.client(api.viewer) as client:
        response = await client.get(f"/incidents/{uuid4()}/events")
        bad = await client.get(f"/incidents/{uuid4()}/events", headers={"Last-Event-ID": "-1"})

    assert (response.status_code, response.json()["code"]) == (404, "incident.not_found")
    assert bad.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
