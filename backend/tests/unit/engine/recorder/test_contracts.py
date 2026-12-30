from typing import Any

import pytest
from pydantic import ValidationError

from copilot.engine.llm_gateway.contracts import ModelSettings
from copilot.engine.recorder.contracts import RecordedCall, Recording
from tests.unit.engine.llm_gateway.requests import KEY, chat_request, chat_response

SETTINGS = ModelSettings.model_validate(
    {
        "provider": "groq",
        "model_id": "vendor/model-a",
        "max_input_tokens_per_call": 100,
        "max_output_tokens": 100,
        "reasoning_effort": None,
    }
)
CALL = RecordedCall.of(KEY, chat_request(), chat_response(), SETTINGS)


def test_a_call_survives_json() -> None:
    assert RecordedCall.model_validate_json(CALL.model_dump_json()) == CALL


@pytest.mark.parametrize(
    ("part", "field", "value"),
    [("request", "schema_name", "other"), ("response", "text", '{"changed": true}')],
)
def test_a_changed_call_cannot_be_loaded(part: str, field: str, value: str) -> None:
    stored: dict[str, Any] = CALL.model_dump(mode="json")
    stored[part][field] = value

    with pytest.raises(ValidationError, match="not the one that was recorded"):
        RecordedCall.model_validate(stored)


def test_a_recording_holds_each_call_once() -> None:
    assert Recording(run={}, report={}, calls=(CALL,)).calls == (CALL,)
    with pytest.raises(ValidationError, match="every call once"):
        Recording(run={}, report={}, calls=(CALL, CALL))
