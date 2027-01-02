"""One approved action, whatever happens around it."""

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from copilot.core.errors import DatabaseLostError
from copilot.engine.actions import (
    ActionFailedError,
    ActionImpossibleError,
    ActionType,
    Outcome,
    Proposal,
    ShopState,
)
from copilot.engine.telemetry.health import HealthState
from copilot.executor.errors import HealthUnknownError, ShopBusyError
from copilot.executor.runner import ActionRunner
from tests.unit.engine.actions.parts import AS_OF, GOOD
from tests.unit.executor.fakes import (
    IMAGE,
    NEW_IMAGE,
    NOW,
    FakeJournal,
    FakeShop,
    Gateway,
    always,
    proposal,
    state_after,
    state_before,
)

KINDS = [kind for kind in ActionType if kind is not ActionType.NO_ACTION]
BROKEN = HealthState.UNHEALTHY


class Case:
    def __init__(
        self,
        wanted: Proposal | None = None,
        before: dict[str, Any] | None = None,
        gateway: Gateway | None = None,
        clock: Callable[[], datetime] = lambda: NOW,
    ) -> None:
        wanted = wanted or proposal()
        self.wanted = wanted
        self.journal = FakeJournal(wanted)
        self.shop = FakeShop(state_before(wanted, **before or {}), state_after(wanted))
        self.stop = asyncio.Event()
        self.runner = ActionRunner(self.journal, self.shop, (gateway or always(BROKEN)).at, clock)

    async def step(self) -> list[tuple[Outcome, str | None]]:
        await self.runner.step(self.stop)
        return self.journal.outcomes


@pytest.mark.parametrize("kind", KINDS)
async def test_an_approved_action_is_done_once_as_it_was_approved(kind: ActionType) -> None:
    case = Case(proposal(kind))

    await case.step()
    outcomes = await case.step()

    image = None if kind is ActionType.RESET_CONNECTION else NEW_IMAGE
    assert outcomes == [(Outcome.SUCCEEDED, image)]
    assert case.shop.applied == [case.wanted.action]


@pytest.mark.parametrize(
    ("kind", "before", "outcome"),
    [
        (ActionType.ROLLBACK_SERVICE, {"commit": GOOD}, Outcome.REFUSED_STALE),
        (ActionType.ROLLBACK_SERVICE, {"commit": None}, Outcome.REFUSED_STALE),
        (
            ActionType.RESTART_SERVICE,
            {"container_started_at": AS_OF + timedelta(seconds=1)},
            Outcome.REFUSED_STALE,
        ),
        (ActionType.RESTART_SERVICE, {"is_running": False}, Outcome.REFUSED_STALE),
        (ActionType.RESTORE_SETTING, {"is_altered": False}, Outcome.REFUSED_IMPOSSIBLE),
        (ActionType.RESTORE_SETTING, {"restored_value": "redis://other:1/0"}, Outcome.REFUSED_IMPOSSIBLE),
        (ActionType.RESET_CONNECTION, {"is_altered": False}, Outcome.REFUSED_IMPOSSIBLE),
    ],
)
async def test_a_changed_situation_is_refused_and_nothing_is_done(
    kind: ActionType, before: dict[str, Any], outcome: Outcome
) -> None:
    case = Case(proposal(kind), before)

    assert await case.step() == [(outcome, None)]
    assert not case.shop.applied
    assert not case.journal.claimed


async def test_a_shop_that_recovered_by_itself_is_left_alone() -> None:
    case = Case(gateway=always(HealthState.HEALTHY))

    assert await case.step() == [(Outcome.REFUSED_RECOVERED, None)]
    assert not case.shop.applied


async def test_a_healthy_shop_explains_a_connection_that_is_normal_again() -> None:
    wanted = proposal(ActionType.RESET_CONNECTION)

    case = Case(wanted, {"is_altered": False}, always(HealthState.HEALTHY))

    assert await case.step() == [(Outcome.REFUSED_RECOVERED, None)]


async def test_what_the_shop_does_not_have_is_refused() -> None:
    case = Case()
    case.shop.is_impossible = True

    assert await case.step() == [(Outcome.REFUSED_IMPOSSIBLE, None)]


