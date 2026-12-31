"""What one process counts in memory: failed logins and open streams."""

from collections import Counter, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from time import monotonic

from copilot.features.access.constants import FAILED_LOGIN_WINDOW, MAX_FAILED_LOGINS, MAX_STREAMS_PER_TOKEN
from copilot.features.access.errors import TooManyFailedLoginsError, TooManyStreamsError


class FailedLogins:
    """Failures of all clients together: behind Docker they share one address anyway.

    A valid token is never held back, so nobody can lock out the person who has to approve.
    """

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        """Count by `clock`, in seconds."""
        self._clock = clock
        self._times: deque[float] = deque()

    def record(self) -> None:
        """Count one failure.

        Raises:
            TooManyFailedLoginsError: There were too many within the window; this one is not kept.
        """
        now = self._clock()
        while self._times and now - self._times[0] >= FAILED_LOGIN_WINDOW.total_seconds():
            self._times.popleft()
        if len(self._times) >= MAX_FAILED_LOGINS:
            raise TooManyFailedLoginsError
        self._times.append(now)


class StreamSlots:
    """The open event streams of each token."""

    def __init__(self) -> None:
        """Nothing is open."""
        self._open: Counter[str] = Counter()

    @contextmanager
    def hold(self, token_sha256: str) -> Iterator[None]:
        """One stream of this token while the block runs.

        Raises:
            TooManyStreamsError: It has `MAX_STREAMS_PER_TOKEN` already.
        """
        if self._open[token_sha256] >= MAX_STREAMS_PER_TOKEN:
            raise TooManyStreamsError
        self._open[token_sha256] += 1
        try:
            yield
        finally:
            self._open[token_sha256] -= 1
