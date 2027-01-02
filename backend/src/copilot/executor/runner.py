"""One approved action, from the look at the shop to the stored outcome."""

import asyncio
from collections.abc import Callable, Coroutine
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Protocol

from copilot.core.errors import DatabaseLostError
from copilot.core.logging import get_logger
from copilot.engine.actions import ActionImpossibleError, Outcome, Proposal, ShopControl, ShopState
from copilot.executor.checks import outcome_of, refusal
from copilot.executor.errors import HealthUnknownError
from copilot.executor.journal import Journal
from copilot.executor.recovery import HealthAt, is_healthy_now

TICK_S: Final = 1.0
# The clock moved on by so much between two ticks: the laptop was asleep.
SLEPT: Final = timedelta(seconds=30)
log = get_logger(__name__)


class LockedShop(ShopControl, Protocol):
    """The shop with its lock."""

    def lock(self) -> AbstractContextManager[None]:
        """Raises `ShopBusyError` while somebody else changes the shop."""
        ...


@dataclass(frozen=True, slots=True)
class Finding:
    """What a look at the shop said about an approved action."""

    refusal: Outcome | None  # None: it may be done
    state: ShopState


class ActionRunner:
    """Carries out approved actions, each at most once."""

    def __init__(
        self, journal: Journal, shop: LockedShop, health_at: HealthAt, clock: Callable[[], datetime]
    ) -> None:
        """`clock` is the wall clock: others may stand still while the laptop sleeps."""
        self._journal = journal
        self._shop = shop
        self._health_at = health_at
        self._clock = clock

    async def step(self, stop: asyncio.Event) -> None:
        """Deal with the oldest approval, if there is one. After `stop` nothing new begins.

        Raises:
            ShopBusyError: Somebody else changes the shop. Nothing was claimed.
            ShopNotReadyError: The shop cannot be looked at. Nothing was claimed.
            HealthUnknownError: Prometheus does not answer. Nothing was claimed.
            DatabaseLostError: It is not known what was stored; an action without an outcome must be closed.
        """
        proposal = await self._journal.next_approved()
        if proposal is None:
            return
        with self._shop.lock():
            finding, slept = await self._watched(self.look(proposal))
            if slept:
                return  # what was seen may be old
            if finding.refusal is not None:
                await self._journal.refuse(proposal, finding.refusal)
            elif not stop.is_set() and await self._journal.claim(proposal):
                outcome, image_id = await self._carry_out(proposal, finding.state)
                await self._store_end(proposal, outcome, image_id)

    async def look(self, proposal: Proposal) -> Finding:
        """Decide whether the action may be done now, without changing anything. Call it under the lock."""
        try:
            state = await self._shop.observe(proposal.action)
        except ActionImpossibleError:
            return Finding(Outcome.REFUSED_IMPOSSIBLE, ShopState())
        is_healthy = await is_healthy_now(self._health_at, self._clock())
        if is_healthy is None:
            raise HealthUnknownError
        return Finding(refusal(proposal, state, is_healthy=is_healthy), state)

    async def _carry_out(self, proposal: Proposal, before: ShopState) -> tuple[Outcome, str | None]:
        (outcome, image_id), slept = await self._watched(self._act(proposal, before))
        # Connections broke and time limits ran out while it slept, so nobody can say what happened when.
        return (Outcome.UNKNOWN if slept else outcome), image_id

    async def _store_end(self, proposal: Proposal, outcome: Outcome, image_id: str | None) -> None:
        try:
            await self._journal.finish(proposal, outcome, image_id)
        except DatabaseLostError:
            # The incident will say `unknown`; the log of this process is the only place that knows more.
            log.error("outcome_not_stored", action_id=str(proposal.id), outcome=outcome.value)
            raise

    async def _act(self, proposal: Proposal, before: ShopState) -> tuple[Outcome, str | None]:
        action = proposal.action
        try:
            await self._shop.apply(action)
        except ActionImpossibleError:
            return Outcome.REFUSED_IMPOSSIBLE, None
        except Exception as error:  # whatever it was, only the state of the shop tells what it did
            log.warning("action_failed", action_id=str(proposal.id), error=type(error).__name__)
        try:
            after = await self._shop.observe(action)
        except Exception as error:
            log.warning("result_not_seen", action_id=str(proposal.id), error=type(error).__name__)
            return Outcome.UNKNOWN, None
        return outcome_of(action, before, after), after.image_id

    async def _watched[T](self, work: Coroutine[Any, Any, T]) -> tuple[T, bool]:
        """The result of `work`, and whether the laptop slept meanwhile."""
        task = asyncio.create_task(work)
        slept, last = False, self._clock()
        while not task.done():
            await asyncio.wait({task}, timeout=TICK_S)
            now = self._clock()
            slept, last = slept or now - last > SLEPT, now
        return task.result(), slept
