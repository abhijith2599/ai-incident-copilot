"""What is saved while recording, and how a replay answers or refuses."""

from typing import Any
from uuid import uuid4

import pytest

from copilot.engine.llm_gateway.contracts import CallKey, ChatMessage, ChatRequest, Route
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.recorder import InMemoryRecordingStore, RecordingChat, ReplayChat
from copilot.engine.recorder.contracts import RecordedCall
from copilot.engine.recorder.errors import StaleRecordingError
from tests.unit.engine.agent.parts import ScriptedChat
from tests.unit.engine.llm_gateway.requests import KEY, RUN_ID, chat_request, chat_response
from tests.unit.engine.recorder.registry import registry
from tests.unit.engine.recorder.store_contract import SETTINGS, recorded

SECOND = CallKey(run_id=RUN_ID, node="diagnose", seq=3)


def prompt(*contents: str, **changes: Any) -> ChatRequest:
    roles = ("system", "user", "assistant")
    messages = tuple(
        ChatMessage(role=role, content=text) for role, text in zip(roles, contents, strict=False)
    )
    return chat_request(messages=messages, **changes)


async def test_an_answer_is_saved_before_it_is_returned() -> None:
    store = InMemoryRecordingStore(lambda _: True)
    chat = RecordingChat(ScriptedChat(lambda _: "hello"), store, registry())

    response = await chat.complete(KEY, chat_request())

    [call] = await store.load(RUN_ID)
    assert (call.key, call.request, call.response) == (KEY, chat_request(), response)
    assert call.model_settings == registry().model("model-a").settings


async def test_an_error_is_passed_on_and_not_recorded() -> None:
    def fail(_: ChatRequest) -> str:
        raise LlmDeferredError(DeferReason.DAY_LIMIT)

    store = InMemoryRecordingStore(lambda _: True)

    with pytest.raises(LlmDeferredError):
        await RecordingChat(ScriptedChat(fail), store, registry()).complete(KEY, chat_request())

    assert list(await store.load(RUN_ID)) == []


async def test_an_answer_that_cannot_be_saved_is_not_returned() -> None:
    chat = RecordingChat(ScriptedChat(lambda _: "x"), InMemoryRecordingStore(lambda _: False), registry())

    with pytest.raises(ValueError, match="cannot be stored"):
        await chat.complete(KEY, chat_request())


async def test_a_replay_answers_the_same_request_of_any_run() -> None:
    replay = ReplayChat([recorded(RUN_ID)], registry())

    answer = await replay.complete(KEY.model_copy(update={"run_id": uuid4()}), chat_request())

    assert answer == chat_response()
    replay.check_all_used()


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (SECOND, "no answer for diagnose call 3"),
        (KEY.model_copy(update={"node": "other"}), "no answer for other call 1"),
    ],
)
async def test_a_call_that_was_not_recorded_is_refused(key: CallKey, expected: str) -> None:
    with pytest.raises(StaleRecordingError, match=expected):
        await ReplayChat([recorded(RUN_ID)], registry()).complete(key, chat_request())


async def test_an_unused_call_fails_the_replay() -> None:
    replay = ReplayChat([recorded(RUN_ID), recorded(RUN_ID, seq=3)], registry())
    await replay.complete(KEY, chat_request())

    with pytest.raises(StaleRecordingError, match="not asked for: diagnose call 3"):
        replay.check_all_used()


@pytest.mark.parametrize(
    "calls",
    [[recorded(RUN_ID), recorded(RUN_ID)], [recorded(RUN_ID), recorded(uuid4(), seq=2)]],
)
def test_a_replay_holds_each_call_of_one_run_once(calls: list[Any]) -> None:
    with pytest.raises(StaleRecordingError, match="every call once"):
        ReplayChat(calls, registry())


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "model-b"},
        {"model_id": "vendor/model-b"},
        {"max_output_tokens": 100},
        {"max_input_tokens_per_call": 100},
        {"reasoning_effort": "low"},
        {"provider": "nim"},
    ],
)
def test_other_model_settings_fail_the_replay(changes: dict[str, Any]) -> None:
    with pytest.raises(StaleRecordingError, match=r"models\.yaml"):
        ReplayChat([recorded(RUN_ID)], registry(**changes))


def pinned_call(*, pinned: bool = True) -> RecordedCall:
    models = ("model-a",) if pinned else ("model-z", "model-a")
    request = chat_request(route=Route(tier="strong", models=models, pinned=pinned))
    return RecordedCall.of(KEY, request, chat_response(), SETTINGS)


def test_another_pinned_model_fails_the_replay() -> None:
    ReplayChat([pinned_call()], registry("model-a", "model-z"))

    with pytest.raises(StaleRecordingError, match=r"model-a is no longer the first.*record again"):
        ReplayChat([pinned_call()], registry("model-z", "model-a"))


