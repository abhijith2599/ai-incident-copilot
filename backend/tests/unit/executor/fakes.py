"""A journal, a shop and a gateway in memory."""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

from copilot.engine.actions import (
    Action,
    ActionImpossibleError,
    ActionType,
    Outcome,
    Proposal,
    ShopState,
    seal,
)
from copilot.engine.actions.execution_store import CarriedOut
from copilot.engine.incidents import Recovery
from copilot.engine.telemetry.health import HealthState, RouteHealth, RouteTraffic
from copilot.executor.errors import ShopBusyError
from tests.unit.engine.actions.parts import AS_OF, BAD, action, content

IMAGE = "sha256:" + "1" * 64
NEW_IMAGE = "sha256:" + "2" * 64
NOW = AS_OF + timedelta(minutes=5)


def proposal(kind: ActionType = ActionType.ROLLBACK_SERVICE, **changes: Any) -> Proposal:
    value = "redis://good:6379/0" if kind is ActionType.RESTORE_SETTING else None
    return seal(content(**{"action": action(kind), "restored_value": value} | changes))


def state_before(wanted: Proposal, **changes: Any) -> ShopState:
    """The shop as the diagnosis saw it."""
    kind = wanted.action.type
    if kind is ActionType.RESET_CONNECTION:
        return ShopState.model_validate({"is_altered": True} | changes)
    values: dict[str, Any] = {
        "commit": BAD,
        "container_started_at": AS_OF - timedelta(minutes=3),
        "image_id": IMAGE,
        "is_running": True,
        "is_altered": True if kind is ActionType.RESTORE_SETTING else None,
        "restored_value": wanted.restored_value,
    }
    return ShopState.model_validate(values | changes)


def state_after(wanted: Proposal, **changes: Any) -> ShopState:
    """The shop once the action is done."""
    before = state_before(wanted)
    if wanted.action.type is ActionType.RESET_CONNECTION:
        return before.model_copy(update={"is_altered": False} | changes)
    values: dict[str, Any] = {
        "commit": wanted.action.to_commit or BAD,
        "container_started_at": NOW,
        "image_id": NEW_IMAGE,
        "is_altered": False if before.is_altered else None,
    }
    return before.model_copy(update=values | changes)


class FakeShop:
    def __init__(self, before: ShopState, after: ShopState) -> None:
        self.state, self.after = before, after
        self.applied: list[Action] = []
        self.is_busy = False
        self.is_locked = False
        self.is_impossible = False
        self.fails: Exception | None = None  # raised by `apply`, after the change
        self.while_acting: Callable[[], Any] = lambda: None

    @contextmanager
    def lock(self) -> Iterator[None]:
        if self.is_busy:
            raise ShopBusyError
        self.is_locked = True
        try:
            yield
        finally:
            self.is_locked = False

    async def observe(self, _: Action) -> ShopState:
        assert self.is_locked
        if self.is_impossible:
            raise ActionImpossibleError
        return self.state

    async def apply(self, wanted: Action) -> None:
        assert self.is_locked
        self.applied.append(wanted)
        result = self.while_acting()
        if asyncio.iscoroutine(result):
            await result
        self.state = self.after
        if self.fails is not None:
            raise self.fails


class FakeJournal:
    def __init__(self, *approved: Proposal) -> None:
        self.approved = list(approved)
        self.outcomes: list[tuple[Outcome, str | None]] = []
        self.claimed: list[Proposal] = []
        self.recoveries: list[tuple[Recovery, RouteHealth]] = []
        self.waiting: list[CarriedOut] = []
        self.closed = 0
        self.beats = 0
        self.age: timedelta | None = None
        self.can_claim = True
        self.fails: dict[str, Exception] = {}

    def _maybe_fail(self, name: str) -> None:
        if error := self.fails.pop(name, None):
            raise error

    async def next_approved(self) -> Proposal | None:
        self._maybe_fail("next_approved")
        return self.approved[0] if self.approved else None

    async def claim(self, wanted: Proposal) -> bool:
        self._maybe_fail("claim")
        if not self.can_claim:
            return False
        self.approved.remove(wanted)
        self.claimed.append(wanted)
        return True

    async def refuse(self, wanted: Proposal, outcome: Outcome) -> bool:
        self.approved.remove(wanted)
        self.outcomes.append((outcome, None))
        return True

    async def finish(self, _: Proposal, outcome: Outcome, image_id: str | None) -> None:
        self._maybe_fail("finish")
        self.outcomes.append((outcome, image_id))

    async def interrupted_for(self) -> timedelta | None:
        return self.age

    async def close_interrupted(self) -> int:
        self._maybe_fail("close_interrupted")
        self.closed += 1
        return 0

    async def unchecked(self) -> list[CarriedOut]:
        return list(self.waiting)

    async def record_recovery(self, done: CarriedOut, recovery: Recovery, health: RouteHealth) -> None:
        self._maybe_fail("record_recovery")
        self.waiting.remove(done)
        self.recoveries.append((recovery, health))

    async def beat(self) -> None:
        self.beats += 1


class Gateway:
    """Its state at any time. `at` is a `HealthAt`."""

    def __init__(self, state: Callable[[datetime, datetime], HealthState]) -> None:
        self.look_at = state
        self.asked: list[tuple[datetime, datetime]] = []

    def at(self, until: datetime) -> "_At":
        return _At(self, until)

    def look(self, since: datetime, until: datetime) -> RouteHealth:
        self.asked.append((since, until))
        state = self.look_at(since, until)
        judged = state in {HealthState.HEALTHY, HealthState.UNHEALTHY}
        worst = RouteTraffic(route="/checkout", requests=36, error_share=0.5, median_s=0.1)
        return RouteHealth(state=state, since=since, until=until, worst=worst if judged else None)


class _At:
    def __init__(self, gateway: Gateway, until: datetime) -> None:
        self._gateway, self._until = gateway, until

    async def worst_route(self, since: datetime) -> RouteHealth:
        return self._gateway.look(since, self._until)


def always(state: HealthState) -> Gateway:
    return Gateway(lambda *_: state)
