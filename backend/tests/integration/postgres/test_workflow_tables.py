"""The database itself refuses workflow rows that make no sense, and keeps what has happened."""

# ruff: noqa: S608  the SQL is assembled from constants in this file

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.core.db import Base
from copilot.engine.actions.models import (
    ActionDecisionRow,
    ActionExecutionRow,
    ActionProposalRow,
    ExecutorHeartbeatRow,
)
from copilot.engine.agent.store.models import Run
from copilot.engine.incidents.models import (
    IncidentAlertRow,
    IncidentEventRow,
    IncidentRow,
    RunJobRow,
)
from copilot.features.access.models import ApiTokenRow
from tests.integration.postgres.workflow_rows import (
    ACTION_ID,
    ALERT,
    DECISION,
    ENDED,
    EVENT,
    FAR,
    HEARTBEAT,
    INCIDENT,
    JOB,
    OTHER_ID,
    PROPOSAL,
    ROWS,
    RUN,
    RUN_ID,
    RUNNING,
    SHA,
    SOON,
    THEN,
    TOKEN,
    Values,
    add_rows,
    session,
)

__all__ = ["session"]  # a fixture
pytestmark = pytest.mark.integration
VALID = dict(ROWS)
THIRD_ID = uuid4()


async def test_valid_rows_are_stored(session: AsyncSession) -> None:
    await add_rows(session)
    await session.commit()

    job = (await session.scalars(select(RunJobRow))).one()
    assert (job.status, job.attempts) == ("waiting", 0)


REFUSED: list[tuple[type[Base], Values]] = [
    (IncidentRow, {"service": "Gateway"}),
    (IncidentRow, {"status": "closed"}),
    (IncidentRow, {"closed_at": THEN}),
    (IncidentRow, {"status": "resolved"}),
    (IncidentRow, {"last_event": -1}),
    (IncidentAlertRow, {"fingerprint": "0123"}),
    (IncidentAlertRow, {"name": "two words"}),
    (IncidentAlertRow, {"symptom": ""}),
    (IncidentAlertRow, {"severity": "a\nb"}),
    (IncidentAlertRow, {"ends_at": THEN.replace(year=2025)}),
    (RunJobRow, {"trigger": "other"}),
    (RunJobRow, {"trigger": "request"}),
    (RunJobRow, {"requested_by": "someone"}),
    (RunJobRow, {"trigger": "request", "requested_by": "a b"}),
    (RunJobRow, {"expires_at": THEN}),
    (RunJobRow, {"status": "other"}),
    (RunJobRow, {"attempts": 1, "run_id": RUN_ID}),
    (RunJobRow, {"status": "running", "lease_owner": "w", "lease_until": FAR}),
    (RunJobRow, RUNNING | {"attempts": 3}),
    (RunJobRow, RUNNING | {"run_id": None}),
    (RunJobRow, RUNNING | {"lease_until": None, "lease_owner": None}),
    (RunJobRow, RUNNING | {"lease_owner": None}),
    (RunJobRow, RUNNING | {"lease_owner": ""}),
    (RunJobRow, RUNNING | {"finished_at": THEN}),
    (RunJobRow, ENDED | {"finished_at": None}),
    (RunJobRow, ENDED | {"attempts": 0, "run_id": None}),
    (RunJobRow, ENDED | {"end_code": "x"}),
    (RunJobRow, ENDED | {"status": "failed"}),
    (RunJobRow, ENDED | {"status": "failed", "end_code": "Free text!"}),
    (RunJobRow, {"status": "skipped", "finished_at": THEN}),
    (IncidentEventRow, {"kind": "other", "data": {"kind": "other"}}),
    (IncidentEventRow, {"kind": "run_started"}),
    (IncidentEventRow, {"data": {}}),
    (IncidentEventRow, {"data": []}),
    (ActionProposalRow, {"position": 0}),
    (ActionProposalRow, {"body": []}),
    (ActionProposalRow, {"body": {}}),
    (ActionProposalRow, {"body": {"action": {"type": "toxiproxy_disable"}}}),
    (ActionProposalRow, {"sha256": "x"}),
    (ActionProposalRow, {"expires_at": THEN}),
    (ActionProposalRow, {"expires_at": SOON + timedelta(minutes=2)}),
    (ActionDecisionRow, {"decided_by": "a b"}),
    (ActionExecutionRow, {"approved": False}),
    (ActionExecutionRow, {"outcome": "done", "finished_at": THEN}),
    (ActionExecutionRow, {"outcome": "succeeded"}),
    (ActionExecutionRow, {"finished_at": THEN}),
    (ActionExecutionRow, {"outcome": "succeeded", "finished_at": THEN, "image_id": "latest"}),
    (ActionExecutionRow, {"image_id": f"sha256:{SHA}"}),
    (ApiTokenRow, {"sha256": "x"}),
    (ApiTokenRow, {"name": "a b"}),
    (ApiTokenRow, {"role": "agent"}),
    (ApiTokenRow, {"expires_at": THEN}),
    (ExecutorHeartbeatRow, {"id": 2}),
]


