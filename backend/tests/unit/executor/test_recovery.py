"""When the shop counts as recovered, and because of the action."""

import random
from datetime import datetime, timedelta

import pytest

from copilot.core.errors import DatabaseLostError
from copilot.engine.actions.execution_store import CarriedOut
from copilot.engine.incidents import Recovery
from copilot.engine.telemetry.health import HealthState, RouteTraffic, judge
from copilot.executor.recovery import (
    PATIENCE,
    RecoveryWatch,
    is_healthy_now,
    is_steadily_healthy,
    window_ends,
)
from tests.unit.engine.actions.parts import ACTION_ID, INCIDENT_ID, RUN_ID
from tests.unit.executor.fakes import NOW, FakeJournal, Gateway, always

H, U, C, N = HealthState.HEALTHY, HealthState.UNHEALTHY, HealthState.UNCLEAR, HealthState.UNAVAILABLE
STARTED = NOW - timedelta(seconds=20)
LATE = NOW + timedelta(hours=1)


def done(next_started_at: datetime | None = None) -> CarriedOut:
    return CarriedOut(
        action_id=ACTION_ID,
        incident_id=INCIDENT_ID,
        run_id=RUN_ID,
        started_at=STARTED,
        finished_at=NOW,
        next_started_at=next_started_at,
    )


def seconds(value: float) -> datetime:
    return NOW + timedelta(seconds=value)


async def alert_fires() -> bool | None:
    return True


class Watched:
    def __init__(self, gateway: Gateway, action: CarriedOut | None = None) -> None:
        self.now = NOW
        self.gateway = gateway
        self.journal = FakeJournal()
        self.journal.waiting.append(action or done())
        self.watch = self.restarted()

    def restarted(self) -> RecoveryWatch:
        return RecoveryWatch(self.journal, self.gateway.at, lambda: self.now, alert_fires)

    async def at(self, now: datetime) -> Recovery | None:
        self.now = now
        await self.watch.step()
        return self.journal.recoveries[-1][0] if self.journal.recoveries else None


def broken_until(end: datetime, after: HealthState = H) -> Gateway:
    """A look that begins before `end` still counts failures."""
    return Gateway(lambda since, _: U if since < end else after)


@pytest.mark.parametrize(
    ("states", "healthy"),
    [
        ([H], False),
        ([H, H], True),
        ([H, U, H], True),
        ([U, H, H], True),
        ([H, H, U], False),
        ([H, U, U, H], False),
        ([H, C, N], False),
        ([], False),
    ],
)
def test_two_of_the_last_three_looks_must_be_healthy(states: list[HealthState], healthy: bool) -> None:
    assert is_steadily_healthy(states) is healthy


async def test_the_same_rule_decides_before_an_action() -> None:
    assert await is_healthy_now(always(H).at, NOW)
    assert await is_healthy_now(broken_until(seconds(-65)).at, NOW) is False  # only the newest is healthy
    assert await is_healthy_now(always(N).at, NOW) is None


def test_the_looks_begin_15_s_after_the_action_and_end_after_6_minutes() -> None:
    ends = window_ends(done())

    assert (ends[0], ends[-1]) == (seconds(75), seconds(360))
    assert window_ends(done(seconds(80))) == [seconds(75)]
    assert window_ends(done(seconds(30))) == []


async def test_a_repaired_shop_has_recovered_after_two_looks() -> None:
    case = Watched(broken_until(NOW))

    assert await case.at(seconds(84)) is None
    assert not case.gateway.asked  # its first look is not complete
    assert await case.at(seconds(99)) is None
    assert await case.at(seconds(100)) is Recovery.RECOVERED


async def test_a_shop_that_still_fails_after_6_minutes_has_not_recovered() -> None:
    case = Watched(always(U))

    assert await case.at(seconds(369)) is None
    assert await case.at(seconds(370)) is Recovery.NOT_RECOVERED


async def test_without_traffic_it_is_unclear() -> None:
    assert await Watched(always(C)).at(LATE) is Recovery.UNCLEAR


