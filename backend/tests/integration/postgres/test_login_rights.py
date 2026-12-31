"""Who may do what, tried out as the login of each process."""

# ruff: noqa: S608  the SQL is assembled from constants in this file

from collections import defaultdict

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.exc import DBAPIError

from copilot.core.config import get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Base, Database, create_database, require_login
from copilot.core.errors import WrongDatabaseLoginError
from copilot.engine.actions.models import ActionDecisionRow
from tests.integration.postgres.logins import database_as
from tests.integration.postgres.workflow_rows import ACTION_ID, DECISION, INCIDENT_ID, RUN_ID, SHA, add_rows

pytestmark = pytest.mark.integration
API, WORKER, EXECUTOR, MCP = DatabaseLogin
READ = {"SELECT"}
ADD = {"SELECT", "INSERT"}
WORKFLOW = {
    "incidents",
    "incident_alerts",
    "run_jobs",
    "incident_events",
    "action_proposals",
    "action_decisions",
    "action_executions",
    "api_tokens",
    "executor_heartbeat",
}


def columns(right: str, *names: str) -> set[str]:
    return {f"{right} {name}" for name in names}


COUNTS_EVENTS = {"SELECT", *columns("UPDATE", "status", "last_event")}
NEW_EVENT = READ | columns("INSERT", "incident_id", "number", "run_id", "kind", "data")
OUTCOME = ("outcome", "finished_at", "image_id")
EXPECTED: dict[DatabaseLogin, dict[str, set[str]]] = {
    API: {
        "incidents": COUNTS_EVENTS | columns("INSERT", "id", "service", "status"),
        "incident_events": NEW_EVENT,
        "incident_alerts": READ
        | columns("INSERT", "fingerprint", "starts_at", "incident_id", "name", "symptom", "severity")
        | columns("INSERT", "after_action", "ends_at")
        | columns("UPDATE", "ends_at"),
        "run_jobs": READ
        | columns("INSERT", "id", "incident_id", "alert_fingerprint", "alert_starts_at", "trigger")
        | columns("INSERT", "requested_by", "not_before", "expires_at")
        | columns("UPDATE", "cancel_requested_at"),
        "action_decisions": READ
        | columns("INSERT", "action_id", "run_id", "approved", "sha256", "decided_by"),
        "action_proposals": READ,
        "action_executions": READ,
        "executor_heartbeat": READ,
        "api_tokens": READ,
        "runs": READ,
        "evidence": READ,
    },
    WORKER: {
        "incidents": COUNTS_EVENTS,
        "incident_events": NEW_EVENT,
        "incident_alerts": READ,
        "run_jobs": READ
        | columns("UPDATE", "status", "attempts", "run_id", "lease_owner", "lease_until")
        | columns("UPDATE", "finished_at", "end_code"),
        "action_proposals": READ
        | columns("INSERT", "id", "incident_id", "run_id", "position", "recommended", "body")
        | columns("INSERT", "sha256", "as_of", "expires_at"),
        "action_decisions": READ,
        "action_executions": READ,
        "runs": READ
        | columns("INSERT", "id", "status", "scope", "as_of", "pinned", "alert", "models")
        | columns("UPDATE", "status", "finished_at", "report", "stop_code", "retry_at"),
        "evidence": ADD,
        "llm_calls": READ
        | columns("INSERT", "run_id", "node", "seq", "request", "request_sha256", "response")
        | columns("INSERT", "response_sha256", "model_settings"),
        "quota_reservations": READ
        | columns("INSERT", "id", "account", "provider", "model_id", "kind", "reserved_tokens")
        | columns("INSERT", "blocked_until")
        | columns("UPDATE", "settled_tokens", "settled_at"),
    },
    EXECUTOR: {
        "incidents": COUNTS_EVENTS,
        "incident_events": NEW_EVENT,
        "run_jobs": READ,
        "action_proposals": READ,
        "action_decisions": READ,
        "action_executions": READ
        | columns("INSERT", "action_id", "sha256", *OUTCOME)
        | columns("UPDATE", *OUTCOME),
        "executor_heartbeat": ADD | columns("UPDATE", "last_seen"),
    },
    MCP: {
        "tool_calls": {"INSERT"}
        | columns("SELECT", "id", "decision", "outcome")
        | columns("UPDATE", "outcome", "duration_ms", "chars", "truncated", "sha256", "evidence_id"),
    },
}
GRANTED = """
SELECT grantee, table_name, right_name FROM (
    SELECT relacl_entry.grantee, relname AS table_name, privilege_type AS right_name, relowner
    FROM pg_class, aclexplode(relacl) AS relacl_entry WHERE relnamespace = 'public'::regnamespace
    UNION ALL
    SELECT attacl_entry.grantee, relname, privilege_type || ' ' || attname, relowner
    FROM pg_attribute JOIN pg_class ON pg_class.oid = attrelid, aclexplode(attacl) AS attacl_entry
    WHERE relnamespace = 'public'::regnamespace
) AS entries WHERE grantee <> relowner
"""


