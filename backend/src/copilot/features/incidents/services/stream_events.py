"""The events of an incident as server-sent events, live until the client goes or its token ends."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic
from uuid import UUID

from copilot.core.db import Database, transaction
from copilot.core.errors import DatabaseLostError
from copilot.core.logging import get_logger
from copilot.engine.incidents import Event, IncidentNotFoundError
from copilot.engine.incidents.event_log import PostgresEventLog
from copilot.engine.incidents.signals import EventSignals, Subscription
from copilot.features.access import ApiToken, is_still_valid
from copilot.features.incidents import repository
from copilot.features.incidents.constants import EVENT_BATCH, HEARTBEAT, HEARTBEAT_S

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _Stream:
    database: Database
    incident_id: UUID
    token: ApiToken


def server_sent(event: Event) -> str:
    """One event in the format of the stream. JSON holds no line break, so one `data` line is enough."""
    return f"id: {event.number}\nevent: {event.data.kind}\ndata: {event.model_dump_json()}\n\n"


async def open_event_stream(
    database: Database,
    signals: EventSignals,
    incident_id: UUID,
    token: ApiToken,
    *,
    after: int,
) -> AsyncIterator[str]:
    """The events with a number above `after`, and then the new ones.

    Raises:
        IncidentNotFoundError: There is no such incident.
    """
    async with transaction(database.sessions) as session:
        if await repository.find_incident(session, incident_id) is None:
            raise IncidentNotFoundError
    return _follow(_Stream(database, incident_id, token), signals, after)


async def _read(stream: _Stream, after: int) -> list[Event] | None:
    """The next events; None when the stream must end."""
    try:
        async with transaction(stream.database.sessions) as session:
            if not await is_still_valid(session, stream.token.sha256):
                log.info("stream_ended", reason="token", token_name=stream.token.name)
                return None
            return await PostgresEventLog(session).after(stream.incident_id, after, EVENT_BATCH)
    except DatabaseLostError:
        return None  # the client connects again and continues behind its last event


async def _follow(stream: _Stream, signals: EventSignals, after: int) -> AsyncIterator[str]:
    with signals.subscribe(stream.incident_id) as reader:
        yield HEARTBEAT
        quiet_since = monotonic()
        while True:
            reader.clear()
            events = await _read(stream, after)
            if events is None:
                return
            for event in events:
                yield server_sent(event)
                after, quiet_since = event.number, monotonic()
            if len(events) < EVENT_BATCH:
                if monotonic() - quiet_since >= HEARTBEAT_S:
                    yield HEARTBEAT
                    quiet_since = monotonic()
                await _wait(reader)


# The reader polls by itself; this only keeps a shorter heartbeat on time.
async def _wait(reader: Subscription) -> None:
    with suppress(TimeoutError):
        async with asyncio.timeout(HEARTBEAT_S):
            await reader.wait()
