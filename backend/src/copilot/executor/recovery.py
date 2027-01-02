"""Whether the shop works again after an action, by several looks at the gateway.

A look is `Health` over 60 s. One look is not enough. A busy laptop alone lets about 6 % of the checkouts
fail, more than the 5 % that `judge` allows, and in a minute there are only about 36 of them: two failures are
too many. So the answer comes from the last looks together: healthy means that `ENOUGH` of the last `LAST`
looks were healthy, the newest among them. A look begins every 15 s and so shares traffic with the next ones.

What the rule does, by a simulation with 0.6 checkouts per second whose failures are independent of each
other (not measured on the shop): with 6 % failing it finds the recovery within 6 minutes in 96 of 100 cases,
one look that has to be healthy at a fixed time in about 35. With 20 % failing, where the alert begins, it is
wrong in 3 of 100, and with 30 % in 1 of 1000.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from copilot.core.logging import get_logger
from copilot.engine.actions import AFTER_ACTION
from copilot.engine.actions.execution_store import CarriedOut
from copilot.engine.incidents import Recovery
from copilot.engine.telemetry.health import Health, HealthState, RouteHealth
from copilot.executor.journal import Journal

WARM_UP: Final = timedelta(seconds=15)  # a new container answers its first requests slowly
WINDOW: Final = timedelta(seconds=60)
STEP: Final = timedelta(seconds=15)
LAST: Final = 3
ENOUGH: Final = 2
# The metrics of a moment are in Prometheus after an export (10 s) at the latest.
SETTLED: Final = timedelta(seconds=10)
# A Prometheus that does not answer is asked again about the same time for so long. It is counted from the
# first time it did not, because the executor and Prometheus may both just have been started.
PATIENCE: Final = timedelta(minutes=3)
JUST_BEFORE: Final = timedelta(seconds=30)

HealthAt = Callable[[datetime], Health]  # a `Health` for which it is that time
AlertCheck = Callable[[], Awaitable[bool | None]]
log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Answer:
    """The final word about one action."""

    recovery: Recovery
    health: RouteHealth


def is_steadily_healthy(states: Sequence[HealthState]) -> bool:
    """The rule of this module; `states` are looks, the newest one last."""
    last = states[-LAST:]
    return last.count(HealthState.HEALTHY) >= ENOUGH and last[-1] is HealthState.HEALTHY


def window_ends(done: CarriedOut) -> list[datetime]:
    """When the looks after an action end. The next action, if there is one, ends its time early."""
    limit = done.finished_at + AFTER_ACTION
    if done.next_started_at is not None:
        limit = min(limit, done.next_started_at)
    first = done.finished_at + WARM_UP + WINDOW
    return [first + n * STEP for n in range(max(0, (limit - first) // STEP + 1))]


async def is_healthy_now(health_at: HealthAt, now: datetime) -> bool | None:
    """The same rule for the time before an action; None when Prometheus does not say how it is now."""
    ends = [now - n * STEP for n in reversed(range(LAST))]
    looks = await asyncio.gather(*(health_at(end).worst_route(end - WINDOW) for end in ends))
    if looks[-1].state is HealthState.UNAVAILABLE:
        return None
    return is_steadily_healthy([look.state for look in looks])


class RecoveryWatch:
    """Finds the answer for every action that has none.

    The looks are at fixed times after the action and Prometheus keeps the past, so nothing is lost when the
    executor is restarted or the laptop sleeps.
    """

    def __init__(
        self, journal: Journal, health_at: HealthAt, clock: Callable[[], datetime], alert_fires: AlertCheck
    ) -> None:
        """`alert_fires` is only for the log: an alert goes on for minutes after the recovery."""
        self._journal = journal
        self._health_at = health_at
        self._clock = clock
        self._alert_fires = alert_fires
        self._looks: dict[UUID, list[RouteHealth]] = {}
        self._answers: dict[UUID, Answer] = {}  # final, and perhaps not stored yet
        self._away_since: datetime | None = None

    async def step(self) -> None:
        """Take the looks that are due and store the answers that are final."""
        for done in await self._journal.unchecked():
            answer = self._answers.get(done.action_id) or await self._answer(done)
            if answer is None:
                continue
            self._answers[done.action_id] = answer
            await self._journal.record_recovery(done, answer.recovery, answer.health)
            del self._looks[done.action_id], self._answers[done.action_id]
            log.info(
                "recovery_checked",
                action_id=str(done.action_id),
                recovery=answer.recovery.value,
                alert_fires=await self._alert_fires(),
            )

    async def _answer(self, done: CarriedOut) -> Answer | None:
        looks = self._looks.setdefault(done.action_id, [])
        ends = window_ends(done)
        for end in ends[len(looks) :]:
            if self._clock() < end + SETTLED:
                return None
            look = await self._health_at(end).worst_route(end - WINDOW)
            if self._is_worth_waiting(look):
                return None
            looks.append(look)
            if is_steadily_healthy([seen.state for seen in looks]):
                worked = await self._was_broken(done.started_at)
                return Answer(Recovery.RECOVERED if worked else Recovery.UNCLEAR, look)
        if not looks:
            nothing = RouteHealth(
                state=HealthState.UNCLEAR, since=done.finished_at, until=max(self._clock(), done.finished_at)
            )
            return Answer(Recovery.UNCLEAR, nothing)
        failing = [look.state for look in looks[-LAST:]].count(HealthState.UNHEALTHY) >= ENOUGH
        return Answer(Recovery.NOT_RECOVERED if failing else Recovery.UNCLEAR, looks[-1])

    def _is_worth_waiting(self, look: RouteHealth) -> bool:
        if look.state is not HealthState.UNAVAILABLE:
            self._away_since = None
            return False
        self._away_since = self._away_since or self._clock()
        return self._clock() < self._away_since + PATIENCE

    async def _was_broken(self, at: datetime) -> bool:
        """Whether the shop still failed when the action began; otherwise the action did not repair it."""
        health = self._health_at(at)
        minute = await health.worst_route(at - WINDOW)
        # A minute still counts failures from before a recovery that has just come by itself.
        end = await health.worst_route(at - JUST_BEFORE)
        return minute.state is HealthState.UNHEALTHY and end.state is not HealthState.HEALTHY
