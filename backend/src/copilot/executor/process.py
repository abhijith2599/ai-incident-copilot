"""The loop of the executor, with its heartbeat and the watch over the recovery beside it."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import timedelta
from typing import Final

from copilot.core.errors import AppError, DatabaseLostError
from copilot.core.logging import get_logger
from copilot.engine.actions import HEARTBEAT_EVERY
from copilot.executor.errors import HealthUnknownError, ShopBusyError, ShopNotReadyError
from copilot.executor.journal import Journal
from copilot.executor.recovery import RecoveryWatch
from copilot.executor.runner import ActionRunner, LockedShop

POLL: Final = timedelta(seconds=2)
WATCH_EVERY: Final = timedelta(seconds=5)
# When an executor is killed, its Docker command goes on: compose waits up to 90 s for a healthy container,
# after stopping the old one and reading its files. Until then the shop may still change.
ORPHAN_LIFETIME: Final = timedelta(seconds=180)
log = get_logger(__name__)


class Executor:
    """Carries out approved actions until it is told to stop."""

    def __init__(
        self, journal: Journal, shop: LockedShop, runner: ActionRunner, watch: RecoveryWatch
    ) -> None:
        """`runner` and `watch` use the same journal and shop."""
        self._journal = journal
        self._shop = shop
        self._runner = runner
        self._watch = watch
        self._is_first_time = True
        self._must_close = True
        self._waiting_for: str | None = None

    async def run(self, stop: asyncio.Event) -> None:
        """Work until `stop` is set. An action that has begun is finished, and its outcome stored, first."""
        beside = [
            asyncio.create_task(_repeat(self._journal.beat, HEARTBEAT_EVERY)),
            asyncio.create_task(_repeat(self._watch.step, WATCH_EVERY)),
        ]
        for task in beside:  # they end only by a mistake of ours; without them it must not go on
            task.add_done_callback(lambda _: stop.set())
        try:
            while not stop.is_set():
                await self._step(stop)
                await _pause(stop, POLL)
        finally:
            for task in beside:
                task.cancel()
            ended = await asyncio.gather(*beside, return_exceptions=True)
        for error in ended:
            if isinstance(error, Exception):
                raise error

    async def _step(self, stop: asyncio.Event) -> None:
        try:
            if self._must_close:
                await self._close_interrupted(stop)
            else:
                await self._runner.step(stop)
        except DatabaseLostError as error:
            # An action may be claimed without an outcome now. It would block every later one.
            self._must_close = True
            self._wait_because(error)
        except (ShopBusyError, ShopNotReadyError, HealthUnknownError) as error:
            self._wait_because(error)
        else:
            self._waiting_for = None

    async def _close_interrupted(self, stop: asyncio.Event) -> None:
        with self._shop.lock():
            if self._is_first_time:
                age = await self._journal.interrupted_for()
                if age is not None and age < ORPHAN_LIFETIME:
                    log.warning("waiting_for_an_old_command")
                    await _pause(stop, ORPHAN_LIFETIME - age)
                    if stop.is_set():
                        return
            await self._journal.close_interrupted()
        self._is_first_time = self._must_close = False

    def _wait_because(self, error: AppError) -> None:
        if error.code != self._waiting_for:  # once, not every two seconds
            log.warning("executor_waits", reason=error.code)
        self._waiting_for = error.code


async def _repeat(work: Callable[[], Awaitable[None]], every: timedelta) -> None:
    while True:
        with suppress(DatabaseLostError):  # logged where it was raised
            await work()
        await asyncio.sleep(every.total_seconds())


async def _pause(stop: asyncio.Event, time: timedelta) -> None:
    with suppress(TimeoutError):
        async with asyncio.timeout(time.total_seconds()):
            await stop.wait()
