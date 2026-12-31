"""The OpenAI-compatible format: what is sent, and which fields of an answer are taken over."""

from typing import Any, Final, NamedTuple

from copilot.common.text import plain_text
from copilot.engine.llm_gateway.contracts import ChatRequest
from copilot.engine.llm_gateway.registry import ModelSpec, Provider

_MAX_LABEL_CHARS: Final = 200
_MAX_TOKEN_COUNT: Final = 10**9  # more is no count, and might not fit the database
_GEMINI_PREFIX: Final = "models/"


class WireAnswer(NamedTuple):
    """The fields taken from an answer. Nothing else of it is kept."""

    text: str
    served_model: str
    finish_reason: str
    input_tokens: int
    output_tokens: int


# Any: JSON for a foreign service.
def payload(spec: ModelSpec, request: ChatRequest) -> dict[str, Any]:
    """The body of the request to `spec`."""
    messages = [message.model_dump() for message in request.messages]
    if spec.tier == "classifier":  # it answers with a score and takes no other field
        return {"model": spec.model_id, "messages": messages}
    body: dict[str, Any] = {
        "model": spec.model_id,
        "messages": messages,
        # Deprecated at Groq in favour of `max_completion_tokens`, but the one name all four accept. It
        # limits reasoning and answer together.
        "max_tokens": request.max_output_tokens,
        "temperature": request.temperature,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": request.schema_name, "strict": True, "schema": request.json_schema},
        },
    }
    if spec.reasoning_effort is not None:
        body["reasoning_effort"] = spec.reasoning_effort
    return body


def read_answer(body: Any) -> WireAnswer | None:
    """The answer in `body`, or None if there is none. A missing or odd field becomes empty or 0."""
    choices = body.get("choices") if isinstance(body, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else None
    message = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(choice, dict) or not isinstance(message, dict):
        return None
    text = message.get("content")
    input_tokens, output_tokens = _usage(body.get("usage"))
    return WireAnswer(
        text=text if isinstance(text, str) else "",
        served_model=_label(body.get("model")),
        finish_reason=_label(choice.get("finish_reason")),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def is_same_model(spec: ModelSpec, served_model: str) -> bool:
    """Whether the provider says that the requested model answered.

    Groq repeats the id it was given. So does Gemini, whose own API writes it with a prefix.
    """
    if spec.provider is Provider.GEMINI:
        return served_model.removeprefix(_GEMINI_PREFIX) == spec.model_id.removeprefix(_GEMINI_PREFIX)
    return served_model == spec.model_id


def _label(value: Any) -> str:
    return plain_text(value)[:_MAX_LABEL_CHARS] if isinstance(value, str) else ""


def _usage(usage: Any) -> tuple[int, int]:
    counts = usage if isinstance(usage, dict) else {}
    prompt, completion, total = (
        _count(counts.get(name)) for name in ("prompt_tokens", "completion_tokens", "total_tokens")
    )
    # Gemini leaves its reasoning out of `completion_tokens`, but not out of the total.
    return prompt, max(completion, total - prompt if prompt else 0)


def _count(value: Any) -> int:
    is_count = isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _MAX_TOKEN_COUNT
    return value if is_count else 0
