"""Opens the data a caller's token is bound to: the running system, or one recorded incident.

Opening a snapshot verifies every file and takes over a second, so the most recently used ones stay open.
"""

import asyncio
from collections import OrderedDict
from functools import partial
from pathlib import Path
from typing import Final

from copilot.core.logging import get_logger
from copilot.engine.mcp_server.contracts import Caller, ProviderUnavailableError
from copilot.engine.mcp_server.log_guard import describe
from copilot.engine.telemetry.provider import TelemetryProvider
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider

MAX_OPEN_SNAPSHOTS: Final = 4
log = get_logger(__name__)


class ScopedProviderResolver:
    """The `ProviderResolver` of the server: an LRU of open snapshots, each opened once at a time."""

    def __init__(
        self,
        snapshot_dir: Path,
        memory_limit: str,
        live: TelemetryProvider | None = None,
        capacity: int = MAX_OPEN_SNAPSHOTS,
    ) -> None:
        """Serve snapshots from `snapshot_dir`; without `live`, live data is unavailable."""
        self._snapshot_dir = snapshot_dir
        self._memory_limit = memory_limit
        self._live = live
        self._capacity = capacity
        self._open: OrderedDict[str, asyncio.Task[TelemetryProvider]] = OrderedDict()

    async def resolve(self, caller: Caller) -> TelemetryProvider:
        """The provider of the caller's scope; raise `ProviderUnavailableError` when it cannot be opened."""
        incident_id = caller.snapshot_id
        if incident_id is None:
            if self._live is None:
                raise ProviderUnavailableError
            return self._live
        opening = self._open.get(incident_id)
        if opening is None:
            opening = self._start(incident_id)
        else:
            self._open.move_to_end(incident_id)
        # Shielded: a caller that gives up must not abort the opening that others are waiting for.
        return await asyncio.shield(opening)

    async def close(self) -> None:
        """Wait for openings still running and forget every snapshot."""
        await asyncio.gather(*self._open.values(), return_exceptions=True)
        self._open.clear()

    def _start(self, incident_id: str) -> asyncio.Task[TelemetryProvider]:
        opening = asyncio.create_task(self._load(incident_id))
        opening.add_done_callback(partial(self._settle, incident_id))
        self._open[incident_id] = opening
        self._evict()
        return opening

    async def _load(self, incident_id: str) -> TelemetryProvider:
        directory = self._snapshot_dir / incident_id
        try:
            return await asyncio.to_thread(SnapshotProvider.open, directory, self._memory_limit)
        except Exception as exc:  # whatever is wrong with the files, the caller learns nothing of them
            log.warning("snapshot_not_opened", incident_id=incident_id, error=describe(exc))
            raise ProviderUnavailableError from None

    def _evict(self) -> None:
        # Only finished openings: dropping a running one would let the same snapshot be opened twice.
        finished = [key for key, opening in self._open.items() if opening.done()]
        for key in finished[: max(len(self._open) - self._capacity, 0)]:
            del self._open[key]

    def _settle(self, incident_id: str, opening: asyncio.Task[TelemetryProvider]) -> None:
        # A failure is not kept, so a snapshot that is repaired or copied in later can be opened.
        failed = opening.cancelled() or opening.exception() is not None
        if failed and self._open.get(incident_id) is opening:
            del self._open[incident_id]
