"""Rate limit kept in this process, which is enough for the one server process we run."""

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from copilot.engine.mcp_server.contracts import Caller, RateLimit, RateVerdict


@dataclass(slots=True)
class _History:
    """When the counted calls of one subject, and the report of its last refusal, leave the window."""

    expiries: deque[float] = field(default_factory=deque)
    refusal_expiry: float = 0.0

    def is_idle(self, now: float) -> bool:
        return self.refusal_expiry <= now and (not self.expiries or self.expiries[-1] <= now)


class SlidingWindowLimiter:
    """Counts the calls of each subject over the last `per_seconds`.

    Only calls within the limit are remembered, so a flood costs no memory and cannot extend its own ban. A
    subject is forgotten once nothing of it is left in the window.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Start empty; `clock` returns seconds and never goes back."""
        self._clock = clock
        self._histories: dict[str, _History] = {}

    def count(self, caller: Caller, limit: RateLimit) -> RateVerdict:
        """Count this call and judge it. Keyed by subject, so a fresh token does not reset the count."""
        now = self._clock()
        history = self._history(caller, now)
        while history.expiries and history.expiries[0] <= now:
            history.expiries.popleft()
        if len(history.expiries) < limit.calls:
            history.expiries.append(now + limit.per_seconds)
            return RateVerdict.WITHIN
        return self.refuse(caller, limit)

    def refuse(self, caller: Caller, limit: RateLimit) -> RateVerdict:
        """Say whether this is the subject's first refusal in the window, whatever the reasons were."""
        now = self._clock()
        history = self._history(caller, now)
        if history.refusal_expiry > now:
            return RateVerdict.REFUSED
        history.refusal_expiry = now + limit.per_seconds
        return RateVerdict.FIRST_REFUSAL

    def _history(self, caller: Caller, now: float) -> _History:
        self._histories = {key: value for key, value in self._histories.items() if not value.is_idle(now)}
        return self._histories.setdefault(caller.subject, _History())
