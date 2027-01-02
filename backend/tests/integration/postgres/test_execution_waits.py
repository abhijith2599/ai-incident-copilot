"""A claim that had to wait for somebody else judges by what is true after the wait."""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from copilot.core.config import get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database, create_database, transaction
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.incidents.models import IncidentRow
from copilot.executor.journal import PostgresJournal
from tests.integration.postgres.action_rows import Offer, start_newer_run
from tests.integration.postgres.logins import database_as

pytestmark = pytest.mark.integration
OFFER = Offer()


@pytest.fixture
async def owner(migrated_database: str) -> AsyncIterator[Database]:
    database = create_database(get_settings())
    yield database
    await database.close()


@pytest.fixture
async def journal(migrated_database: str) -> AsyncIterator[PostgresJournal]:
    async with database_as(DatabaseLogin.EXECUTOR) as database:
        yield PostgresJournal(database.sessions, PostgresEventLog)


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


async def test_an_approval_that_runs_out_while_the_claim_waits_is_worth_nothing(
    owner: Database, journal: PostgresJournal
) -> None:
    stored = await OFFER.but(age=timedelta(minutes=15) - timedelta(seconds=3)).store(owner)
    async with transaction(owner.sessions) as session:
        locked = select(IncidentRow.id).where(IncidentRow.id == stored.incident_id)
        await session.execute(locked.with_for_update(key_share=True))
        assert await journal.next_approved() == stored
        claim = asyncio.create_task(journal.claim(stored))
        await asyncio.sleep(4)

    assert not await claim
