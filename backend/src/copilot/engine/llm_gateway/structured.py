"""Turns a model's raw text into a checked answer."""

from typing import Any, Final

from pydantic import BaseModel, ValidationError

from copilot.common.text import plain_text
from copilot.engine.llm_gateway.contracts import (
    FINISH_LENGTH,
    CallKey,
    ChatClient,
    ChatMessage,
    ChatRequest,
    ChatResponse,
    Check,
)
from copilot.engine.llm_gateway.errors import AnswerCutOffError, InvalidAnswerError

_MAX_PROBLEMS_SHOWN: Final = 10
_MAX_PROBLEM_CHARS: Final = 300
_REPAIR: Final = "Your answer was not accepted:\n{problems}\nAnswer again with the complete, corrected JSON."
_WRONG_FORM: Final = "does not have the form that the schema asks for"
# In our own words: the library's texts can change with a version, and with them every recorded request.
_WORDS: Final = {
    "json_invalid": "is not valid JSON",
    "missing": "is missing",
    "extra_forbidden": "has a property that the schema does not know",
    "enum": "must be one of {expected}",
    "literal_error": "must be one of {expected}",
    "string_too_long": "must have at most {max_length} characters",
    "string_too_short": "must have at least {min_length} characters",
    "too_long": "must have at most {max_length} entries",
    "too_short": "must have at least {min_length} entries",
    "value_error": "{error}",  # raised by a validator of ours
}


class StructuredChat:
    """A `StructuredLlm` on top of any `ChatClient`."""

    def __init__(self, client: ChatClient) -> None:
        """Ask through `client`."""
        self._client = client

    async def ask[T: BaseModel](self, key: CallKey, request: ChatRequest, out: type[T], check: Check[T]) -> T:
        """See `StructuredLlm.ask`."""
        response = await self._client.complete(key, request)
        answer, problems = _read(response, out, check)
        if answer is None:
            repair = _repair_request(request, response.text, problems)
            answer, problems = _read(await self._client.complete(key.for_repair(), repair), out, check)
        if answer is None:
            raise InvalidAnswerError(problems)
        return answer


def _read[T: BaseModel](response: ChatResponse, out: type[T], check: Check[T]) -> tuple[T | None, list[str]]:
    """The valid answer, or None and what is wrong with it."""
    if response.finish_reason == FINISH_LENGTH or not response.text.strip():
        raise AnswerCutOffError
    try:
        answer = out.model_validate_json(response.text)
    except ValidationError as error:
        return None, [_problem(dict(item)) for item in error.errors(include_url=False, include_input=False)]
    problems = [_cleaned(problem) for problem in check(answer)]
    return (None if problems else answer), problems


def _repair_request(request: ChatRequest, answer: str, problems: list[str]) -> ChatRequest:
    listed = "\n".join(f"- {problem}" for problem in problems[:_MAX_PROBLEMS_SHOWN])
    sendable = answer.encode("utf-8", errors="replace").decode()  # half a surrogate pair is refused
    repair = (
        ChatMessage(role="assistant", content=sendable),
        ChatMessage(role="user", content=_REPAIR.format(problems=listed)),
    )
    return request.model_copy(update={"messages": (*request.messages, *repair)})


def _problem(item: dict[str, Any]) -> str:  # Any: an error entry of the library
    kind, place = item["type"], item["loc"]
    if kind == "extra_forbidden":
        place = place[:-1]  # the last part is a name that the model made up
    words = _WORDS.get(kind, _WRONG_FORM).format(**item.get("ctx", {}))
    return _cleaned(f"{'.'.join(map(str, place)) or 'answer'}: {words}")


def _cleaned(problem: str) -> str:
    return plain_text(problem)[:_MAX_PROBLEM_CHARS]
