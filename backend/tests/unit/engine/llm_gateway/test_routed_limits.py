import asyncio
from datetime import timedelta

import pytest

from copilot.engine.llm_gateway.contracts import (
    DayExhausted,
    ModelQuota,
    Reservation,
    RetryAt,
    Route,
)
from copilot.engine.llm_gateway.errors import DeferReason
from copilot.engine.llm_gateway.failures import CallFailure, FailureKind
from copilot.engine.llm_gateway.registry import Provider
from copilot.engine.llm_gateway.routed import RunCaps
from copilot.engine.llm_gateway.sizes import estimate_input_tokens
from tests.unit.engine.llm_gateway.gateway_parts import (
    MIDNIGHT,
    NOW,
    model,
    registry,
)
from tests.unit.engine.llm_gateway.requests import KEY, chat_request
from tests.unit.engine.llm_gateway.routed_setup import (
    ANSWER,
    OVERLOADED,
    PINNED,
    REFUSED,
    TIMEOUT,
    Setup,
    limit,
)


async def test_output_is_capped_at_the_limit_of_the_chosen_model() -> None:
    small = model("model-b", "groq", max_output_tokens=20)
    setup = Setup(REFUSED, ANSWER, models=registry(model("model-a"), small))
    request = chat_request(max_output_tokens=100)

    await setup.chat.complete(KEY, request)

    assert [sent.max_output_tokens for _, sent in setup.sender.sent] == [50, 20]
    assert request.max_output_tokens == 100


async def test_a_read_timeout_stays_counted_and_the_retry_reserves_again() -> None:
    setup = Setup(TIMEOUT, ANSWER)

    await setup.ask(route=PINNED)

    assert len(setup.quotas.reserved) == 2
    assert setup.quotas.settled == [15]


async def test_a_day_limit_with_a_short_suggested_delay_is_not_retried() -> None:
    setup = Setup(limit("day_limit", 1))

    error = await setup.stop(route=PINNED)

    assert (error.reason, error.retry_at) == (DeferReason.DAY_LIMIT, MIDNIGHT)
    assert len(setup.sender.sent) == 1
    assert setup.quotas.blocks == [("vendor/model-a", None)]
    assert setup.clock.slept == []


async def test_a_minute_limit_waits_as_long_as_suggested() -> None:
    setup = Setup(limit("minute_limit", 17), ANSWER)

    assert await setup.ask(route=PINNED) == ANSWER
    assert setup.clock.slept == [17]


async def test_a_minute_limit_beyond_the_time_cap_ends_with_the_time_to_come_back() -> None:
    setup = Setup(limit("minute_limit", 50), ANSWER, caps=RunCaps(attempts=5, seconds=40))

    error = await setup.stop(route=PINNED)

    assert (error.reason, error.retry_at) == (DeferReason.ATTEMPTS_USED_UP, NOW + timedelta(seconds=50))
    assert setup.clock.slept == []


async def test_a_429_without_details_is_tried_once_more_after_a_minute() -> None:
    setup = Setup(limit("unknown_limit"))

    error = await setup.stop(route=PINNED)

    assert error.reason is DeferReason.ATTEMPTS_USED_UP
    assert len(setup.sender.sent) == 2
    assert setup.clock.slept == [60]


@pytest.mark.parametrize("failure", [OVERLOADED, TIMEOUT, limit("minute_limit", 1)])
async def test_a_lasting_failure_ends_after_a_bounded_number_of_attempts(failure: CallFailure) -> None:
    setup = Setup(failure)

    error = await setup.stop()

    assert error.reason is DeferReason.ATTEMPTS_USED_UP
    assert setup.sender.models == ["model-a"] * 3 + ["model-b"] * 3


async def test_the_cap_on_attempts_holds_for_the_whole_run() -> None:
    setup = Setup(OVERLOADED, caps=RunCaps(attempts=4, seconds=300))

    await setup.stop(route=PINNED)
    await setup.stop(route=PINNED)

    assert len(setup.sender.sent) == 4


