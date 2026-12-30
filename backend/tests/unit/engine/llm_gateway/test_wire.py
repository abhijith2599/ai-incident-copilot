from typing import Any

import pytest

from copilot.engine.llm_gateway.wire import WireAnswer, is_same_model, payload, read_answer
from tests.unit.engine.llm_gateway.gateway_parts import model
from tests.unit.engine.llm_gateway.requests import chat_request


def answer(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "gemini-x",
        "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    return body | changes


def test_the_request_asks_for_the_strict_schema() -> None:
    body = payload(model("a"), chat_request())

    assert body == {
        "model": "vendor/a",
        "messages": [{"role": "user", "content": "Why?"}],
        "max_tokens": 100,
        "temperature": 0,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "diagnosis", "strict": True, "schema": {"type": "object"}},
        },
    }


def test_reasoning_is_sent_only_when_it_is_set() -> None:
    assert payload(model("a", reasoning_effort="low"), chat_request())["reasoning_effort"] == "low"


def test_a_complete_answer() -> None:
    assert read_answer(answer()) == WireAnswer("{}", "gemini-x", "stop", 10, 5)


def test_reasoning_that_gemini_leaves_out_of_completion_tokens_is_counted() -> None:
    # discuss.ai.google.dev/t/127400: prompt 9, completion 1, total 103.
    usage = {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 103}

    read = read_answer(answer(usage=usage))

    assert read is not None
    assert (read.input_tokens, read.output_tokens) == (9, 94)


@pytest.mark.parametrize("usage", [None, [], {}, {"prompt_tokens": "9", "completion_tokens": -1}])
def test_odd_usage_is_unknown(usage: Any) -> None:
    read = read_answer(answer(usage=usage))

    assert read is not None
    assert (read.input_tokens, read.output_tokens) == (0, 0)


@pytest.mark.parametrize("message", [{}, {"content": None}, {"content": 3}, {"content": [{"text": "a"}]}])
def test_an_answer_without_text_is_empty(message: dict[str, Any]) -> None:
    read = read_answer({"choices": [{"message": message}]})

    assert read == WireAnswer("", "", "", 0, 0)


@pytest.mark.parametrize(
    "body", [None, [], "x", {}, {"choices": []}, {"choices": [None]}, {"choices": [{"message": None}]}]
)
def test_a_body_without_a_message_is_no_answer(body: Any) -> None:
    assert read_answer(body) is None


def test_labels_are_plain_and_short() -> None:
    read = read_answer(answer(model="a\x1b[31m\n" + "b" * 500))

    assert read is not None
    assert "\x1b" not in read.served_model
    assert len(read.served_model) == 200


@pytest.mark.parametrize(
    ("provider", "model_id", "served", "same"),
    [
        # discuss.ai.google.dev/t/127400 shows the id without prefix; the native API writes "models/".
        ("gemini", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite", True),
        ("gemini", "gemini-3.5-flash-lite", "models/gemini-3.5-flash-lite", True),
        ("gemini", "gemini-3.5-flash-lite", "gemini-3.5-flash", False),
        # console.groq.com/docs/api-reference: the id with its vendor.
        ("groq", "openai/gpt-oss-120b", "openai/gpt-oss-120b", True),
        ("groq", "openai/gpt-oss-120b", "openai/gpt-oss-20b", False),
        ("groq", "openai/gpt-oss-120b", "gpt-oss-120b", False),
        ("groq", "openai/gpt-oss-120b", "", False),
    ],
)
def test_the_served_model_is_compared(provider: str, model_id: str, served: str, same: bool) -> None:
    assert is_same_model(model("a", provider, model_id=model_id), served) is same
