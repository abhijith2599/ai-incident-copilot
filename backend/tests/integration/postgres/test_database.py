"""The settings `create_database` puts on its pool, each observed against a real server."""

import asyncio
import time
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from copilot.core.config import Settings, get_settings
from copilot.core.constants import DEFAULT_DB_TIMEOUT_SECONDS
from copilot.core.db import Database, create_database
from copilot.core.logging import configure_logging, get_logger
from copilot.engine.mcp_server.audit import PostgresAuditLog
from tests.integration.postgres.audit_rows import read_calls
from tests.integration.postgres.tcp_proxy import FreezingProxy
from tests.unit.engine.mcp_server.audit_contract import allowed_call

pytestmark = pytest.mark.integration

VALUE = "row-value-7f3a"
SHORT = 1.0


def settings_for(url: str) -> Settings:
    return get_settings().model_copy(update={"database_url": url})


@pytest.fixture
async def database(migrated_database: str) -> AsyncIterator[Database]:
    database = create_database(settings_for(migrated_database), timeout_s=SHORT)
    yield database
    await database.close()


async def test_default_bounds_statements_and_the_pool(migrated_database: str) -> None:
    database = create_database(settings_for(migrated_database))
    async with database.engine.connect() as connection:
        raw = await connection.get_raw_connection()
        # asyncpg has no public getter for the timeout it was given.
        config = raw.driver_connection._config  # type: ignore[union-attr]
        assert config.command_timeout == DEFAULT_DB_TIMEOUT_SECONDS
    assert database.engine.pool.timeout() == DEFAULT_DB_TIMEOUT_SECONDS  # type: ignore[attr-defined]
    await database.close()


async def test_slow_statement_times_out(database: Database) -> None:
    started = time.monotonic()

    with pytest.raises(TimeoutError):
        async with database.engine.connect() as connection:
            await connection.execute(text("SELECT pg_sleep(10)"))

    assert time.monotonic() - started < 5


async def test_connecting_to_a_silent_server_times_out(migrated_database: str) -> None:
    url = make_url(migrated_database)
    async with FreezingProxy(url.host or "127.0.0.1", url.port or 5432) as proxy:
        proxy.freeze()
        target = url.set(port=proxy.port).render_as_string(hide_password=False)
        database = create_database(settings_for(target), timeout_s=SHORT)
        started = time.monotonic()

        with pytest.raises(TimeoutError):
            async with database.engine.connect():
                pass

        assert time.monotonic() - started < 5
        await database.close()


async def test_error_text_carries_no_bound_values(database: Database) -> None:
    with pytest.raises(DBAPIError) as caught:
        async with database.engine.connect() as connection:
            await connection.execute(text("SELECT CAST(:value AS text), 1/0"), {"value": VALUE})

    assert VALUE not in str(caught.value)


async def test_logged_traceback_carries_no_row_values(
    database: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    insert = text("INSERT INTO tool_calls (id, called_at, subject) VALUES (gen_random_uuid(), now(), :v)")
    configure_logging(get_settings().model_copy(update={"log_json": True}))

    try:
        async with database.engine.connect() as connection:
            await connection.execute(insert, {"v": VALUE})
    except DBAPIError:
        get_logger("test").exception("write_failed")

    logged = capsys.readouterr().out
    assert "violates not-null constraint" in logged
    assert "DETAIL: [REDACTED]" in logged
    assert VALUE not in logged


async def test_record_recovers_after_the_server_drops_the_connection(database: Database) -> None:
    log = PostgresAuditLog(database.sessions)
    first, second = allowed_call(), allowed_call()
    await log.record(first)
    other = create_database(get_settings())
    async with other.engine.connect() as connection:
        await connection.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )
        )
    await other.close()
    await asyncio.sleep(0.2)

    await log.record(second)

    assert set(await read_calls(database)) == {first.id, second.id}
