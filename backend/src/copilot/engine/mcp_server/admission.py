"""Limits how many calls are unfinished at once, so that their audit writes always find a database connection.

A call writes one row and later its outcome, one after the other. So a call that is let in needs a single
connection, and the outcome of a tool that ran never competes with a burst of new calls.
"""

from collections import Counter
from types import TracebackType
from typing import Final, Self

# Together below the 15 connections of the pool; the rest is for a write that is tried again.
MAX_CALLS: Final = 10
MAX_REFUSALS: Final = 3
# Small, so that three subjects that send all they can still leave a seat for a fourth.
MAX_CALLS_PER_SUBJECT: Final = 3
MAX_REFUSALS_PER_SUBJECT: Final = 2


class Admission:
    """A number of seats, of which one subject may take only some."""

    def __init__(self, total: int, per_subject: int) -> None:
        """Start with every seat free."""
        self._total = total
        self._per_subject = per_subject
        self._taken: Counter[str] = Counter()

    def enter(self, subject: str) -> "Seat | None":
        """Take a seat, or return None at once if there is none: waiting calls would pile up."""
        if self._taken.total() >= self._total or self._taken[subject] >= self._per_subject:
            return None
        self._taken[subject] += 1
        return Seat(self, subject)

    def leave(self, subject: str) -> None:
        """Free a seat of `subject`."""
        self._taken[subject] -= 1
        if not self._taken[subject]:
            del self._taken[subject]


class Seat:
    """Taken until its `with` block and every audit write started for it have ended.

    A write that ignores its cancellation so keeps its seat. If the audit log is stuck, the seats run out and
    calls are refused, instead of tasks and connections piling up.
    """

    def __init__(self, admission: Admission, subject: str) -> None:
        """Created by `Admission.enter`."""
        self._admission = admission
        self._subject = subject
        self._users = 1

    def hold(self) -> None:
        """Keep the seat until another `release`."""
        self._users += 1

    def release(self) -> None:
        """End one use of the seat; the last one frees it."""
        self._users -= 1
        if not self._users:
            self._admission.leave(self._subject)

    def __enter__(self) -> Self:
        """Use the seat for a block."""
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        """End the use of the block."""
        self.release()
