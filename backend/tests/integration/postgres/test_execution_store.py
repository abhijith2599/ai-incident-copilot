"""What the executor may claim, with the rights of its login."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta

import pytest
from sqlalchemy import insert, select, text, update

from copilot.core.config import get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database, create_database, require_login, transaction
from copilot.core.errors import WrongDatabaseLoginError
from copilot.engine.actions import ActionType, Outcome, Proposal, ProposalContent, seal
from copilot.engine.actions.execution_store import PostgresExecutionStore
from copilot.engine.actions.models import ActionExecutionRow, ActionProposalRow, ExecutorHeartbeatRow
from copilot.engine.incidents import ActionEnded, ActionStarted, Recovery, RecoveryChecked
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.incidents.models import IncidentRow
from copilot.engine.telemetry.health import HealthState, RouteHealth
from copilot.executor.journal import PostgresJournal
from tests.integration.postgres.action_rows import (
    Offer,
    close_incident,
    events,
    outcomes,
    start_newer_run,
)
from tests.integration.postgres.logins import database_as
from tests.unit.engine.actions.parts import GOOD, action
from tests.unit.executor.fakes import NEW_IMAGE, NOW

pytestmark = pytest.mark.integration
OFFER = Offer()
Change = Callable[[Database, Proposal], Awaitable[None]]


@pytest.fixture
async def owner(migrated_database: str) -> AsyncIterator[Database]:
    database = create_database(get_settings())
    yield database
    await database.close()


@pytest.fixture
async def executor(migrated_database: str) -> AsyncIterator[Database]:
    async with database_as(DatabaseLogin.EXECUTOR) as database:
        yield database


@pytest.fixture
def journal(executor: Database) -> PostgresJournal:
    return PostgresJournal(executor.sessions, PostgresEventLog)


async def test_an_action_goes_from_the_approval_to_its_outcome(
    owner: Database, journal: PostgresJournal
) -> None:
    stored = await OFFER.store(owner)

    assert await journal.next_approved() == stored
    assert await journal.claim(stored)
    assert await journal.next_approved() is None
    assert await outcomes(owner) == {stored.id: None}
    await journal.finish(stored, Outcome.SUCCEEDED, NEW_IMAGE)

    assert await outcomes(owner) == {stored.id: "succeeded"}
    assert await events(owner, stored.incident_id) == [
        ActionStarted(action_id=stored.id, action=ActionType.ROLLBACK_SERVICE),
        ActionEnded(action_id=stored.id, outcome=Outcome.SUCCEEDED),
    ]
    async with transaction(owner.sessions) as session:
        assert await session.scalar(select(ActionExecutionRow.image_id)) == NEW_IMAGE


async def _nothing(_: Database, __: Proposal) -> None:
    return None


async def _close(owner: Database, stored: Proposal) -> None:
    await close_incident(owner, stored.incident_id)


async def _run_again(owner: Database, stored: Proposal) -> None:
    await start_newer_run(owner, stored.incident_id)


@pytest.mark.parametrize(
    ("offer", "change"),
    [
        pytest.param(OFFER.but(decision=None), _nothing, id="not decided"),
        pytest.param(OFFER.but(decision=False), _nothing, id="rejected"),
        pytest.param(OFFER.but(age=timedelta(minutes=16)), _nothing, id="expired"),
        pytest.param(OFFER.but(kind=ActionType.NO_ACTION), _nothing, id="no action"),
        pytest.param(OFFER, _close, id="incident over"),
        pytest.param(OFFER, _run_again, id="newer run"),
    ],
)
async def test_nothing_else_can_be_claimed_or_refused(
    owner: Database, journal: PostgresJournal, offer: Offer, change: Change
) -> None:
    stored = await offer.store(owner)
    await change(owner, stored)

    assert await journal.next_approved() is None
    assert not await journal.claim(stored)
    assert not await journal.refuse(stored, Outcome.REFUSED_STALE)
    assert (await outcomes(owner), await events(owner, stored.incident_id)) == ({}, [])


async def test_a_changed_proposal_cannot_be_claimed(owner: Database, journal: PostgresJournal) -> None:
    stored = await OFFER.store(owner)
    changed = stored.model_copy(update={"action": action(to_commit="c" * 40)})

    sealed_again = seal(ProposalContent.model_validate(changed.model_dump(exclude={"sha256"})))

    assert not await journal.claim(changed)
    assert not await journal.claim(sealed_again)
    assert not await journal.claim(changed.model_copy(update={"sha256": "0" * 64}))
    assert await journal.claim(stored)


async def test_a_proposal_that_was_altered_in_the_database_is_left_out(
    owner: Database, journal: PostgresJournal
) -> None:
    altered = await OFFER.store(owner)
    honest = await OFFER.but(service="orders").store(owner)
    async with transaction(owner.sessions) as session:
        # Only the owner of the tables can do this.
        await session.execute(text("ALTER TABLE action_proposals DISABLE TRIGGER action_proposals_update"))
        body = text(f"jsonb_set(body, '{{action,to_commit}}', '\"{GOOD[:-1]}c\"')")
        await session.execute(
            update(ActionProposalRow).where(ActionProposalRow.id == altered.id).values(body=body)
        )

    assert await journal.next_approved() == honest


async def test_of_two_executors_one_gets_the_action(owner: Database, journal: PostgresJournal) -> None:
    stored = await OFFER.store(owner)

    claims = await asyncio.gather(*(journal.claim(stored) for _ in range(5)))

    assert sorted(claims) == [False] * 4 + [True]
    assert len(await events(owner, stored.incident_id)) == 1


async def test_one_action_at_a_time_in_the_whole_shop(owner: Database, journal: PostgresJournal) -> None:
    first = await OFFER.store(owner)
    second = await OFFER.but(service="orders").store(owner)
    assert await journal.claim(first)

    assert not await journal.claim(second)
    assert not await journal.refuse(second, Outcome.REFUSED_STALE)
    await journal.finish(first, Outcome.FAILED, None)
    assert await journal.claim(second)


async def test_two_actions_at_the_same_moment_are_one(owner: Database, journal: PostgresJournal) -> None:
    offers = [await OFFER.but(service=name).store(owner) for name in ("gateway", "orders")]

    assert sorted(await asyncio.gather(*(journal.claim(offer) for offer in offers))) == [False, True]


@pytest.mark.parametrize("change", ["closed", "newer run"])
async def test_a_claim_sees_what_happened_while_it_waited(
    owner: Database, journal: PostgresJournal, change: str
) -> None:
    stored = await OFFER.store(owner)
    async with transaction(owner.sessions) as session:
        locked = select(IncidentRow.id).where(IncidentRow.id == stored.incident_id)
        await session.execute(locked.with_for_update(key_share=True))
        claim = asyncio.create_task(journal.claim(stored))
        await asyncio.sleep(0.5)
        assert not claim.done()
        if change == "closed":
            await session.execute(update(IncidentRow).values(status="resolved"))
        else:
            await start_newer_run(owner, stored.incident_id)  # commits before the lock is given back

    assert not await claim


async def test_a_refusal_is_stored_with_its_reason_and_is_final(
    owner: Database, journal: PostgresJournal, executor: Database
) -> None:
    stored = await OFFER.store(owner)
    async with transaction(executor.sessions) as session:
        with pytest.raises(ValueError, match="refusal"):
            await PostgresExecutionStore(session).refuse_execution(stored, Outcome.SUCCEEDED)

    assert await journal.refuse(stored, Outcome.REFUSED_RECOVERED)

    assert await outcomes(owner) == {stored.id: "refused_recovered"}
    assert await events(owner, stored.incident_id) == [
        ActionEnded(action_id=stored.id, outcome=Outcome.REFUSED_RECOVERED)
    ]
    assert not await journal.claim(stored)
    with pytest.raises(ValueError, match="without an outcome"):
        await journal.finish(stored, Outcome.SUCCEEDED, None)


async def test_an_interrupted_action_is_unknown_and_blocks_nothing(
    owner: Database, journal: PostgresJournal
) -> None:
    lost = await OFFER.store(owner)
    waiting = await OFFER.but(service="orders").store(owner)
    assert await journal.interrupted_for() is None
    assert await journal.claim(lost)

    age = await journal.interrupted_for()
    assert age is not None
    assert timedelta() < age < timedelta(minutes=1)
    assert await journal.close_interrupted() == 1
    assert await journal.close_interrupted() == 0

    assert await outcomes(owner) == {lost.id: "unknown"}
    assert (await events(owner, lost.incident_id))[-1] == ActionEnded(
        action_id=lost.id, outcome=Outcome.UNKNOWN
    )
    assert await journal.next_approved() == waiting
    assert await journal.claim(waiting)


async def test_a_recovery_is_asked_for_once_and_only_after_an_action(
    owner: Database, journal: PostgresJournal
) -> None:
    first = await OFFER.store(owner)
    second = await OFFER.but(service="orders").store(owner)
    refused = await OFFER.but(service="payments").store(owner)
    failed = await OFFER.but(service="inventory").store(owner)
    assert await journal.claim(first)
    assert await journal.unchecked() == []
    await journal.finish(first, Outcome.SUCCEEDED, None)
    await journal.refuse(refused, Outcome.REFUSED_STALE)
    (done,) = await journal.unchecked()
    assert (done.action_id, done.incident_id, done.run_id) == (first.id, first.incident_id, first.run_id)
    assert done.next_started_at is None  # a refusal changed nothing
    assert await journal.claim(second)

    (done,) = await journal.unchecked()
    assert done.next_started_at is not None
    assert done.next_started_at > done.finished_at
    await journal.finish(second, Outcome.SUCCEEDED, None)
    assert await journal.claim(failed)
    await journal.finish(failed, Outcome.FAILED, None)
    health = RouteHealth(state=HealthState.UNCLEAR, since=NOW, until=NOW)
    await journal.record_recovery(done, Recovery.UNCLEAR, health)

    assert [item.action_id for item in await journal.unchecked()] == [second.id]
    assert (await events(owner, first.incident_id))[-1] == RecoveryChecked(
        action_id=first.id, recovery=Recovery.UNCLEAR, health=health
    )


async def test_the_heartbeat_is_one_row_that_moves(owner: Database, journal: PostgresJournal) -> None:
    async def seen() -> list[object]:
        async with transaction(owner.sessions) as session:
            return list(await session.scalars(select(ExecutorHeartbeatRow.last_seen)))

    await journal.beat()
    (first,) = await seen()
    await journal.beat()
    (second,) = await seen()

    assert str(second) > str(first)


async def test_only_the_login_of_the_executor_is_accepted(owner: Database, executor: Database) -> None:
    await require_login(executor, DatabaseLogin.EXECUTOR)
    async with database_as(DatabaseLogin.WORKER) as worker:
        for other in (owner, worker):
            with pytest.raises(WrongDatabaseLoginError):
                await require_login(other, DatabaseLogin.EXECUTOR)


async def test_the_executor_cannot_approve(owner: Database, executor: Database) -> None:
    stored = await OFFER.but(decision=None).store(owner)

    with pytest.raises(Exception, match="permission denied"):
        async with transaction(executor.sessions) as session:
            await session.execute(
                text(
                    "INSERT INTO action_decisions (action_id, run_id, approved, sha256, decided_by) "
                    "VALUES (:id, :run, true, :sha, 'me')"
                ),
                {"id": stored.id, "run": stored.run_id, "sha": stored.sha256},
            )
    with pytest.raises(Exception, match=r"violates foreign key"):
        async with transaction(executor.sessions) as session:
            await session.execute(
                insert(ActionExecutionRow).values(action_id=stored.id, sha256=stored.sha256)
            )
