"""The loop around the actions: heartbeat, stop and lost databases."""

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from copilot.core.errors import DatabaseLostError
from copilot.engine.actions import Outcome
from copilot.engine.telemetry.health import HealthState
from copilot.executor import process
from copilot.executor.process import Executor
from copilot.executor.recovery import RecoveryWatch
from copilot.executor.runner import ActionRunner
from tests.unit.executor.fakes import (
    NOW,
    FakeJournal,
    FakeShop,
    always,
    proposal,
    state_after,
    state_before,
)

FAST = timedelta(milliseconds=10)


async def no_alert() -> bool | None:
    return None


class Running:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(process, "POLL", FAST)
        monkeypatch.setattr(process, "HEARTBEAT_EVERY", FAST)
        monkeypatch.setattr(process, "WATCH_EVERY", FAST)
        wanted = proposal()
        self.wanted = wanted
        self.journal = FakeJournal(wanted)
        self.shop = FakeShop(state_before(wanted), state_after(wanted))
        self.stop = asyncio.Event()
        gateway = always(HealthState.UNHEALTHY)
        self.executor = Executor(
            self.journal,
            self.shop,
            ActionRunner(self.journal, self.shop, gateway.at, lambda: NOW),
            RecoveryWatch(self.journal, gateway.at, lambda: NOW, no_alert),
        )

    async def until(self, reached: Any) -> None:
        """Run until `reached()` is true, then stop."""
        task = asyncio.create_task(self.executor.run(self.stop))
        async with asyncio.timeout(5):
            while not reached() and not task.done():  # noqa: ASYNC110  # any state may be waited for
                await asyncio.sleep(0.005)
            self.stop.set()
            await task


@pytest.fixture
def running(monkeypatch: pytest.MonkeyPatch) -> Running:
    return Running(monkeypatch)


async def test_interrupted_actions_are_closed_before_anything_else(running: Running) -> None:
    order: list[int] = []
    running.shop.while_acting = lambda: order.append(running.journal.closed)

    await running.until(lambda: running.journal.outcomes)

    assert order == [1]
    assert running.journal.closed == 1


async def test_it_says_that_it_is_there_also_while_it_acts(running: Running) -> None:
    async def act_slowly() -> None:
        before = running.journal.beats
        while running.journal.beats < before + 3:  # noqa: ASYNC110  # a counter, no event
            await asyncio.sleep(0.005)

    running.shop.while_acting = act_slowly

    await running.until(lambda: running.journal.outcomes)

    assert running.journal.outcomes[0][0] is Outcome.SUCCEEDED


async def test_a_stop_waits_for_the_end_of_an_action(running: Running) -> None:
    async def stopped_meanwhile() -> None:
        running.stop.set()
        await asyncio.sleep(0.05)

    running.shop.while_acting = stopped_meanwhile

    await running.until(lambda: False)

    assert running.journal.outcomes[0][0] is Outcome.SUCCEEDED


@pytest.mark.parametrize("moment", ["next_approved", "claim", "finish"])
async def test_after_a_lost_database_interrupted_actions_are_closed(running: Running, moment: str) -> None:
    running.journal.fails[moment] = DatabaseLostError()

    await running.until(lambda: running.journal.closed == 2)

    assert running.journal.closed == 2
    assert len(running.shop.applied) <= 1


async def test_a_database_that_stays_away_is_no_reason_to_end(running: Running) -> None:
    running.journal.fails["close_interrupted"] = DatabaseLostError()

    await running.until(lambda: running.journal.outcomes)

    assert running.journal.outcomes


async def test_nothing_is_closed_while_somebody_else_changes_the_shop(
    running: Running,
) -> None:
    running.shop.is_busy = True

    with capture_logs() as logs:
        await running.until(lambda: running.journal.beats > 5)

    assert (running.journal.closed, running.shop.applied) == (0, [])
    assert [entry["event"] for entry in logs] == ["executor_waits"]


async def test_the_command_of_a_killed_executor_gets_time_to_end(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process, "ORPHAN_LIFETIME", timedelta(seconds=0.3))
    running.journal.age = timedelta(seconds=0.1)
    waited: list[bool] = []

    async def interrupted_for() -> timedelta | None:
        asyncio.get_running_loop().call_later(
            0.1, lambda: waited.append(running.shop.is_locked and not running.journal.closed)
        )
        return running.journal.age

    monkeypatch.setattr(running.journal, "interrupted_for", interrupted_for)

    await running.until(lambda: running.journal.outcomes)

    assert waited == [True]  # nobody else could change the shop meanwhile
    assert running.journal.closed == 1


async def test_a_mistake_in_the_heartbeat_ends_the_executor(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken() -> None:
        raise ValueError("bug")

    monkeypatch.setattr(running.journal, "beat", broken)

    with pytest.raises(ValueError, match="bug"):
        await running.until(lambda: False)
