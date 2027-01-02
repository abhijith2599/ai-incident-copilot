"""The event log and its signals, with the rights that the writers will have."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from sqlalchemy import make_url, text, update

from copilot.core.config import get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database, create_database, transaction
from copilot.engine.incidents import IncidentNotFoundError, IncidentOpened, IncidentStatus
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.incidents.models import IncidentRow
from copilot.engine.incidents.signals import EventSignals
from tests.integration.postgres.api_rows import add_incident
from tests.integration.postgres.logins import database_as

pytestmark = pytest.mark.integration
OPENED = IncidentOpened(service="gateway")
NEVER = 60.0  # a poll that never comes during a test


@pytest.fixture
async def database(migrated_database: str) -> AsyncIterator[Database]:
    async with database_as(DatabaseLogin.API) as database:
        yield database


@pytest.fixture
async def owner(migrated_database: str) -> AsyncIterator[Database]:
    database = create_database(get_settings())
    yield database
    await database.close()


def plain_dsn(url: str) -> str:
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


async def append(database: Database, incident_id: UUID) -> int:
    async with transaction(database.sessions) as session:
        return await PostgresEventLog(session).append(incident_id, OPENED)


async def numbers(database: Database, incident_id: UUID, after: int, limit: int = 100) -> list[int]:
    async with transaction(database.sessions) as session:
        found = await PostgresEventLog(session).after(incident_id, after, limit)
    return [event.number for event in found]


async def test_events_are_read_back_in_their_order(owner: Database, database: Database) -> None:
    incident_id, run_id = await add_incident(owner), uuid4()
    async with transaction(database.sessions) as session:
        log = PostgresEventLog(session)
        assert await log.append(incident_id, OPENED, run_id=run_id) == 1
        assert await log.append(incident_id, OPENED) == 2

    async with transaction(database.sessions) as session:
        first, second = await PostgresEventLog(session).after(incident_id, 0)

    assert (first.number, first.run_id, first.data) == (1, run_id, OPENED)
    assert (second.number, second.run_id) == (2, None)
    assert await numbers(database, incident_id, 1) == [2]
    assert await numbers(database, incident_id, 0, limit=1) == [1]
    assert await numbers(database, uuid4(), 0) == []


async def test_a_closed_incident_takes_events_and_an_unknown_one_none(
    owner: Database, database: Database
) -> None:
    incident_id = await add_incident(owner)
    async with transaction(owner.sessions) as session:
        await session.execute(update(IncidentRow).values(status=IncidentStatus.RESOLVED))

    assert await append(database, incident_id) == 1
    with pytest.raises(IncidentNotFoundError):
        await append(database, uuid4())


async def test_parallel_writers_leave_no_gap_and_a_reader_misses_nothing(
    owner: Database, database: Database
) -> None:
    incident_id = await add_incident(owner)
    total = 30

    async def write(index: int) -> None:
        async with transaction(database.sessions) as session:
            await PostgresEventLog(session).append(incident_id, OPENED)
            await asyncio.sleep(0.02 * (index % 3))  # commits in another order than the calls
            if index % 10 == 9:
                raise LookupError  # a rolled back number must not be lost

    async def read() -> list[int]:
        seen: list[int] = []
        while len(seen) < total - 3:
            seen += await numbers(database, incident_id, seen[-1] if seen else 0)
        return seen

    reader = asyncio.create_task(read())
    failed = await asyncio.gather(*(write(index) for index in range(total)), return_exceptions=True)

    assert sum(isinstance(item, LookupError) for item in failed) == 3
    async with asyncio.timeout(10):
        assert await reader == list(range(1, total - 2))


async def test_a_committed_event_wakes_the_readers_of_its_incident(
    migrated_database: str, owner: Database, database: Database
) -> None:
    incident_id = await add_incident(owner)
    signals = EventSignals(plain_dsn(migrated_database), poll_s=NEVER)
    signals.start()
    try:
        await asyncio.wait_for(signals.is_listening.wait(), 10)
        with signals.subscribe(incident_id) as reader, signals.subscribe(uuid4()) as other:
            reader.clear()
            await append(database, incident_id)
            await asyncio.wait_for(reader.wait(), 5)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(other.wait(), 0.3)
    finally:
        await signals.close()


async def test_a_lost_listener_connects_again(
    migrated_database: str, owner: Database, database: Database
) -> None:
    incident_id = await add_incident(owner)
    signals = EventSignals(plain_dsn(migrated_database), poll_s=NEVER, reconnect_s=0.1)
    signals.start()
    try:
        await asyncio.wait_for(signals.is_listening.wait(), 10)
        with signals.subscribe(incident_id) as reader:
            async with transaction(owner.sessions) as session:
                await session.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE query LIKE 'LISTEN%' AND datname = current_database()"
                    )
                )
            # The new connection wakes every reader: something may have been said while it was away.
            await asyncio.wait_for(reader.wait(), 10)
            reader.clear()
            await asyncio.wait_for(signals.is_listening.wait(), 10)
            await append(database, incident_id)
            await asyncio.wait_for(reader.wait(), 5)
    finally:
        await signals.close()


async def test_without_a_listener_the_poll_wakes_the_reader() -> None:
    signals = EventSignals("postgresql://nobody@127.0.0.1:1/none", poll_s=0.1, reconnect_s=0.1)
    signals.start()
    try:
        with signals.subscribe(uuid4()) as reader:
            await asyncio.wait_for(reader.wait(), 2)
        assert not signals.is_listening.is_set()
    finally:
        await signals.close()


async def test_an_unexpected_error_does_not_end_the_listener(
    migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect, calls = asyncpg.connect, 0

    async def fails_once(*args: Any, **options: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError
        return await connect(*args, **options)

    monkeypatch.setattr(asyncpg, "connect", fails_once)
    signals = EventSignals(plain_dsn(migrated_database), poll_s=NEVER, reconnect_s=0.1)
    signals.start()
    try:
        await asyncio.wait_for(signals.is_listening.wait(), 10)
    finally:
        await signals.close()
