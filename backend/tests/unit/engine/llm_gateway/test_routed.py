from collections.abc import Iterable
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from copilot.engine.llm_gateway.contracts import ChatRequest, ChatResponse, Route
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.llm_gateway.failures import CallFailure, FailureKind
from copilot.engine.llm_gateway.registry import Provider, Registry
from copilot.engine.llm_gateway.routed import RoutedChat, RunCaps
from tests.unit.engine.llm_gateway.gateway_parts import (
    ALL_PROVIDERS,
    MIDNIGHT,
    NOW,
    FakeClock,
    MemoryQuotas,
    ScriptedSender,
    model,
    registry,
)
from tests.unit.engine.llm_gateway.requests import KEY, chat_request, chat_response

PINNED = Route(tier="strong", models=("model-a",), pinned=True)
ANSWER = chat_response()
OVERLOADED = CallFailure(FailureKind.OVERLOADED, 503)
TIMEOUT = CallFailure(FailureKind.TIMEOUT)
REFUSED = CallFailure(FailureKind.REFUSED, 401)


def limit(kind: str, wait_s: float | None = None) -> CallFailure:
    return CallFailure(FailureKind(kind), 429, wait_s)


class Setup:
    def __init__(
        self,
        *outcomes: ChatResponse | CallFailure,
        models: Registry | None = None,
        takes_s: float = 0,
        keys: Iterable[Provider] = ALL_PROVIDERS,
        caps: RunCaps | None = None,
    ) -> None:
        self.clock = FakeClock()
        self.sender = ScriptedSender(*outcomes, clock=self.clock, takes_s=takes_s, keys=keys)
        self.quotas = MemoryQuotas(self.clock)
        self.chat = RoutedChat(models or registry(), self.sender, self.quotas, caps=caps, clock=self.clock)

    async def ask(self, **changes: Any) -> ChatResponse:
        return await self.chat.complete(KEY, chat_request(**changes))

    async def stop(self, **changes: Any) -> LlmDeferredError:
        with pytest.raises(LlmDeferredError) as caught:
            await self.ask(**changes)
        return caught.value


async def test_an_answer_is_returned_and_its_real_usage_settled() -> None:
    setup = Setup(ANSWER)

    assert await setup.ask() == ANSWER
    assert setup.sender.models == ["model-a"]
    assert setup.quotas.settled == [15]


async def test_without_reported_usage_the_estimate_stays() -> None:
    setup = Setup(chat_response(input_tokens=0, output_tokens=0))

    await setup.ask()

    assert setup.quotas.settled == []


async def test_a_failed_settlement_does_not_lose_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    setup = Setup(ANSWER)

    async def fail(_id: UUID, _tokens: int) -> None:
        raise LlmDeferredError(DeferReason.QUOTA_STORE_UNAVAILABLE)

    monkeypatch.setattr(setup.quotas, "settle", fail)

    assert await setup.ask() == ANSWER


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


async def test_one_client_serves_one_run() -> None:
    setup = Setup(ANSWER)
    await setup.ask()

    with pytest.raises(ValueError, match="one run"):
        await setup.chat.complete(KEY.model_copy(update={"run_id": uuid4()}), chat_request())


async def test_a_refused_request_goes_to_the_next_model_without_a_retry() -> None:
    setup = Setup(REFUSED, ANSWER)

    await setup.ask()

    assert setup.sender.models == ["model-a", "model-b"]


async def test_a_pinned_route_has_no_failover() -> None:
    setup = Setup(REFUSED, ANSWER)

    assert (await setup.stop(route=PINNED)).reason is DeferReason.REQUEST_REFUSED
    assert setup.sender.models == ["model-a"]


@pytest.mark.parametrize("served", ["vendor/other", ""])
async def test_a_pinned_route_accepts_no_other_served_model(served: str) -> None:
    setup = Setup(chat_response(served_model=served))

    assert (await setup.stop(route=PINNED)).reason is DeferReason.OTHER_MODEL_SERVED
    assert setup.quotas.settled == [15]  # it was used, whoever answered


async def test_an_open_route_accepts_another_served_model() -> None:
    assert (await Setup(chat_response(served_model="other")).ask()).served_model == "other"


async def test_models_without_limits_or_key_are_never_called() -> None:
    unknown = model("model-a", limits={"reset_tz": "America/Los_Angeles"})
    setup = Setup(ANSWER, models=registry(unknown, model("model-b", "groq")), keys={Provider.GEMINI})

    assert (await setup.stop(route=PINNED)).reason is DeferReason.LIMITS_UNKNOWN
    keyless = Route(tier="strong", models=("model-b",))
    assert (await setup.stop(route=keyless)).reason is DeferReason.KEY_MISSING
    assert setup.quotas.reserved == []
    assert setup.sender.sent == []


async def test_a_request_too_large_for_one_model_is_not_sent_to_it() -> None:
    narrow = model("model-a", max_input_tokens_per_call=30)
    setup = Setup(ANSWER, models=registry(narrow, model("model-b", "groq")))
    messages: tuple[dict[str, str], ...] = ({"role": "user", "content": "x" * 300},)

    request = ChatRequest.model_validate(chat_request().model_dump() | {"messages": messages})
    await setup.chat.complete(KEY, request)

    assert setup.sender.models == ["model-b"]
    pinned = request.model_copy(update={"route": PINNED})
    with pytest.raises(LlmDeferredError) as caught:
        await setup.chat.complete(KEY, pinned)
    assert caught.value.reason is DeferReason.REQUEST_TOO_LARGE


async def test_the_reason_that_ends_soonest_is_reported() -> None:
    setup = Setup(limit("day_limit"), REFUSED)

    error = await setup.stop()

    assert (error.reason, error.retry_at) == (DeferReason.DAY_LIMIT, MIDNIGHT)


async def test_without_the_store_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    setup = Setup(ANSWER)

    async def fail(*_: object) -> None:
        raise LlmDeferredError(DeferReason.QUOTA_STORE_UNAVAILABLE)

    monkeypatch.setattr(setup.quotas, "reserve", fail)

    assert (await setup.stop()).reason is DeferReason.QUOTA_STORE_UNAVAILABLE
    assert setup.sender.sent == []
