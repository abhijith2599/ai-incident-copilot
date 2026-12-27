"""Ask a source, and leave no request behind."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Sequence
from contextlib import asynccontextmanager

from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.models import UnavailableReason
from copilot.engine.telemetry.sources import TelemetrySourceError


async def read[T](query: Awaitable[T]) -> T:
    """The answer of a source; its log says why it failed, the agent only learns that it did."""
    try:
        return await query
    except TelemetrySourceError as exc:
        raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE) from exc


@asynccontextmanager
async def stopping[T](tasks: Sequence[asyncio.Task[T]]) -> AsyncIterator[None]:
    """On the way out, however that happens, cancel the tasks that still run and wait until they ended."""
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
