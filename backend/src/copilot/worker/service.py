"""The two loops of the worker: take jobs, and look whether open incidents are over."""

import asyncio
from collections.abc import Callable
from contextlib import suppress

from copilot.core.errors import DatabaseLostError
from copilot.worker.closing import IncidentWatch
from copilot.worker.constants import LOOK_EVERY_S, MAX_RUNS, POLL_EVERY_S
from copilot.worker.parts import WorkerParts
from copilot.worker.taking import Claimed, claim, sweep
from copilot.worker.working import work_on


class Worker:
    """Runs until it is told to stop. Several can work on one database."""

    def __init__(
        self, parts: WorkerParts, name: str, *, beat: Callable[[], None], runs_enabled: bool = True
    ) -> None:
        """`name` belongs to this process alone; `beat` is called on every round."""
        self._parts, self._name, self._beat, self._runs_enabled = parts, name, beat, runs_enabled
        self._running: set[asyncio.Task[None]] = set()

    async def run(self, stop: asyncio.Event) -> None:
        """Work until `stop`, then give the running jobs back and return."""
        async with asyncio.TaskGroup() as group:
            group.create_task(self._watch(stop))
            while not stop.is_set():
                self._beat()
                claimed = await self._next_job(stop)
                if claimed is None:
                    await _pause(stop, POLL_EVERY_S)
                    continue
                task = group.create_task(work_on(self._parts, claimed, stop))
                self._running.add(task)
                task.add_done_callback(self._running.discard)

    async def _next_job(self, stop: asyncio.Event) -> Claimed | None:
        """Tidy up, then take a job if there is a free place."""
        try:
            await sweep(self._parts)
            # A job that is claimed only to be given back loses one of its attempts.
            if stop.is_set() or not self._runs_enabled or len(self._running) >= MAX_RUNS:
                return None
            return await claim(self._parts, self._name)
        except DatabaseLostError:  # logged where it was raised; the next round tries again
            return None

    async def _watch(self, stop: asyncio.Event) -> None:
        watch = IncidentWatch(self._parts)
        while not stop.is_set():
            with suppress(DatabaseLostError):  # as above
                await watch.look()
            await _pause(stop, LOOK_EVERY_S)


async def _pause(stop: asyncio.Event, seconds: float) -> None:
    """Wait, but not longer than until the worker has to stop."""
    with suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            await stop.wait()
