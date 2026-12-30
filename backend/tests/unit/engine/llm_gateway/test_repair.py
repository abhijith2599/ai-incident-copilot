from collections.abc import Sequence
from enum import StrEnum

import pytest
from pydantic import BaseModel, ConfigDict, Field, field_validator

from copilot.engine.llm_gateway.contracts import CallKey, ChatRequest, ChatResponse
from copilot.engine.llm_gateway.errors import AnswerCutOffError, InvalidAnswerError
from copilot.engine.llm_gateway.structured import StructuredChat
from tests.unit.engine.llm_gateway.requests import KEY, chat_request, chat_response


class Colour(StrEnum):
    RED = "red"
    BLUE = "blue"


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: int
    name: str = Field(max_length=5)
    colour: Colour

    @field_validator("number")
    @classmethod
    def _is_positive(cls, value: int) -> int:
        if value < 0:
            raise ValueError("must not be negative")
        return value


GOOD = '{"number": 3, "name": "a", "colour": "red"}'


class Model:
    def __init__(self, *texts: str, last_finish: str = "stop") -> None:
        self.answers = [chat_response(text=text) for text in texts]
        self.answers[-1] = chat_response(text=texts[-1], finish_reason=last_finish)
        self.calls: list[tuple[CallKey, ChatRequest]] = []

    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        self.calls.append((key, request))
        return self.answers[len(self.calls) - 1]


async def ask(model: Model, problems: Sequence[str] = ()) -> Answer:
    left = [problems]
    return await StructuredChat(model).ask(KEY, chat_request(), Answer, lambda _: left.pop() if left else ())


async def repair_text(answer: str) -> str:
    model = Model(answer, GOOD)
    await ask(model)
    return model.calls[1][1].messages[-1].content


@pytest.mark.parametrize("first", ['{"number": ', '{"other": 1}'])
async def test_an_invalid_answer_is_repaired_once_under_the_next_number(first: str) -> None:
    model = Model(first, GOOD)

    assert (await ask(model)).number == 3

    (_, original), (key, repair) = model.calls
    assert key == KEY.for_repair()
    assert repair.messages[:-2] == original.messages
    assert (repair.messages[-2].role, repair.messages[-2].content) == ("assistant", first)
    assert repair.model_copy(update={"messages": original.messages}) == original


async def test_a_problem_found_by_the_check_is_repaired() -> None:
    model = Model(GOOD, GOOD)

    await ask(model, ["cite another id"])

    assert "- cite another id" in model.calls[1][1].messages[-1].content


async def test_a_second_invalid_answer_is_final() -> None:
    model = Model("no", "{}", GOOD)

    with pytest.raises(InvalidAnswerError) as caught:
        await ask(model)

    assert len(model.calls) == 2
    assert caught.value.problems == ("number: is missing", "name: is missing", "colour: is missing")


@pytest.mark.parametrize(("text", "finish"), [("", "stop"), (GOOD, "length")])
async def test_a_cut_repair_is_an_error_of_its_own(text: str, finish: str) -> None:
    model = Model("no", text, last_finish=finish)

    with pytest.raises(AnswerCutOffError):
        await ask(model)


@pytest.mark.parametrize("text", ["", '{"number": 3'])
async def test_a_cut_answer_is_not_repaired(text: str) -> None:
    model = Model(text, last_finish="length")

    with pytest.raises(AnswerCutOffError):
        await ask(model)

    assert len(model.calls) == 1


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ("sorry", "answer: is not valid JSON"),
        ('{"number": "x", "name": "a", "colour": "red"}', "number: does not have the form"),
        ('{"number": -1, "name": "a", "colour": "red"}', "number: must not be negative"),
        ('{"number": 1, "name": "abcdef", "colour": "red"}', "name: must have at most 5 characters"),
        ('{"number": 1, "name": "a", "colour": "EVIL"}', "colour: must be one of 'red' or 'blue'"),
        ('{"number": 1, "name": "a", "colour": "red", "EVIL": 1}', "answer: has a property"),
    ],
)
async def test_problems_are_our_words_and_never_quote_the_answer(answer: str, problem: str) -> None:
    shown = await repair_text(answer)

    assert problem in shown
    assert "EVIL" not in shown


async def test_many_or_long_problems_are_cut() -> None:
    model = Model(GOOD, GOOD)

    await ask(model, ["x" * 5_000] * 50)

    assert len(model.calls[1][1].messages[-1].content) < 3_500


async def test_half_a_surrogate_pair_in_the_answer_can_be_sent_back() -> None:
    model = Model("\ud800", GOOD)

    await ask(model)

    assert model.calls[1][1].messages[-2].content.encode()
