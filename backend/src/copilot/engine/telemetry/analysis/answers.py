"""How a provider says that it has no answer, and which part of a window it can answer for."""

from collections.abc import Awaitable, Callable, Coroutine
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from itertools import pairwise
from typing import Any

from copilot.engine.telemetry.models import QueryResult, TimeWindow, UnavailableReason
from copilot.engine.telemetry.service_names import DATABASE_SERVICES


class NoAnswerError(Exception):
    """Raised inside a provider; `answering` turns it into an `unavailable` result."""

    def __init__(self, reason: UnavailableReason) -> None:
        """Keep the only thing the agent will see."""
        super().__init__(reason.value)
        self.reason = reason


def answering[**P, T](
    query: Callable[P, Awaitable[QueryResult[T]]],
) -> Callable[P, Coroutine[Any, Any, QueryResult[T]]]:
    """Make a provider method return `unavailable` when it raises `NoAnswerError`."""

    @wraps(query)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> QueryResult[T]:
        try:
            return await query(*args, **kwargs)
        except NoAnswerError as exc:
            return QueryResult[T].unavailable(exc.reason)

    return wrapper


@dataclass(frozen=True, slots=True)
class Coverage:
    """The services and the time range a provider holds data for."""

    start: datetime
    end: datetime
    services: AbstractSet[str]

    def require_service(self, service: str) -> None:
        """Raise `NoAnswerError` for a service this provider knows nothing about."""
        if service not in self.services:
            raise NoAnswerError(UnavailableReason.NO_SUCH_SERVICE)

    def clip(self, window: TimeWindow) -> TimeWindow:
        """The covered part of `window`; raise `NoAnswerError` when there is none."""
        start, end = max(window.start, self.start), min(window.end, self.end)
        if end <= start:
            raise NoAnswerError(UnavailableReason.OUTSIDE_COVERAGE)
        return TimeWindow(start=start, end=end)


def require_traced(service: str) -> None:
    """Raise `NoAnswerError` for a database: it sends no spans, so "no trace" would say nothing about it."""
    if service in DATABASE_SERVICES:
        raise NoAnswerError(UnavailableReason.NO_SUCH_SERIES)


def if_clipped(covered: TimeWindow, requested: TimeWindow) -> TimeWindow | None:
    """What a result reports as its window: nothing when the request was covered in full."""
    return None if covered == requested else covered


def split(window: TimeWindow, count: int) -> list[TimeWindow]:
    """`window` cut into `count` parts of equal length."""
    width = (window.end - window.start) / count
    edges = [*(window.start + width * n for n in range(count)), window.end]
    return [TimeWindow(start=start, end=end) for start, end in pairwise(edges) if end > start]
