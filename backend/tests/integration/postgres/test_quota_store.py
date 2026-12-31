"""The limits, counted on a real database, also by two processes at once."""

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text

from copilot.core.config import BACKEND_ROOT, get_settings
from copilot.core.db import Database, create_database
from copilot.engine.llm_gateway.contracts import DayExhausted, Reservation, RetryAt
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.llm_gateway.quota import PostgresQuotaStore
from copilot.engine.llm_gateway.registry import Provider
from tests.integration.postgres.quota_rows import add_call, counted_calls, quota

pytestmark = pytest.mark.integration
LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('quota:main:nim:model-a', 0))"
# pg_locks shows the locks of every database on the server, and a worker of pg_search holds one in each.
OUR_LOCKS = (
    "SELECT count(*) FROM pg_locks JOIN pg_stat_activity USING (pid) "
    "WHERE datname = current_database() AND backend_type = 'client backend' "
    "AND locktype = 'advisory' AND granted = :granted"
)


@pytest.fixture
async def database(migrated_database: str) -> AsyncIterator[Database]:
    database = create_database(get_settings())
    yield database
    await database.close()


@pytest.fixture
def store(database: Database) -> PostgresQuotaStore:
    return PostgresQuotaStore(database.sessions)


async def locks(database: Database, *, granted: bool) -> int:
    async with database.sessions() as session:
        return int((await session.execute(text(OUR_LOCKS), {"granted": granted})).scalar_one())


async def wait_until_two_wait(database: Database) -> None:
    for _ in range(600):
        if await locks(database, granted=False) == 2:
            return
        await asyncio.sleep(0.05)
    pytest.fail("the two processes never met at the lock")


@asynccontextmanager
async def other_process(requests_per_day: int) -> AsyncIterator[asyncio.subprocess.Process]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "tests.integration.postgres.reserve_once",
        str(requests_per_day),
        cwd=BACKEND_ROOT,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()


async def outcome_of(process: asyncio.subprocess.Process) -> str:
    assert process.stdout is not None
    return (await asyncio.wait_for(process.stdout.readline(), 60)).decode().strip()


async def test_two_processes_and_one_place_left(database: Database) -> None:
    async with other_process(1) as first, other_process(1) as second:
        # Both wait at the lock before either may count, so they really meet.
        async with database.engine.connect() as gate:
            await gate.execute(text(LOCK))
            await wait_until_two_wait(database)
            await gate.rollback()
        outcomes = await asyncio.gather(outcome_of(first), outcome_of(second))

    assert sorted(outcomes) == ["DayExhausted", "Reservation"]
    assert await counted_calls(database) == 1


async def test_a_process_killed_after_reserving_stays_counted(
    database: Database, store: PostgresQuotaStore
) -> None:
    async with other_process(1) as process:
        assert await outcome_of(process) == "Reservation"
        process.kill()
        await process.wait()

    assert isinstance(await store.reserve(quota(rpd=1), 10), DayExhausted)


async def test_requests_per_minute(database: Database, store: PostgresQuotaStore) -> None:
    await add_call(database, age_s=61)
    await add_call(database, age_s=40)
    assert isinstance(await store.reserve(quota(rpm=2), 10), Reservation)

    refused = await store.reserve(quota(rpm=2), 10)

    assert isinstance(refused, RetryAt)
    assert 15 < refused.wait_s <= 20
    assert await locks(database, granted=True) == 0


async def test_tokens_per_minute_wait_for_enough_old_calls(
    database: Database, store: PostgresQuotaStore
) -> None:
    for age_s, tokens in ((50, 100), (30, 500), (10, 300)):
        await add_call(database, age_s=age_s, tokens=tokens)

    refused = await store.reserve(quota(tpm=1000), 400)

    assert isinstance(refused, RetryAt)
    assert 25 < refused.wait_s <= 30
    assert isinstance(await store.reserve(quota(tpm=1000), 100), Reservation)


async def test_tokens_per_day(store: PostgresQuotaStore) -> None:
    limits = quota(tpd=100)
    assert isinstance(await store.reserve(limits, 60), Reservation)

    assert isinstance(await store.reserve(limits, 41), DayExhausted)
    assert isinstance(await store.reserve(limits, 40), Reservation)