async def refused(session: AsyncSession, table: type[Base], values: Values, reason: str) -> None:
    with pytest.raises(IntegrityError, match=reason):
        async with session.begin_nested():
            await session.execute(insert(table).values(**values))


async def test_rows_that_make_no_sense_are_refused(session: AsyncSession) -> None:
    # One database for all of them: making one takes seconds, and a refused row leaves nothing behind.
    for table, _ in ROWS:
        if table is IncidentEventRow:
            await session.execute(text("UPDATE incidents SET last_event = 1"))
        for _, change in (item for item in REFUSED if item[0] is table):
            await refused(session, table, VALID[table] | change, "violates check constraint")
        await session.execute(insert(table).values(**VALID[table]))


async def test_what_must_be_unique_is(session: AsyncSession) -> None:
    await add_rows(session)
    other_run = uuid4()
    await session.execute(insert(Run).values(**RUN | {"id": other_run}))
    unique = "violates unique constraint"

    await refused(session, IncidentRow, INCIDENT | {"id": uuid4()}, f"{unique} .*service_open")
    await refused(session, IncidentAlertRow, ALERT, unique)
    await refused(session, RunJobRow, JOB | {"id": uuid4()}, f"{unique} .*incident_id_active")
    await refused(session, IncidentEventRow, EVENT, unique)
    second = PROPOSAL | {"id": OTHER_ID, "position": 2}
    await refused(session, ActionProposalRow, second, f"{unique} .*recommended")
    await refused(session, ActionProposalRow, second | {"position": 1, "recommended": False}, unique)
    await session.execute(insert(ActionProposalRow).values(**second | {"recommended": False}))
    await refused(session, ActionDecisionRow, DECISION | {"approved": False}, unique)
    other = DECISION | {"action_id": OTHER_ID}
    await refused(session, ActionDecisionRow, other, f"{unique} .*approved")
    await session.execute(insert(ActionDecisionRow).values(**other | {"approved": False}))
    third = PROPOSAL | {"id": THIRD_ID, "position": 3, "recommended": False, "run_id": other_run}
    await session.execute(insert(ActionProposalRow).values(**third))
    await session.execute(
        insert(ActionDecisionRow).values(**DECISION | {"action_id": THIRD_ID, "run_id": other_run})
    )
    await refused(session, ActionExecutionRow, {"action_id": THIRD_ID, "sha256": SHA}, "one_at_a_time")
    await refused(session, ApiTokenRow, TOKEN | {"sha256": "1" * 64}, f"{unique} .*name_valid")
    await refused(session, ExecutorHeartbeatRow, HEARTBEAT, unique)


async def test_a_closed_incident_makes_room_for_the_next(session: AsyncSession) -> None:
    await add_rows(session, before=IncidentAlertRow)
    await session.execute(text("UPDATE incidents SET status = 'resolved'"))
    await session.execute(insert(IncidentRow).values(**INCIDENT | {"id": uuid4()}))

    closed = select(IncidentRow.closed_at).where(IncidentRow.status == "resolved")
    assert (await session.scalars(closed)).one() is not None