async def test_each_login_has_exactly_these_rights(migrated_database: str) -> None:
    database = create_database(get_settings())
    found: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    async with database.engine.connect() as connection:
        roles = await connection.execute(text("SELECT oid, rolname FROM pg_roles"))
        names: dict[int, str] = {role.oid: role.rolname for role in roles}
        for grantee, table, right in await connection.execute(text(GRANTED)):
            # Everybody may look at the views of an extension of the image, which hide foreign statements.
            if not table.startswith("pg_stat_statements"):
                found[names.get(grantee, "everybody")][table].add(right)
        # A key from a sequence would need a right of its own, which nobody has.
        sequences = "SELECT count(*) FROM pg_sequences WHERE schemaname = 'public'"
        assert (await connection.execute(text(sequences))).scalar_one() == 0
    await database.close()

    assert found == {login.value: tables for login, tables in EXPECTED.items()}
    # A new table must be thought about.
    assert set().union(*EXPECTED.values()) == set(Base.metadata.tables)
    assert set(EXPECTED[API]) == WORKFLOW | {"runs", "evidence"}


async def attempt(database: Database, statement: str) -> str:
    """'done', or why the database refused. Nothing stays."""
    async with database.engine.connect() as connection:
        try:
            await connection.execute(text(statement))
        except DBAPIError as error:
            return "denied" if "permission denied" in str(error) else str(error)
        return "done"


COPY = "INSERT INTO {0} SELECT * FROM {0}"
NEW_DECISION = (
    f"INSERT INTO action_decisions (action_id, run_id, approved, sha256, decided_by) "
    f"VALUES ('{ACTION_ID}', '{RUN_ID}', true, '{SHA}', 'x')"
)
NEW_EXECUTION = f"INSERT INTO action_executions (action_id, sha256) VALUES ('{ACTION_ID}', '{SHA}')"
FINISH = "UPDATE action_executions SET outcome = 'unknown', finished_at = now()"
BEAT = (
    "INSERT INTO executor_heartbeat VALUES (1, now()) "
    "ON CONFLICT (id) DO UPDATE SET last_seen = excluded.last_seen"
)
CLOSE = "UPDATE incidents SET status = 'resolved', last_event = last_event + 1 RETURNING last_event"
CLAIM = "SELECT id FROM run_jobs WHERE status = 'waiting' FOR UPDATE SKIP LOCKED"
TAKE = (
    "UPDATE run_jobs SET status = 'running', attempts = 1, run_id = gen_random_uuid(), "
    "lease_owner = 'w', lease_until = now()"
)
CANCEL = "UPDATE run_jobs SET cancel_requested_at = now()"
TEMPORARY = "CREATE TEMP TABLE mine (id int)"
TOKENS = "SELECT * FROM api_tokens"
ACTION_TABLES = ("action_proposals", "action_decisions", "action_executions")
MAY = {
    API: (CLOSE, CANCEL, TOKENS, "UPDATE incident_alerts SET ends_at = now()", "SELECT * FROM evidence"),
    WORKER: (CLOSE, CLAIM, TAKE, "SELECT * FROM action_decisions"),
    EXECUTOR: (CLOSE, FINISH, BEAT, "SELECT * FROM action_decisions", "SELECT * FROM action_proposals"),
    MCP: ("SELECT id FROM tool_calls",),
}
MAY_NOT = {
    API: (
        COPY.format("action_proposals"),
        NEW_EXECUTION,
        FINISH,
        TAKE,
        BEAT,
        "INSERT INTO api_tokens SELECT * FROM api_tokens",
        "UPDATE api_tokens SET role = 'responder'",
        "UPDATE incidents SET service = 'orders'",
        "UPDATE incidents SET closed_at = now()",
        "UPDATE runs SET report = NULL",
        "INSERT INTO incidents (id, service, status, last_event) VALUES (gen_random_uuid(), 'x', 'open', 9)",
        *(f"SELECT 1 FROM {table}" for table in ("llm_calls", "quota_reservations", "tool_calls")),
        # The time of a decision cannot be chosen, so an expired offer cannot be approved "earlier".
        COPY.format("action_decisions"),
    ),
    WORKER: (
        NEW_DECISION,
        NEW_EXECUTION,
        FINISH,
        CANCEL,
        TOKENS,
        BEAT,
        COPY.format("run_jobs"),
        COPY.format("api_tokens"),
        "UPDATE runs SET alert = '{}'",
        "SELECT * FROM tool_calls",
    ),
    EXECUTOR: (
        NEW_DECISION,
        COPY.format("action_proposals"),
        CANCEL,
        TAKE,
        TOKENS,
        COPY.format("api_tokens"),
        "UPDATE action_executions SET started_at = now()",
        "SELECT * FROM evidence",
        "SELECT * FROM runs",
    ),
    MCP: (
        "SELECT * FROM tool_calls",
        "UPDATE tool_calls SET tool = 'x'",
        *(f"SELECT 1 FROM {table}" for table in ("incidents", "runs", "api_tokens", *ACTION_TABLES)),
    ),
}


