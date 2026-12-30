from uuid import UUID, uuid4

import pytest

from copilot.engine.llm_gateway import routed
from copilot.engine.llm_gateway.contracts import (
    ChatRequest,
    Route,
)
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.llm_gateway.registry import Provider
from tests.unit.engine.llm_gateway.gateway_parts import (
    MIDNIGHT,
    model,
    registry,
)
from tests.unit.engine.llm_gateway.requests import KEY, chat_request, chat_response
from tests.unit.engine.llm_gateway.routed_setup import ANSWER, PINNED, REFUSED, Setup, limit


async def test_an_answer_is_returned_and_its_real_usage_settled() -> None:
    setup = Setup(ANSWER)

    assert await setup.ask() == ANSWER
    assert setup.sender.models == ["model-a"]
    assert setup.quotas.settled == [15]


@pytest.mark.parametrize(("input_tokens", "output_tokens"), [(0, 0), (0, 5), (9000, 0)])
async def test_without_both_counts_the_estimate_stays(input_tokens: int, output_tokens: int) -> None:
    setup = Setup(chat_response(input_tokens=input_tokens, output_tokens=output_tokens))

    await setup.ask()

    assert setup.quotas.settled == []


async def test_a_failed_settlement_does_not_lose_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    setup = Setup(ANSWER)

    async def fail(_id: UUID, _tokens: int) -> None:
        raise LlmDeferredError(DeferReason.QUOTA_STORE_UNAVAILABLE)

    monkeypatch.setattr(setup.quotas, "settle", fail)

    assert await setup.ask() == ANSWER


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


async def test_the_name_a_provider_gives_is_not_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[object] = []
    monkeypatch.setattr(routed.log, "warning", lambda *args, **fields: logged.append((args, fields)))

    await Setup(chat_response(served_model="free text")).stop(route=PINNED)

    assert "llm_other_model_served" in str(logged)
    assert "free text" not in str(logged)
