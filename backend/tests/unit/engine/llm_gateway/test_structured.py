import pytest
from pydantic import BaseModel

from copilot.engine.llm_gateway.contracts import CallKey, ChatRequest, ChatResponse
from copilot.engine.llm_gateway.errors import AnswerCutOffError, InvalidAnswerError
from copilot.engine.llm_gateway.structured import StructuredChat
from tests.unit.engine.llm_gateway.requests import KEY, chat_request, chat_response


class Answer(BaseModel):
    number: int


class OneAnswer:
    def __init__(self, response: ChatResponse) -> None:
        self.response = response

    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        return self.response


async def ask(response: ChatResponse, problems: tuple[str, ...] = ()) -> Answer:
    return await StructuredChat(OneAnswer(response)).ask(KEY, chat_request(), Answer, lambda _: problems)


async def test_a_valid_answer_is_parsed() -> None:
    assert await ask(chat_response(text='{"number": 3}')) == Answer(number=3)


@pytest.mark.parametrize(
    "response",
    [
        chat_response(text=""),
        chat_response(text=" \n"),
        chat_response(text='{"number": 3}', finish_reason="length"),
    ],
)
async def test_an_empty_or_cut_answer_is_an_error_of_its_own(response: ChatResponse) -> None:
    with pytest.raises(AnswerCutOffError):
        await ask(response)


@pytest.mark.parametrize("text", ['{"number": ', '{"other": 1}', "sorry"])
async def test_an_answer_of_another_form_is_invalid(text: str) -> None:
    with pytest.raises(InvalidAnswerError) as caught:
        await ask(chat_response(text=text))

    assert caught.value.problems


async def test_problems_of_the_check_are_kept() -> None:
    with pytest.raises(InvalidAnswerError) as caught:
        await ask(chat_response(text='{"number": 3}'), ("too small",))

    assert caught.value.problems == ("too small",)
