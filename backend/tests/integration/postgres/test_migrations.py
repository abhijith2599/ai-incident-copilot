"""Models and migrations agree, and the database itself keeps the audit table append-only."""

# ruff: noqa: S608  the SQL is assembled from constants in this file

import asyncio
from collections.abc import AsyncIterator

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from copilot.core.config import get_settings
from copilot.core.db import Base, create_database
from copilot.engine.mcp_server.audit import PostgresAuditLog
from tests.integration.postgres.conftest import alembic_config, migrate
from tests.unit.engine.mcp_server.audit_contract import allowed_call, ok_result, refused_call

pytestmark = pytest.mark.integration

AGENT_TABLES = ("tool_calls", "runs", "evidence", "llm_calls", "quota_reservations")
WORKFLOW_TABLES = (
    "incidents",
    "incident_alerts",
    "run_jobs",
    "incident_events",
    "action_proposals",
    "action_decisions",
    "action_executions",
    "api_tokens",
    "executor_heartbeat",
)
TABLES = (*AGENT_TABLES, *WORKFLOW_TABLES)
NAMES = ", ".join(f"'{table}'" for table in TABLES)
SCHEMA_QUERIES = (
    "SELECT conrelid::regclass || '.' || conname, pg_get_constraintdef(oid) FROM pg_constraint "
    f"WHERE conrelid::regclass::text IN ({NAMES}) ORDER BY 1",
    f"SELECT indexname, indexdef FROM pg_indexes WHERE tablename IN ({NAMES}) ORDER BY 1",
    "SELECT table_name || '.' || column_name, concat_ws(' ', data_type, is_nullable, column_default) "
    f"FROM information_schema.columns WHERE table_name IN ({NAMES}) ORDER BY 1",
)


async def describe(connection: AsyncConnection) -> list[list[tuple[str, str]]]:
    return [
        [(str(a), str(b)) for a, b in (await connection.execute(text(query))).all()]
        for query in SCHEMA_QUERIES
    ]


def autogenerate_diff(connection: Connection) -> list[object]:
    return list(compare_metadata(MigrationContext.configure(connection), Base.metadata))


async def test_models_match_migrations(migrated_database: str) -> None:
    engine = create_async_engine(migrated_database)
    async with engine.connect() as connection:
        assert await connection.run_sync(autogenerate_diff) == []
        migrated = await describe(connection)
        # Autogenerate ignores CHECK constraints, so build the models' own tables and compare the catalog.
        await connection.execute(text(f"DROP TABLE {', '.join(TABLES)}"))
        await connection.run_sync(Base.metadata.create_all)
        assert await describe(connection) == migrated
        assert {name.split(".")[0] for name, _ in migrated[2]} == set(TABLES)
        await connection.rollback()
    await engine.dispose()


async def test_autogenerate_leaves_unknown_tables_alone(migrated_database: str) -> None:
    engine = create_async_engine(migrated_database)
    async with engine.begin() as connection:
        await connection.execute(text("CREATE TABLE checkpoints (id text PRIMARY KEY)"))
        await connection.execute(text("CREATE INDEX checkpoints_by_id ON checkpoints (id)"))
    await engine.dispose()

    # `alembic check` runs migrations/env.py and raises if autogenerate would change anything.
    await asyncio.to_thread(command.check, alembic_config())


async def test_downgrade_removes_everything_and_upgrade_returns(migrated_database: str) -> None:
    leftovers = text(
        "SELECT to_regclass('tool_calls')::text UNION ALL "
        "SELECT proname FROM pg_proc WHERE proname LIKE 'tool_calls%'"
    )
    engine = create_async_engine(migrated_database)

    await migrate("0001", down=True)
    async with engine.connect() as connection:
        assert (await connection.execute(leftovers)).scalars().all() == [None]
    await migrate("head")
    async with engine.connect() as connection:
        assert (await connection.execute(leftovers)).scalars().first() == "tool_calls"
    await engine.dispose()


async def test_agent_tables_can_be_removed_and_returned(migrated_database: str) -> None:
    present = text(f"SELECT tablename FROM pg_tables WHERE tablename IN ({NAMES})")
    engine = create_async_engine(migrated_database)

    await migrate("0003", down=True)
    async with engine.connect() as connection:
        assert (await connection.execute(present)).scalars().all() == ["tool_calls"]
    await migrate("head")
    async with engine.connect() as connection:
        assert set((await connection.execute(present)).scalars()) == set(TABLES)
    await engine.dispose()


async def test_workflow_tables_can_be_removed_and_returned(migrated_database: str) -> None:
    tables = text(f"SELECT tablename FROM pg_tables WHERE tablename IN ({NAMES})")
    functions = text(
        "SELECT proname FROM pg_proc WHERE proname = 'refuse_change' OR proname LIKE '%_guard_%'"
    )
    granted = text(
        "SELECT count(*) FROM information_schema.column_privileges WHERE grantee LIKE 'copilot\\_%'"
    )
    engine = create_async_engine(migrated_database)

    await migrate("0004", down=True)
    async with engine.connect() as connection:
        assert set((await connection.execute(tables)).scalars()) == set(AGENT_TABLES)
        assert (await connection.execute(functions)).scalars().all() == ["tool_calls_guard_update"]
        assert (await connection.execute(granted)).scalar_one() == 0
    await migrate("head")
    async with engine.connect() as connection:
        assert set((await connection.execute(tables)).scalars()) == set(TABLES)
        assert len((await connection.execute(functions)).scalars().all()) == 7
        assert (await connection.execute(granted)).scalar_one() > 0
    await engine.dispose()