@pytest.mark.parametrize("login", DatabaseLogin)
async def test_each_login_can_do_its_work_and_nothing_else(
    migrated_database: str, login: DatabaseLogin
) -> None:
    owner = create_database(get_settings())
    async with owner.sessions.begin() as session:
        await add_rows(session)
    never = [
        f"{verb} {table}"
        for table in Base.metadata.tables
        for verb in ("DELETE FROM", "TRUNCATE", "DROP TABLE")
    ]
    changes = [f"UPDATE {table} SET sha256 = sha256" for table in ACTION_TABLES]

    async with database_as(login) as database:
        done = {statement: await attempt(database, statement) for statement in MAY[login]}
        refused = {
            statement: await attempt(database, statement)
            for statement in (*MAY_NOT[login], *never, *changes, "CREATE TABLE mine (id int)", TEMPORARY)
        }
    await owner.close()

    assert {statement: result for statement, result in done.items() if result != "done"} == {}
    owned = "must be owner"
    assert {s: r for s, r in refused.items() if r != "denied" and owned not in r} == {}


async def test_only_the_api_decides_and_only_the_executor_carries_out(migrated_database: str) -> None:
    owner = create_database(get_settings())
    async with owner.sessions.begin() as session:
        await add_rows(session, before=ActionDecisionRow)
    tables = Base.metadata.tables

    async with database_as(API) as api, api.sessions.begin() as session:
        await session.execute(insert(tables["action_decisions"]).values(**DECISION))
    async with database_as(EXECUTOR) as executor, executor.sessions.begin() as session:
        await session.execute(text(NEW_EXECUTION))
    async with owner.sessions() as session:
        started = await session.scalar(select(tables["action_executions"].c.action_id))
    await owner.close()

    assert started == ACTION_ID


async def test_no_login_can_freeze_an_incident_or_plant_an_event(migrated_database: str) -> None:
    owner = create_database(get_settings())
    async with owner.sessions.begin() as session:
        await add_rows(session)
    count = "UPDATE incidents SET last_event = "
    event = (
        "INSERT INTO incident_events (incident_id, number, kind, data) "
        f"VALUES ('{INCIDENT_ID}', {{}}, 'run_started', '{{{{\"kind\": \"run_started\"}}}}')"
    )

    async with database_as(EXECUTOR) as database:
        assert "grows by one" in await attempt(database, f"{count}2147483647")
        assert "grows by one" in await attempt(database, f"{count}3")
        assert "just counted" in await attempt(database, event.format(2))
        async with database.sessions.begin() as session:
            await session.execute(text(f"{count}last_event + 1"))
            await session.execute(text(event.format(2)))
    await owner.close()


async def test_a_process_starts_only_with_its_own_login(migrated_database: str) -> None:
    owner = create_database(get_settings())
    async with database_as(WORKER) as worker:
        await require_login(worker, WORKER)
        with pytest.raises(WrongDatabaseLoginError):
            await require_login(worker, API, allow_owner=True)

    with pytest.raises(WrongDatabaseLoginError, match="may not start"):
        await require_login(owner, WORKER, allow_owner=get_settings().dev_allow_database_owner)
    await require_login(owner, WORKER, allow_owner=True)
    await owner.close()
