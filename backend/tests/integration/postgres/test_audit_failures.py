"""Database down, hanging, frozen mid-connection, table locked and pool exhausted."""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError

from copilot.core.config import get_settings
from copilot.core.db import Database, create_database
from copilot.engine.mcp_server.audit import AUDIT_TIMEOUT_SECONDS, PostgresAuditLog
from copilot.engine.mcp_server.contracts import AuditError
from tests.integration.postgres.audit_rows import read_calls
from tests.integration.postgres.tcp_proxy import FreezingProxy
from tests.unit.engine.mcp_server.audit_contract import allowed_call, ok_result

pytestmark = pytest.mark.integration


def database_at(url: str, port: int | None = None) -> Database:
    target = make_url(url)
    if port is not None:
        target = target.set(host="127.0.0.1", port=port)
    settings = get_settings().model_copy(update={"database_url": target.render_as_string(False)})
    return create_database(settings, timeout_s=AUDIT_TIMEOUT_SECONDS)


async def assert_refused_in_time(write: Awaitable[None]) -> None:
    started = time.monotonic()
    with pytest.raises(AuditError) as caught:
        await write
    assert time.monotonic() - started <= AUDIT_TIMEOUT_SECONDS
    message = str(caught.value)
    assert not any(part in message for part in ("postgresql", "127.0.0.1", "INSERT", "UPDATE", "copilot"))


@pytest.fixture
async def database(migrated_database: str) -> AsyncIterator[Database]:
    database = database_at(migrated_database)
    yield database
    await database.close()


@pytest.fixture
async def proxy(migrated_database: str) -> AsyncIterator[FreezingProxy]:
    url = make_url(migrated_database)
    async with FreezingProxy(url.host or "127.0.0.1", url.port or 5432) as proxy:
        yield proxy


async def test_database_down(migrated_database: str) -> None:
    database = database_at(migrated_database, port=1)

    await assert_refused_in_time(PostgresAuditLog(database.sessions).record(allowed_call()))

    await database.close()


async def test_server_that_never_answers(migrated_database: str, proxy: FreezingProxy) -> None:
    database = database_at(migrated_database, proxy.port)
    proxy.freeze()

    await assert_refused_in_time(PostgresAuditLog(database.sessions).record(allowed_call()))

    await database.close()


async def test_connection_that_freezes_after_use(migrated_database: str, proxy: FreezingProxy) -> None:
    database = database_at(migrated_database, proxy.port)
    log = PostgresAuditLog(database.sessions)
    call = allowed_call()
    await log.record(call)
    proxy.freeze()

    await assert_refused_in_time(log.finish(call.id, ok_result()))
    await assert_refused_in_time(log.record(allowed_call()))

    await log.close()
    await database.close()


async def test_locked_table_then_recovery(database: Database) -> None:
    log = PostgresAuditLog(database.sessions)
    async with database.engine.connect() as blocker:
        await blocker.execute(text("LOCK TABLE tool_calls IN ACCESS EXCLUSIVE MODE"))
        await assert_refused_in_time(log.record(allowed_call()))
        await blocker.rollback()

    call = allowed_call()
    await log.record(call)

    assert list(await read_calls(database)) == [call.id]


async def test_exhausted_pool(database: Database) -> None:
    held = [await database.engine.connect() for _ in range(15)]

    await assert_refused_in_time(PostgresAuditLog(database.sessions).record(allowed_call()))

    for connection in held:
        await connection.close()


async def test_burst_of_200_is_bounded_and_never_claims_a_lost_row(database: Database) -> None:
    log = PostgresAuditLog(database.sessions)
    calls = [allowed_call(contains=str(number)) for number in range(200)]
    started = time.monotonic()

    done = await asyncio.gather(*(log.record(call) for call in calls), return_exceptions=True)

    assert time.monotonic() - started <= AUDIT_TIMEOUT_SECONDS + 0.5
    assert all(item is None or isinstance(item, AuditError) for item in done)
    await log.close()
    written = {call.id for call, item in zip(calls, done, strict=True) if item is None}
    assert written <= set(await read_calls(database))


async def test_outcome_is_stored_after_the_caller_is_cancelled(database: Database) -> None:
    log = PostgresAuditLog(database.sessions)
    call = allowed_call()
    await log.record(call)

    caller = asyncio.create_task(log.finish(call.id, ok_result()))
    await asyncio.sleep(0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    await log.close()

    assert (await read_calls(database))[call.id][1] == ok_result()


async def test_an_unmigrated_database_does_not_pass_the_check(empty_database: str) -> None:
    database = create_database(get_settings())
    try:
        with pytest.raises(ProgrammingError):
            await PostgresAuditLog(database.sessions).check()
    finally:
        await database.close()