def test_an_unavailable_pinned_model_fails_the_replay() -> None:
    with pytest.raises(StaleRecordingError, match="no longer the first"):
        ReplayChat([pinned_call()], registry(entitled=False))


def test_a_run_with_failover_is_replayed_whatever_the_route_is_now() -> None:
    ReplayChat([pinned_call(pinned=False)], registry("model-a"))


async def difference(before: ChatRequest, after: ChatRequest) -> str:
    call = recorded(RUN_ID)
    call = type(call).of(KEY, before, call.response, call.model_settings)
    with pytest.raises(StaleRecordingError) as error:
        await ReplayChat([call], registry()).complete(KEY, after)
    return str(error.value)


async def test_a_miss_shows_the_message_and_the_first_line_that_differs() -> None:
    before = prompt("Rules.", "first\nsame\nold line\nold tail")
    after = prompt("Rules.", "first\nsame\nnew line\nnew tail")

    shown = await difference(before, after)

    assert 'message 2 (user), line 3: recorded "old line", asked "new line"' in shown
    assert "tail" not in shown and "Rules" not in shown


async def test_a_long_line_is_cut_around_the_difference() -> None:
    before = prompt("a" * 5_000 + "OLD" + "b" * 5_000)
    after = prompt("a" * 5_000 + "NEW" + "b" * 5_000)

    shown = await difference(before, after)

    assert "OLD" in shown and "NEW" in shown
    assert len(shown) < 500


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (prompt("a"), prompt("a", "b"), "message 2 (user) is new"),
        (prompt("a", "b"), prompt("a"), "message 2 (user) is missing"),
        (prompt("a\nb"), prompt("a"), 'line 2: recorded "b", asked no line'),
        (prompt("a"), prompt("a "), 'recorded "a", asked "a "'),
        (chat_request(), chat_request(messages=(ChatMessage(role="system", content="Why?"),)), "role"),
        (chat_request(), chat_request(temperature=1), "differs in: temperature"),
        (
            chat_request(),
            chat_request(json_schema={"type": "array"}, route=Route(tier="fast", models=("m",))),
            "differs in: route, json_schema",
        ),
    ],
)
async def test_a_miss_names_what_differs(before: ChatRequest, after: ChatRequest, expected: str) -> None:
    assert expected in await difference(before, after)


async def test_a_miss_is_harmless_in_a_terminal_and_shows_no_key() -> None:
    key = "gsk_" + "a1" * 20
    shown = await difference(prompt("old"), prompt(f"\x1b[2J\u202e\x00 {key}"))

    assert shown.isprintable() and shown.isascii()
    assert key not in shown


KEY_A = "gsk_" + "a1" * 25
KEY_B = "gsk_" + "a1" * 12 + "b2" * 13


@pytest.mark.parametrize("lead", ["x = ", "y" * 200 + " ", "y" * 5_000 + " Bearer "])
async def test_a_difference_inside_a_key_shows_nothing_of_it(lead: str) -> None:
    shown = await difference(prompt(lead + KEY_A), prompt(lead + KEY_B))

    assert "differs only in a hidden value" in shown
    assert "a1a1" not in shown and "b2b2" not in shown


@pytest.mark.parametrize("width", range(20, 130, 9))
async def test_a_key_at_the_edge_of_the_excerpt_is_not_cut_open(width: int) -> None:
    before = "old" + " " * width + KEY_A
    after = "new" + " " * width + KEY_A

    shown = await difference(prompt(before), prompt(after))

    assert "gsk_" not in shown and "a1a1" not in shown


async def test_a_call_is_answered_once() -> None:
    replay = ReplayChat([recorded(RUN_ID)], registry())
    await replay.complete(KEY, chat_request())

    with pytest.raises(StaleRecordingError, match="diagnose call 1 was asked for twice"):
        await replay.complete(KEY, chat_request())


def schema(*names: str) -> dict[str, Any]:
    return {"type": "object", "properties": {name: {"type": "string"} for name in names}}


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (schema("cause", "claim"), schema("claim", "cause")),
        ({"type": "object", "minimum": 1}, {"type": "object", "minimum": 1.0}),
    ],
)
async def test_a_change_that_compares_equal_is_still_named(
    before: dict[str, Any], after: dict[str, Any]
) -> None:
    shown = await difference(chat_request(json_schema=before), chat_request(json_schema=after))

    assert "differs in: json_schema." in shown


@pytest.mark.parametrize(
    ("key", "request_"),
    [(KEY, chat_request(temperature=1)), (SECOND, chat_request())],
)
async def test_a_real_difference_suggests_recording_again(key: CallKey, request_: ChatRequest) -> None:
    with pytest.raises(StaleRecordingError, match="If the change is intended, record again"):
        await ReplayChat([recorded(RUN_ID)], registry()).complete(key, request_)