@pytest.fixture
async def filled(migrated_database: str) -> AsyncIterator[AsyncConnection]:
    """A connection to a table holding a finished, an open and a refused call."""
    database = create_database(get_settings())
    log = PostgresAuditLog(database.sessions)
    finished = allowed_call("finished")
    for call in (finished, allowed_call("open"), refused_call("nope", {})):
        await log.record(call)
    await log.finish(finished.id, ok_result())
    async with database.engine.connect() as connection:
        yield connection
    await database.close()


FINISH = "outcome = 'ok', duration_ms = 1, chars = 1, truncated = false"
OPEN = "arguments->>'contains' = 'open'"


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM tool_calls",
        "DELETE FROM tool_calls WHERE false",
        "TRUNCATE tool_calls",
        "SET session_replication_role = replica; DELETE FROM tool_calls",
        "UPDATE tool_calls SET tool = 'x'",
        f"UPDATE tool_calls SET {FINISH}, subject = 'other' WHERE {OPEN}",
        f"UPDATE tool_calls SET {FINISH}, arguments = '{{}}' WHERE {OPEN}",
        f"UPDATE tool_calls SET {FINISH}, run_id = NULL WHERE {OPEN}",
        f"UPDATE tool_calls SET {FINISH} WHERE decision <> 'allowed'",
        f"UPDATE tool_calls SET {FINISH} WHERE outcome IS NOT NULL",
        "UPDATE tool_calls SET outcome = NULL, duration_ms = NULL, chars = NULL, truncated = NULL, "
        "sha256 = NULL, evidence_id = NULL WHERE outcome IS NOT NULL",
        "UPDATE tool_calls SET outcome = outcome",
    ],
)
async def test_stored_calls_cannot_be_changed_or_removed(filled: AsyncConnection, statement: str) -> None:
    with pytest.raises(DBAPIError, match="append-only"):
        for part in statement.split("; "):
            await filled.execute(text(part))


async def test_refused_call_cannot_be_inserted_with_an_outcome(filled: AsyncConnection) -> None:
    copy = text(
        "INSERT INTO tool_calls SELECT (jsonb_populate_record(t, jsonb_build_object("
        "'id', gen_random_uuid(), 'outcome', 'ok', 'duration_ms', 1, 'chars', 1, 'truncated', false))).* "
        "FROM tool_calls t WHERE decision <> 'allowed'"
    )

    with pytest.raises(DBAPIError, match="outcome_only_if_allowed"):
        await filled.execute(copy)


async def test_guard_ignores_operators_of_the_session(filled: AsyncConnection) -> None:
    for statement in (
        "CREATE SCHEMA evil",
        "CREATE FUNCTION evil.same(jsonb, jsonb) RETURNS boolean LANGUAGE sql AS 'SELECT true'",
        "CREATE OPERATOR evil.= (LEFTARG = jsonb, RIGHTARG = jsonb, FUNCTION = evil.same)",
        "SET search_path = evil, pg_catalog, public",
    ):
        await filled.execute(text(statement))

    with pytest.raises(DBAPIError, match="append-only"):
        await filled.execute(text(f"UPDATE tool_calls SET {FINISH}, subject = 'other' WHERE {OPEN}"))


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("tool", "repeat('a', 65)"),
        ("tool", "E'a\\nb'"),
        ("tool", "'caf\u00e9'"),
        ("arguments", "'{}'::jsonb"),
        ("rejected_size", "NULL::int"),
        ("role", "'admin'"),
        ("scope", "'snapshot:../etc'"),
        ("scope", "E'live\\n'"),
        # Full-width digits, which a locale can count as digits.
        ("scope", "E'snapshot:inc-\\uff12\\uff10\\uff12\\uff1612\\uff10\\uff11T100000Z-0a1b2c'"),
        ("subject", "'a b'"),
        ("jti", "repeat('a', 65)"),
        ("decision", "'maybe'"),
        ("rejected_size", "-1"),
        ("rejected_sha256", "'xyz'"),
        ("outcome", "'ok'"),
        ("evidence_id", "'ev_0123456789abcdef'"),
    ],
)
async def test_constraints_refuse_bad_rows(filled: AsyncConnection, column: str, value: str) -> None:
    # Copy a stored refused call, replacing one column.
    copy = text(
        "INSERT INTO tool_calls SELECT (jsonb_populate_record(t, "
        f"jsonb_build_object('id', gen_random_uuid(), '{column}', {value}))).* "
        "FROM tool_calls t WHERE decision <> 'allowed'"
    )

    with pytest.raises(DBAPIError, match="violates check constraint"):
        await filled.execute(copy)
