"""A quota database that is down, frozen, locked or without its table: nothing is sent uncounted."""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from copilot.core.config import get_settings
from copilot.core.db import Database, create_database
from copilot.engine.llm_gateway.contracts import Reservation
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.llm_gateway.quota import PostgresQuotaStore
from tests.integration.postgres.quota_rows import counted_calls, quota
from tests.integration.postgres.tcp_proxy import FreezingProxy

pytestmark = pytest.mark.integration
DEADLINE_S = 1.0
CLEAN_UP_S = 2.0  # the driver's own limit for closing a frozen connection


def database_at(url: str, port: int | None = None) -> Database:
    target = make_url(url)
    if port is not None:
        target = target.set(host="127.0.0.1", port=port)
    settings = get_settings().model_copy(update={"database_url": target.render_as_string(False)})
    return create_database(settings)


async def assert_unavailable(work: Awaitable[object]) -> None:
    started = time.monotonic()
    with pytest.raises(LlmDeferredError) as caught:
        await work
    assert caught.value.reason is DeferReason.QUOTA_STORE_UNAVAILABLE
    assert caught.value.__context__ is None
    assert time.monotonic() - started < DEADLINE_S + CLEAN_UP_S + 1


@pytest.fixture
async def proxy(migrated_database: str) -> AsyncIterator[FreezingProxy]:
    url = make_url(migrated_database)
    async with FreezingProxy(url.host or "127.0.0.1", url.port or 5432) as proxy:
        yield proxy


async def test_database_down(migrated_database: str) -> None:
    database = database_at(migrated_database, port=1)
    store = PostgresQuotaStore(database.sessions, deadline_s=DEADLINE_S)

    await assert_unavailable(store.reserve(quota(), 10))
    await assert_unavailable(store.block(quota(), wait_s=None))

    await database.close()


async def test_connection_that_freezes_after_use(migrated_database: str, proxy: FreezingProxy) -> None:
    database = database_at(migrated_database, proxy.port)
    store = PostgresQuotaStore(database.sessions, deadline_s=DEADLINE_S)
    place = await store.reserve(quota(), 10)
    assert isinstance(place, Reservation)
    proxy.freeze()

    await assert_unavailable(store.settle(place.id, 5))
    await assert_unavailable(store.reserve(quota(), 10))

    await database.close()


async def test_a_lock_that_is_held_too_long(migrated_database: str) -> None:
    database = database_at(migrated_database)
    store = PostgresQuotaStore(database.sessions, deadline_s=DEADLINE_S)
    async with database.engine.connect() as blocker:
        await blocker.execute(text("LOCK TABLE quota_reservations IN ACCESS EXCLUSIVE MODE"))
        await assert_unavailable(store.reserve(quota(), 10))
        await blocker.rollback()

    assert isinstance(await store.reserve(quota(), 10), Reservation)
    assert await counted_calls(database) == 1
    await database.close()


async def test_a_database_without_the_table(empty_database: str) -> None:
    database = database_at(empty_database)

    await assert_unavailable(PostgresQuotaStore(database.sessions).reserve(quota(), 10))

    await database.close()


async def test_many_at_once_never_pass_the_limit(migrated_database: str) -> None:
    database = database_at(migrated_database)
    store = PostgresQuotaStore(database.sessions)

    outcomes = await asyncio.gather(*(store.reserve(quota(rpm=5), 10) for _ in range(30)))

    assert sum(isinstance(outcome, Reservation) for outcome in outcomes) == 5
    assert await counted_calls(database) == 5
    await database.close()
