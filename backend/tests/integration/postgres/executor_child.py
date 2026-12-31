"""An executor in a process of its own, with the real database and lock and a shop made of files.

Usage: python -m tests.integration.postgres.executor_child FOLDER SECONDS, with DATABASE_URL set. The
shop's command takes so many seconds and, like compose, survives the executor.
"""

import asyncio
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from shop_control.errors import BusyError
from shop_control.locking import exclusive_lock

from copilot.core.database_logins import DatabaseLogin
from copilot.engine.actions import Action, ShopState
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.telemetry.health import HealthState
from copilot.engine.telemetry.sources.timestamps import utc_now
from copilot.executor import process
from copilot.executor.cli import stop_on_signals
from copilot.executor.errors import ShopBusyError
from copilot.executor.journal import PostgresJournal
from copilot.executor.wiring import Parts
from tests.integration.postgres.logins import database_as
from tests.unit.executor.fakes import always, proposal, state_after, state_before

ORPHAN_LIFETIME = timedelta(seconds=20)
_COMMAND = """
import sys, time
print("begun", file=open(sys.argv[1], "a"))
time.sleep(float(sys.argv[2]))
print("ended", file=open(sys.argv[1], "a"))
"""


class FileShop:
    """Every command writes two lines into the file `journal`."""

    def __init__(self, folder: Path, seconds: float) -> None:
        self._folder, self._seconds = folder, seconds
        self._state = state_before(proposal())

    @contextmanager
    def lock(self) -> Iterator[None]:
        try:
            with exclusive_lock(self._folder / "lock"):
                yield
        except BusyError:
            raise ShopBusyError from None

    async def observe(self, _: Action) -> ShopState:
        return self._state

    async def apply(self, _: Action) -> None:
        command = [sys.executable, "-c", _COMMAND, str(self._folder / "journal"), str(self._seconds)]
        await asyncio.to_thread(self._run, command)
        self._state = state_after(proposal())

    def _run(self, command: list[str]) -> None:
        # A group of its own, as `shop_control.processes` does: a signal for the executor is not for it.
        group = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
        subprocess.run(command, check=True, creationflags=group, start_new_session=sys.platform != "win32")  # noqa: S603  # our own text


async def _no_alert() -> bool | None:
    return None


async def main(folder: Path, seconds: float) -> None:
    process.ORPHAN_LIFETIME = ORPHAN_LIFETIME  # type: ignore[misc]  # three minutes are too long for a test
    async with database_as(DatabaseLogin.EXECUTOR) as database:
        journal = PostgresJournal(database.sessions, PostgresEventLog)
        parts = Parts(
            journal, FileShop(folder, seconds), always(HealthState.UNHEALTHY).at, _no_alert, utc_now
        )
        stop = asyncio.Event()
        with stop_on_signals(stop):
            await parts.executor().run(stop)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), float(sys.argv[2])))