async def test_the_cap_on_time_holds_for_the_whole_run() -> None:
    setup = Setup(ANSWER, takes_s=30, caps=RunCaps(attempts=9, seconds=70))

    await setup.ask()
    await setup.ask()
    await setup.ask()

    assert setup.sender.timeouts == [60, 40, 10]
    assert (await setup.stop()).reason is DeferReason.ATTEMPTS_USED_UP


async def test_the_reservation_holds_the_input_and_the_whole_output() -> None:
    setup = Setup(ANSWER)
    request = chat_request(max_output_tokens=100)

    await setup.chat.complete(KEY, request)

    assert setup.quotas.reserved == [("vendor/model-a", estimate_input_tokens(Provider.GEMINI, request) + 50)]


async def test_an_overloaded_model_gets_growing_pauses() -> None:
    setup = Setup(OVERLOADED)

    await setup.stop(route=PINNED)

    assert setup.clock.slept == [2, 4]


async def test_a_pause_suggested_by_an_overloaded_model_is_kept() -> None:
    setup = Setup(CallFailure(FailureKind.OVERLOADED, 503, 9), ANSWER)

    await setup.ask(route=PINNED)

    assert setup.clock.slept == [9]


async def test_a_pause_beyond_the_time_cap_is_not_started() -> None:
    setup = Setup(CallFailure(FailureKind.OVERLOADED, 503, 36), ANSWER, caps=RunCaps(9, 40))

    assert (await setup.stop(route=PINNED)).reason is DeferReason.ATTEMPTS_USED_UP
    assert setup.clock.slept == []


@pytest.mark.parametrize(("seconds", "sent"), [(4.9, 0), (5, 1)])
async def test_no_attempt_starts_in_the_last_seconds(seconds: float, sent: int) -> None:
    setup = Setup(REFUSED, caps=RunCaps(9, seconds))

    await setup.stop(route=PINNED)

    assert len(setup.sender.sent) == sent


async def test_parallel_calls_share_the_last_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    setup = Setup(ANSWER, caps=RunCaps(attempts=1))
    reserve = setup.quotas.reserve

    async def slowly(quota: ModelQuota, tokens: int) -> Reservation | RetryAt | DayExhausted:
        await asyncio.sleep(0)
        return await reserve(quota, tokens)

    monkeypatch.setattr(setup.quotas, "reserve", slowly)

    await asyncio.gather(*(setup.ask(route=PINNED) for _ in range(4)), return_exceptions=True)

    assert len(setup.sender.sent) == 1


async def test_a_refused_reservation_uses_up_no_attempt() -> None:
    setup = Setup(limit("minute_limit", 3), ANSWER, caps=RunCaps(attempts=2))

    assert await setup.ask(route=PINNED) == ANSWER


async def test_a_day_limit_on_the_last_attempt_keeps_its_reason_and_time() -> None:
    setup = Setup(limit("day_limit"), caps=RunCaps(attempts=1))

    error = await setup.stop(route=PINNED)

    assert (error.reason, error.retry_at) == (DeferReason.DAY_LIMIT, MIDNIGHT)


async def test_a_rolling_day_is_blocked_only_as_long_as_suggested() -> None:
    setup = Setup(limit("day_limit", 410))

    error = await setup.stop(route=Route(tier="strong", models=("model-b",), pinned=True))

    assert (error.reason, error.retry_at) == (DeferReason.DAY_LIMIT, NOW + timedelta(seconds=410))
    assert setup.quotas.blocks == [("vendor/model-b", 410)]
    assert len(setup.sender.sent) == 1


async def test_a_suggested_wait_of_nothing_is_a_second() -> None:
    setup = Setup(limit("minute_limit", 0), ANSWER)

    await setup.ask(route=PINNED)

    assert setup.clock.slept == [1]
