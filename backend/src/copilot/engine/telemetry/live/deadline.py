"""End every call of the provider in time."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
from typing import Any, Concatenate, Protocol

from copilot.core.logging import get_logger
from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.models import UnavailableReason

log = get_logger(__name__)


class HasDeadline(Protocol):
    """Whose calls may take at most `deadline_s` seconds."""

    deadline_s: float


def in_time[S: HasDeadline, **P, T](
    query: Callable[Concatenate[S, P], Awaitable[T]],
) -> Callable[Concatenate[S, P], Coroutine[Any, Any, T]]:
    """Give up on a call at the provider's deadline, whatever it is waiting for."""

    @wraps(query)
    async def wrapper(self: S, /, *args: P.args, **kwargs: P.kwargs) -> T:
        try:
            async with asyncio.timeout(self.deadline_s):
                return await query(self, *args, **kwargs)
        except TimeoutError as exc:
            log.warning("telemetry_call_timed_out", call=query.__name__, seconds=self.deadline_s)
            raise NoAnswerError(UnavailableReason.SOURCE_UNAVAILABLE) from exc

    return wrapper
