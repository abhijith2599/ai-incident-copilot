"""Turns a model's raw text into a checked answer."""

from pydantic import BaseModel, ValidationError

from copilot.engine.llm_gateway.contracts import FINISH_LENGTH, CallKey, ChatClient, ChatRequest, Check
from copilot.engine.llm_gateway.errors import AnswerCutOffError, InvalidAnswerError


class StructuredChat:
    """A `StructuredLlm` on top of any `ChatClient`. It does not repair yet: the first problem is final."""

    def __init__(self, client: ChatClient) -> None:
        """Ask through `client`."""
        self._client = client

    async def ask[T: BaseModel](self, key: CallKey, request: ChatRequest, out: type[T], check: Check[T]) -> T:
        """See `StructuredLlm.ask`."""
        response = await self._client.complete(key, request)
        if response.finish_reason == FINISH_LENGTH or not response.text.strip():
            raise AnswerCutOffError
        try:
            answer = out.model_validate_json(response.text)
        except ValidationError as error:
            raise InvalidAnswerError(_problems(error)) from None
        if problems := check(answer):
            raise InvalidAnswerError(list(problems))
        return answer


def _problems(error: ValidationError) -> list[str]:
    details = error.errors(include_url=False, include_context=False, include_input=False)
    return [f"{'.'.join(map(str, item['loc'])) or 'answer'}: {item['msg']}" for item in details]