async def test_rows_need_what_they_refer_to(session: AsyncSession) -> None:
    await add_rows(session)
    missing = "violates foreign key"

    await refused(session, IncidentAlertRow, ALERT | {"starts_at": FAR, "incident_id": uuid4()}, missing)
    await session.execute(text("UPDATE run_jobs SET status = 'cancelled', finished_at = clock_timestamp()"))
    await refused(session, RunJobRow, JOB | {"id": uuid4(), "alert_starts_at": FAR}, missing)
    second = PROPOSAL | {"id": OTHER_ID, "position": 2, "recommended": False}
    await refused(session, ActionProposalRow, second | {"run_id": uuid4()}, missing)
    await session.execute(insert(ActionProposalRow).values(**second))
    # Another hash than the proposal's, or its run: neither can be decided nor carried out.
    rejection = DECISION | {"action_id": OTHER_ID, "approved": False}
    await refused(session, ActionDecisionRow, rejection | {"sha256": "1" * 64}, missing)
    await refused(session, ActionDecisionRow, rejection | {"run_id": uuid4()}, missing)
    refusal = {"action_id": OTHER_ID, "outcome": "refused_stale", "finished_at": THEN}
    await refused(session, ActionExecutionRow, refusal | {"sha256": SHA}, missing)
    await session.execute(insert(ActionDecisionRow).values(**rejection))
    # Even the right hash does not help: the decision was a rejection.
    await refused(session, ActionExecutionRow, refusal | {"sha256": SHA}, missing)


async def test_an_approval_with_another_hash_carries_nothing_out(session: AsyncSession) -> None:
    await add_rows(session, before=ActionExecutionRow)

    other = {"action_id": ACTION_ID, "sha256": "1" * 64}
    await refused(session, ActionExecutionRow, other, "violates foreign key")


FINISH = "outcome = 'succeeded', finished_at = clock_timestamp()"
HISTORY = ("incident_events", "action_proposals", "action_decisions", "action_executions")


async def blocked(session: AsyncSession, statement: str, reason: str) -> None:
    with pytest.raises(DBAPIError, match=reason):
        async with session.begin_nested():
            for part in statement.split("; "):
                await session.execute(text(part))


async def test_history_cannot_be_changed_or_removed(session: AsyncSession) -> None:
    await add_rows(session)

    for table in HISTORY:
        for statement in (
            f"DELETE FROM {table}",
            f"TRUNCATE {table} CASCADE",
            f"SET LOCAL session_replication_role = replica; DELETE FROM {table}",
            f"UPDATE {table} SET run_id = run_id"
            if table != "action_executions"
            else "UPDATE action_executions SET sha256 = sha256",
        ):
            await blocked(session, statement, "append-only")


async def test_an_outcome_is_filled_in_once(session: AsyncSession) -> None:
    await add_rows(session)

    await blocked(session, f"UPDATE action_executions SET {FINISH}, started_at = now()", "append-only")
    await session.execute(text(f"UPDATE action_executions SET {FINISH}"))
    for change in (FINISH, "outcome = NULL, finished_at = NULL", "outcome = 'failed'"):
        await blocked(session, f"UPDATE action_executions SET {change}", "append-only")


async def test_what_has_ended_stays_ended(session: AsyncSession) -> None:
    await add_rows(session)

    await blocked(session, "UPDATE incidents SET last_event = 0", "grows by one")
    await session.execute(text("UPDATE incidents SET status = 'resolved'"))
    for status in ("open", "not_confirmed"):
        await blocked(session, f"UPDATE incidents SET status = '{status}'", "stays closed")
    # The outcome of an action can come after the end.
    await session.execute(text("UPDATE incidents SET last_event = 2"))

    await session.execute(text("UPDATE run_jobs SET status = 'cancelled', finished_at = clock_timestamp()"))
    await blocked(session, "UPDATE run_jobs SET status = 'waiting', finished_at = NULL", "stays ended")
    await blocked(session, "UPDATE run_jobs SET cancel_requested_at = now()", "stays ended")

    ended = "UPDATE runs SET status = 'deferred', stop_code = 'x', finished_at = now()"
    await session.execute(text(ended))
    for change in (ended, "UPDATE runs SET report = NULL"):
        await blocked(session, change, "stays ended")


async def test_an_event_has_the_number_that_was_just_counted(session: AsyncSession) -> None:
    await add_rows(session, before=IncidentEventRow)
    await refused(session, IncidentEventRow, EVENT | {"number": 0}, "violates check constraint")
    await session.execute(text("UPDATE incidents SET last_event = 1"))
    await session.execute(insert(IncidentEventRow).values(**EVENT))

    for change in ({"number": 2}, {"number": 2**31 - 1}, {"incident_id": uuid4()}):
        with pytest.raises(DBAPIError, match="just counted"):
            async with session.begin_nested():
                await session.execute(insert(IncidentEventRow).values(**EVENT | change))
    await session.execute(text("UPDATE incidents SET last_event = last_event + 1"))
    await session.execute(insert(IncidentEventRow).values(**EVENT | {"number": 2}))
