from typing import Any

import pytest
from pydantic import ValidationError

from copilot.engine.llm_gateway.contracts import CallKey, ChatMessage, ChatRequest, Route
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from tests.unit.engine.llm_gateway.requests import KEY, RUN_ID, chat_request, chat_response


@pytest.mark.parametrize(
    "change",
    [
        {"route": Route(tier="strong", models=("model-a",))},
        {"route": Route(tier="strong", models=("model-b", "model-a"))},
        {"messages": (ChatMessage(role="user", content="Why? "),)},
        {"messages": (ChatMessage(role="system", content="Why?"),)},
        {"schema_name": "other"},
        {"json_schema": {"type": "string"}},
        {"max_output_tokens": 101},
        {"temperature": 0.1},
    ],
)
def test_every_field_of_a_request_changes_its_hash(change: dict[str, Any]) -> None:
    assert chat_request(**change).sha256() != chat_request().sha256()


def test_a_request_keeps_its_hash_through_json() -> None:
    request = chat_request(messages=(ChatMessage(role="user", content="\x00 é"),))

    assert ChatRequest.model_validate_json(request.model_dump_json()).sha256() == request.sha256()


@pytest.mark.parametrize("change", [{"text": "{} "}, {"finish_reason": "length"}, {"output_tokens": 6}])
def test_a_changed_answer_has_another_hash(change: dict[str, Any]) -> None:
    assert chat_response(**change).sha256() != chat_response().sha256()


def test_repair_takes_the_next_number() -> None:
    assert KEY.for_repair() == CallKey(run_id=RUN_ID, node="diagnose", seq=2)


def test_a_pinned_route_has_one_model() -> None:
    with pytest.raises(ValidationError, match="exactly one model"):
        Route(tier="strong", models=("model-a", "model-b"), pinned=True)


def test_a_deferred_error_says_why() -> None:
    error = LlmDeferredError(DeferReason.DAY_LIMIT)

    assert error.code == "llm.deferred"
    assert "day_limit" in str(error)
