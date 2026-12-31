"""Wakes the readers of events: one `LISTEN` connection per process, and a poll in case it says nothing."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Final
from uuid import UUID

import asyncpg

from copilot.core.logging import get_logger
from copilot.engine.incidents.events import EVENT_CHANNEL

POLL_S: Final = 5.0
RECONNECT_S: Final = 1.0
CONNECT_TIMEOUT_S: Final = 10.0
# A connection can die without a word, so an idle one is asked from time to time.
CHECK_S: Final = 15.0
_LOST = (OSError, TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError)
log = get_logger(__name__)


class Subscription:
    """One reader of one incident.

    Call `clear` before reading and `wait` after it: an event that arrives in between is not missed.
    """

    def __init__(self, poll_s: float) -> None:
        """Wait at most `poll_s` seconds."""
        self._poll_s = poll_s
        self._woken = asyncio.Event()

    def wake(self) -> None:
        """There may be something new."""
        self._woken.set()

    def clear(self) -> None:
        """Whatever woke it so far is about to be read."""
        self._woken.clear()

    async def wait(self) -> None:
        """Return after a wake, or when it is time to look anyway."""
        with suppress(TimeoutError):
            async with asyncio.timeout(self._poll_s):
                await self._woken.wait()


class EventSignals:
    """Listens on `EVENT_CHANNEL` and connects again when the connection is lost."""

    def __init__(
        self, dsn: str, *, poll_s: float = POLL_S, reconnect_s: float = RECONNECT_S, check_s: float = CHECK_S
    ) -> None:
        """`dsn` is a plain `postgresql://` URL with the login of the process."""
        self._dsn, self._poll_s, self._reconnect_s, self._check_s = dsn, poll_s, reconnect_s, check_s
        self._readers: dict[UUID, set[Subscription]] = {}
        self._task: asyncio.Task[None] | None = None
        self.is_listening = asyncio.Event()

    def start(self) -> None:
        """Begin to listen in a task of its own. A database that is away is tried again, never raised."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop listening and give the connection back."""
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    @contextmanager
    def subscribe(self, incident_id: UUID) -> Iterator[Subscription]:
        """A reader that is woken by events of this incident while the block runs."""
        reader = Subscription(self._poll_s)
        readers = self._readers.setdefault(incident_id, set())
        readers.add(reader)
        try:
            yield reader
        finally:
            readers.discard(reader)
            if not readers:
                self._readers.pop(incident_id, None)

    async def _run(self) -> None:
        while True:
            try:
                await self._listen()
            except _LOST as error:
                # Only the type: driver messages can carry the address.
                log.warning("event_listener_lost", error=type(error).__name__)
            self.is_listening.clear()
            await asyncio.sleep(self._reconnect_s)

    async def _listen(self) -> None:
        connection = await asyncpg.connect(self._dsn, timeout=CONNECT_TIMEOUT_S)
        lost = asyncio.Event()
        try:
            connection.add_termination_listener(lambda _: lost.set())
            await connection.add_listener(EVENT_CHANNEL, self._on_notify)
            self.is_listening.set()
            self._wake(*self._readers)  # whatever was said while nobody listened
            while not lost.is_set():
                with suppress(TimeoutError):
                    async with asyncio.timeout(self._check_s):
                        await lost.wait()
                if not lost.is_set():
                    await connection.execute("SELECT 1", timeout=CONNECT_TIMEOUT_S)
            log.warning("event_listener_lost", error="ConnectionTerminated")
        finally:
            connection.terminate()

    # Any process with a login can notify, so the text is only taken as the id that it should be.
    def _on_notify(self, _connection: object, _pid: int, _channel: str, payload: object) -> None:
        with suppress(ValueError):
            self._wake(UUID(str(payload)))

    def _wake(self, *incident_ids: UUID) -> None:
        for incident_id in incident_ids:
            for reader in self._readers.get(incident_id, ()):
                reader.wake()