async def test_nothing_is_claimed_while_somebody_else_changes_the_shop() -> None:
    case = Case()
    case.shop.is_busy = True

    with pytest.raises(ShopBusyError):
        await case.step()
    assert case.journal.approved == [case.wanted]

    case.shop.is_busy = False
    assert (await case.step())[0][0] is Outcome.SUCCEEDED


@pytest.mark.parametrize("problem", ["claim lost", "stopping"])
async def test_without_a_claim_nothing_is_done(problem: str) -> None:
    case = Case()
    case.journal.can_claim = problem != "claim lost"
    if problem == "stopping":
        case.stop.set()

    assert await case.step() == []
    assert not case.shop.applied


async def test_a_claim_that_may_not_be_stored_is_not_acted_on() -> None:
    case = Case()
    case.journal.fails["claim"] = DatabaseLostError()

    with pytest.raises(DatabaseLostError):
        await case.step()
    assert not case.shop.applied


@pytest.mark.parametrize("error", [ActionFailedError(), TimeoutError(), RuntimeError("toxiproxy")])
@pytest.mark.parametrize(
    ("after", "expected"),
    [
        (lambda wanted: state_after(wanted), (Outcome.SUCCEEDED, NEW_IMAGE)),
        (lambda wanted: state_before(wanted), (Outcome.FAILED, IMAGE)),
        (lambda wanted: state_after(wanted, is_running=False), (Outcome.UNKNOWN, NEW_IMAGE)),
        (lambda wanted: state_after(wanted, commit=None), (Outcome.UNKNOWN, NEW_IMAGE)),
    ],
)
async def test_after_an_error_only_the_state_of_the_shop_decides(
    error: Exception, after: Callable[[Proposal], ShopState], expected: tuple[Outcome, str]
) -> None:
    case = Case()
    case.shop.fails, case.shop.after = error, after(case.wanted)

    assert await case.step() == [expected]
    assert len(case.shop.applied) == 1


async def test_a_command_that_says_yes_is_not_believed_either() -> None:
    case = Case()
    case.shop.after = state_before(case.wanted)

    assert (await case.step())[0][0] is Outcome.FAILED


async def test_a_refusal_of_the_shop_after_the_claim_means_that_nothing_was_done() -> None:
    case = Case()
    case.shop.fails, case.shop.after = ActionImpossibleError(), state_before(case.wanted)

    assert await case.step() == [(Outcome.REFUSED_IMPOSSIBLE, None)]


async def test_a_result_that_nobody_can_see_is_unknown() -> None:
    case = Case()

    def vanish() -> None:
        case.shop.is_impossible = True

    case.shop.while_acting = vanish

    assert await case.step() == [(Outcome.UNKNOWN, None)]


async def test_an_action_during_which_the_laptop_slept_is_unknown_and_not_repeated() -> None:
    times = [NOW]
    case = Case(clock=lambda: times[-1])
    case.shop.while_acting = lambda: times.append(NOW + timedelta(minutes=20))

    await case.step()
    outcomes = await case.step()

    assert outcomes == [(Outcome.UNKNOWN, NEW_IMAGE)]
    assert len(case.shop.applied) == 1


async def test_a_look_during_which_the_laptop_slept_is_repeated() -> None:
    times = [NOW]

    def falls_asleep(*_: datetime) -> HealthState:
        times.append(NOW + timedelta(minutes=2))
        return BROKEN

    case = Case(gateway=Gateway(falls_asleep), clock=lambda: times[-1])

    assert await case.step() == []
    assert not case.shop.applied
    assert (await case.step())[0][0] is Outcome.SUCCEEDED


async def test_an_outcome_that_could_not_be_stored_is_at_least_in_the_log() -> None:
    case = Case()
    case.journal.fails["finish"] = DatabaseLostError()

    with capture_logs() as logs, pytest.raises(DatabaseLostError):
        await case.step()

    (entry,) = logs
    assert (entry["event"], entry["outcome"]) == ("outcome_not_stored", "succeeded")


async def test_while_nobody_knows_whether_the_shop_is_healthy_nothing_is_done() -> None:
    case = Case(gateway=always(HealthState.UNAVAILABLE))

    with pytest.raises(HealthUnknownError):
        await case.step()

    assert not case.shop.applied
    assert not case.journal.claimed + case.journal.outcomes