async def test_a_prometheus_that_stays_away_is_given_time_from_when_it_was_missed() -> None:
    case = Watched(always(N))

    assert await case.at(LATE) is None
    assert await case.at(LATE + PATIENCE - timedelta(seconds=1)) is None
    assert await case.at(LATE + PATIENCE) is Recovery.UNCLEAR


async def test_a_prometheus_that_starts_after_the_executor_still_has_the_answer() -> None:
    case = Watched(always(N))
    assert await case.at(LATE) is None

    case.gateway.look_at = broken_until(NOW).look_at

    assert await case.at(LATE + timedelta(seconds=30)) is Recovery.RECOVERED


@pytest.mark.parametrize("before", [C, N, H])
async def test_a_shop_that_was_not_seen_to_fail_is_not_said_to_be_repaired(before: HealthState) -> None:
    case = Watched(Gateway(lambda _, until: before if until <= STARTED else H))

    assert await case.at(LATE) is Recovery.UNCLEAR


async def test_a_shop_that_got_better_just_before_the_action_is_unclear() -> None:
    case = Watched(broken_until(STARTED - timedelta(seconds=40)))

    assert await case.at(LATE) is Recovery.UNCLEAR


async def test_a_restarted_executor_finds_the_same_answer_once() -> None:
    case = Watched(broken_until(NOW))
    await case.at(seconds(90))

    case.watch = case.restarted()
    assert await case.at(LATE) is Recovery.RECOVERED
    await case.at(LATE)

    assert len(case.journal.recoveries) == 1
    assert max(until for _, until in case.gateway.asked) == seconds(90)  # not the time of the restart


async def test_the_next_action_ends_the_time_of_the_one_before() -> None:
    repaired_by_the_next = broken_until(seconds(200))

    case = Watched(repaired_by_the_next, done(seconds(150)))

    assert await case.at(LATE) is Recovery.NOT_RECOVERED


async def test_an_action_without_a_single_look_is_unclear() -> None:
    assert await Watched(always(H), done(seconds(30))).at(seconds(31)) is Recovery.UNCLEAR


async def test_a_prometheus_that_is_away_for_a_moment_is_asked_again() -> None:
    states = {seconds(75): [N, H]}
    case = Watched(Gateway(lambda _, until: U if until <= NOW else (states.get(until) or [H]).pop(0)))

    assert await case.at(seconds(86)) is None
    assert await case.at(seconds(101)) is Recovery.RECOVERED


async def test_an_answer_that_was_not_stored_is_stored_later() -> None:
    case = Watched(broken_until(NOW))
    case.journal.fails["record_recovery"] = DatabaseLostError()

    with pytest.raises(DatabaseLostError):
        await case.at(seconds(100))
    case.gateway.look_at = always(U).look_at  # the shop breaks again, for another reason

    assert await case.at(LATE) is Recovery.RECOVERED


def recovery_rate(failing: float, runs: int = 1500) -> float:
    """How often the rule says "recovered" in 6 minutes of 0.6 checkouts per second."""
    chance = random.Random(4)  # noqa: S311  a simulation
    found = 0
    for _ in range(runs):
        at, served = 15.0, []
        while at < 360:
            at += chance.expovariate(0.6)
            served.append((at, chance.random() < failing))
        states: list[HealthState] = []
        for end in range(75, 361, 15):
            window = [failed for time, failed in served if end - 60 < time <= end]
            share = sum(window) / len(window)
            route = RouteTraffic(route="/checkout", requests=len(window), error_share=share, median_s=0.2)
            states.append(judge([route], NOW, NOW).state)
            if is_steadily_healthy(states):
                found += 1
                break
    return found / runs


def test_a_busy_laptop_does_not_hide_a_recovery_and_a_fault_is_not_taken_for_one() -> None:
    assert recovery_rate(0.06) > 0.93
    assert recovery_rate(0.2) < 0.05
    assert recovery_rate(0.3) < 0.005
