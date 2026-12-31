"""The executor when it is killed or stopped, or loses the database, in the middle of an action."""

import asyncio
import signal
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from shop_control.processes import NEW_GROUP
from sqlalchemy.engine import make_url

from copilot.core.config import get_settings
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database, create_database
from copilot.engine.actions import ActionType, Outcome, Proposal
from copilot.engine.incidents import ActionEnded, ActionStarted
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.telemetry.health import HealthState
from copilot.executor.journal import PostgresJournal
from copilot.executor.wiring import Parts
from tests.integration.postgres.action_rows import Offer, events, outcomes
from tests.integration.postgres.logins import database_as
from tests.integration.postgres.tcp_proxy import FreezingProxy
from tests.unit.executor.fakes import NOW, FakeShop, always, state_after, state_before

pytestmark = pytest.mark.integration
OFFER = Offer()
BACKEND = Path(__file__).resolve().parents[3]
OUTLIVES_THE_RESTART = 15
Child = subprocess.Popen[bytes]
if sys.platform == "win32":
    STOP = signal.CTRL_BREAK_EVENT  # Ctrl+C cannot be sent to a single process
else:
    STOP = signal.SIGINT


@pytest.fixture
async def owner(migrated_database: str) -> AsyncIterator[Database]:
    database = create_database(get_settings())
    yield database
    await database.close()


@contextmanager
def executor(folder: Path, seconds: int) -> Iterator[Child]:
    command = [sys.executable, "-m", "tests.integration.postgres.executor_child", str(folder), str(seconds)]
    child = subprocess.Popen(command, cwd=BACKEND, creationflags=NEW_GROUP)  # noqa: S603  # our own module
    try:
        yield child
    finally:
        child.kill()
        child.wait(timeout=10)


def lines(folder: Path) -> list[str]:
    path = folder / "journal"
    return path.read_text(encoding="utf-8").split() if path.exists() else []


async def until(reached: Callable[[], bool]) -> None:
    async with asyncio.timeout(40):
        while not reached():  # noqa: ASYNC110  # another process changes it
            await asyncio.sleep(0.05)


async def until_ended(owner: Database, stored: Proposal) -> None:
    async with asyncio.timeout(40):
        while (await outcomes(owner)).get(stored.id) is None:  # noqa: ASYNC110  # as above
            await asyncio.sleep(0.1)


async def test_a_killed_executor_leaves_an_unknown_action_that_is_never_repeated(
    owner: Database, tmp_path: Path
) -> None:
    lost = await OFFER.store(owner)
    with executor(tmp_path, OUTLIVES_THE_RESTART) as child:
        await until(lambda: lines(tmp_path) == ["begun"])
        child.kill()
    assert await outcomes(owner) == {lost.id: None}
    waiting = await OFFER.but(service="orders").store(owner)

    with executor(tmp_path, 0):
        await until_ended(owner, waiting)

    assert await outcomes(owner) == {lost.id: "unknown", waiting.id: "succeeded"}
    # The old command ended before the next action began, and there was one command per action.
    assert lines(tmp_path) == ["begun", "ended"] * 2
    assert await events(owner, lost.incident_id) == [
        ActionStarted(action_id=lost.id, action=ActionType.ROLLBACK_SERVICE),
        ActionEnded(action_id=lost.id, outcome=Outcome.UNKNOWN),
    ]


async def test_two_executors_carry_out_one_approval_once(owner: Database, tmp_path: Path) -> None:
    with executor(tmp_path, 3) as first, executor(tmp_path, 3) as second:
        await asyncio.sleep(3)  # both are looking for work
        stored = await OFFER.store(owner)
        await until_ended(owner, stored)
        await asyncio.sleep(3)
        assert (first.poll(), second.poll()) == (None, None)

    assert await outcomes(owner) == {stored.id: "succeeded"}
    assert lines(tmp_path) == ["begun", "ended"]


async def test_a_stop_in_the_middle_of_an_action_waits_for_its_outcome(
    owner: Database, tmp_path: Path
) -> None:
    stored = await OFFER.store(owner)
    with executor(tmp_path, 3) as child:
        await until(lambda: lines(tmp_path) == ["begun"])
        for _ in range(2):  # an impatient person
            child.send_signal(STOP)
        assert await asyncio.to_thread(child.wait, 20) == 0

    assert await outcomes(owner) == {stored.id: "succeeded"}


@pytest.mark.parametrize("moment", ["before", "while"])
async def test_a_database_lost_around_an_action_never_leads_to_a_second_one(
    owner: Database, moment: str
) -> None:
    stored = await OFFER.store(owner)
    shop = FakeShop(state_before(stored), state_after(stored))
    url = make_url(str(get_settings().database_url))
    async with FreezingProxy(url.host or "127.0.0.1", url.port or 5432) as proxy:

        def freeze(*_: object) -> HealthState:
            """The shop is looked at just before the claim."""
            if not frozen and moment == "before":
                frozen.append(moment)
                _freeze_for_a_while(proxy)
            return HealthState.UNHEALTHY

        frozen: list[str] = []
        gateway = always(HealthState.UNHEALTHY)
        gateway.look_at = freeze
        if moment == "while":
            shop.while_acting = lambda: _freeze_for_a_while(proxy)
        through = url.set(host="127.0.0.1", port=proxy.port).render_as_string(hide_password=False)
        settings = get_settings().model_copy(update={"database_url": through})
        async with database_as(DatabaseLogin.EXECUTOR, settings, timeout_s=1) as database:
            journal = PostgresJournal(database.sessions, PostgresEventLog)
            stop = asyncio.Event()
            running = asyncio.create_task(
                Parts(journal, shop, gateway.at, _no_alert, lambda: NOW).executor().run(stop)
            )
            await until_ended(owner, stored)
            stop.set()
            await running

    # Before: it was not claimed, so it is done later. While: nobody knows, so a person decides again.
    assert await outcomes(owner) == {stored.id: "succeeded" if moment == "before" else "unknown"}
    assert len(shop.applied) == 1
    assert len(await events(owner, stored.incident_id)) == 2


def _freeze_for_a_while(proxy: FreezingProxy) -> None:
    proxy.freeze()
    asyncio.get_running_loop().call_later(3, proxy.thaw)


async def _no_alert() -> bool | None:
    return None
