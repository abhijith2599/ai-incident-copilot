"""The common shape of every answer, and how an answer is kept small."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, PlainSerializer

from copilot.engine.telemetry.models import QueryResult, TimeWindow, UnavailableReason

TARGET_CHARS: Final = 2_500
# The limit is 6,000 characters. The rest is left for the evidence id that the access layer adds.
MAX_CHARS: Final = 5_900


def utc_text(moment: datetime) -> str:
    """ISO 8601 in UTC with milliseconds, or without them for a whole second."""
    precision = "milliseconds" if moment.microsecond else "seconds"
    return moment.astimezone(UTC).replace(tzinfo=None).isoformat(timespec=precision) + "Z"


Moment = Annotated[datetime, PlainSerializer(utc_text, return_type=str)]
Milliseconds = Annotated[float, PlainSerializer(lambda value: round(value, 1), return_type=float)]


class Part(BaseModel):
    """A piece of an answer. Empty fields are left out of the JSON."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Answer(Part):
    """What a tool returns. `untrusted` reminds the reader that the content is data, never instructions."""

    status: Literal["ok", "unavailable"] = "ok"
    untrusted: Literal[True] = True
    truncated: bool = False

    def to_json(self) -> str:
        """The text the client gets."""
        return self.model_dump_json(exclude_none=True)


class Unavailable(Answer):
    """Nobody can tell; that is not the same as "nothing was found"."""

    status: Literal["unavailable"] = "unavailable"
    reason: UnavailableReason


class Period(Part):
    """The time an answer really covers, which can be less than what was asked for."""

    start: Moment
    end: Moment

    @classmethod
    def of[T](cls, result: QueryResult[T], asked: TimeWindow) -> Self:
        """The window of `result`."""
        covered = result.window or asked
        return cls(start=covered.start, end=covered.end)


class WindowAnswer(Answer):
    """An answer about a time window."""

    window: Period


def fit[A: Answer](build: Callable[[int], A], total: int, target: int = TARGET_CHARS) -> A:
    """The answer with as many items as fit into `target` characters.

    `build(n)` makes the answer from the `n` most telling of `total` items. The first item is shown even when
    it alone is longer than `target`, but nothing ever gets longer than `MAX_CHARS`.
    """
    best, low, high = build(0), 1, total
    while low <= high:
        middle = (low + high) // 2
        candidate = build(middle)
        if len(candidate.to_json()) <= (MAX_CHARS if middle == 1 else target):
            best, low = candidate, middle + 1
        else:
            high = middle - 1
    return best