async def test_yesterdays_calls_do_not_count(database: Database, store: PostgresQuotaStore) -> None:
    await add_call(database, age_s=25 * 3600)

    assert isinstance(await store.reserve(quota(rpd=1), 10), Reservation)
    assert isinstance(await store.reserve(quota(rpd=1), 10), DayExhausted)


async def test_a_rolling_day_frees_room_call_by_call(database: Database, store: PostgresQuotaStore) -> None:
    groq = quota(provider=Provider.GROQ, rpd=2, tpd=100)
    for hours, tokens in ((25, 90), (23, 60), (1, 10)):
        await add_call(database, age_s=hours * 3600, tokens=tokens, provider=Provider.GROQ)

    refused = await store.reserve(groq, 40)

    assert isinstance(refused, DayExhausted)
    assert timedelta(minutes=59) < refused.until - datetime.now(UTC) < timedelta(minutes=61)
    roomy = quota(provider=Provider.GROQ, rpd=3, tpd=100)
    assert isinstance(await store.reserve(roomy, 30), Reservation)


async def test_settled_tokens_replace_the_estimate(store: PostgresQuotaStore) -> None:
    limits = quota(tpm=100)
    place = await store.reserve(limits, 90)
    assert isinstance(place, Reservation)
    assert isinstance(await store.reserve(limits, 50), RetryAt)

    await store.settle(place.id, 30)

    assert isinstance(await store.reserve(limits, 50), Reservation)
    with pytest.raises(ValueError, match="no open reservation"):
        await store.settle(place.id, 1)
    with pytest.raises(ValueError, match="no open reservation"):
        await store.settle(uuid4(), 1)


async def test_other_models_and_accounts_have_their_own_limits(store: PostgresQuotaStore) -> None:
    await store.reserve(quota(rpd=1), 10)
    other_account = quota(rpd=1).model_copy(update={"account": "groq-second"})

    assert isinstance(await store.reserve(quota("model-b", rpd=1), 10), Reservation)
    assert isinstance(await store.reserve(other_account, 10), Reservation)


async def test_a_short_block_and_a_later_one_that_stays(store: PostgresQuotaStore) -> None:
    await store.block(quota(), wait_s=300)
    await store.block(quota(), wait_s=5)

    refused = await store.reserve(quota(), 10)

    assert isinstance(refused, RetryAt)
    assert 290 < refused.wait_s <= 300


async def test_a_block_ends(store: PostgresQuotaStore) -> None:
    await store.block(quota(), wait_s=0)

    assert isinstance(await store.reserve(quota(), 10), Reservation)


async def test_a_day_block_lasts_until_the_reset(store: PostgresQuotaStore) -> None:
    await store.block(quota(), wait_s=300)
    await store.block(quota(), wait_s=None)

    refused = await store.reserve(quota(), 10)

    assert isinstance(refused, DayExhausted)
    assert (refused.until.hour, refused.until.minute) == (0, 0)
    assert timedelta(0) < refused.until - datetime.now(UTC) <= timedelta(days=1, minutes=1)
    assert isinstance(await store.reserve(quota("model-b"), 10), Reservation)


@pytest.mark.parametrize(
    ("limits", "tokens", "reason"),
    [
        ({"rpm": None}, 10, DeferReason.LIMITS_UNKNOWN),
        ({"rpd": None}, 10, DeferReason.LIMITS_UNKNOWN),
        ({"tpm": 100}, 101, DeferReason.REQUEST_TOO_LARGE),
        ({"tpd": 100}, 101, DeferReason.REQUEST_TOO_LARGE),
    ],
)
async def test_calls_that_can_never_be_counted_or_fit(
    database: Database,
    store: PostgresQuotaStore,
    limits: dict[str, Any],
    tokens: int,
    reason: DeferReason,
) -> None:
    with pytest.raises(LlmDeferredError) as caught:
        await store.reserve(quota(**limits), tokens)

    assert caught.value.reason is reason
    assert await counted_calls(database) == 0
