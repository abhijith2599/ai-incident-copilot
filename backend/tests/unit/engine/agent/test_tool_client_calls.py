"""Retries, lost tokens, broken connections, many calls at once and cancelling."""

import asyncio
import json
import logging

import httpx2
import pytest

from copilot.engine.agent.contracts import Evidence, ToolFailure, ToolFailureCode
from copilot.engine.agent.errors import ToolAccessError
from tests.unit.engine.agent.fake_server import GOOD_ID, Body, Reply, Tokens, client_of, error, good, result
from tests.unit.engine.agent.parts import tool_request

ASK = tool_request(service="web", start="2026-12-01T10:00:00Z", end="2026-12-01T10:02:00Z")


def answers(response: httpx2.Response) -> Reply:
    async def reply(_: httpx2.Request, __: Body) -> httpx2.Response:
        return response

    return reply


@pytest.mark.parametrize(("refusals", "tries"), [(2, 3), (9, 3)])
async def test_rate_limited_is_tried_again_a_bounded_number_of_times(refusals: int, tries: int) -> None:
    seen: list[Body] = []

    async def reply(_: httpx2.Request, body: Body) -> httpx2.Response:
        seen.append(body)
        return error(body, "rate_limited") if len(seen) <= refusals else good(body)

    async with client_of(reply) as tools:
        (answer,) = await tools.call_many([ASK])

    assert len(seen) == tries
    if refusals < tries:
        assert isinstance(answer, Evidence)
    else:
        assert answer == ToolFailure(request=ASK, code=ToolFailureCode.RATE_LIMITED)


async def test_the_pause_before_a_retry_is_jittered_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    paused: list[float] = []

    async def note(seconds: float) -> None:
        paused.append(seconds)

    async def reply(_: httpx2.Request, body: Body) -> httpx2.Response:
        return error(body, "rate_limited")

    async with client_of(reply, pauses_s=(1.0,) * 20) as tools:
        monkeypatch.setattr("anyio.sleep", note)
        await tools.call_many([ASK])

    assert len(paused) == 20
    assert all(0.5 <= seconds <= 1.0 for seconds in paused)
    assert len(set(paused)) > 1


async def test_a_refused_token_is_renewed_once_and_the_call_succeeds() -> None:
    tokens, sent = Tokens(), []

    async def reply(request: httpx2.Request, body: Body) -> httpx2.Response:
        sent.append(request.headers["authorization"])
        return httpx2.Response(401) if len(sent) == 1 else good(body)

    async with client_of(reply, tokens) as tools:
        (answer,) = await tools.call_many([ASK])

    assert isinstance(answer, Evidence)
    assert sent == ["Bearer token-0", "Bearer token-1"]


async def test_a_token_refused_twice_stops_the_run_and_is_never_shown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    tokens, sent = Tokens(), []

    async def reply(request: httpx2.Request, body: Body) -> httpx2.Response:
        sent.append(request.headers["authorization"])
        return httpx2.Response(401, json={"error": "invalid_token"})

    async with client_of(reply, tokens) as tools:
        with pytest.raises(ToolAccessError) as raised:
            await tools.call_many([ASK])

    assert (len(sent), tokens.minted) == (2, 1)
    assert "token-" not in caplog.text + str(raised.value) + repr(raised.value)


@pytest.mark.parametrize("failure", [httpx2.ConnectError, httpx2.ConnectTimeout])
async def test_a_server_that_cannot_be_reached_stops_the_run(failure: type[httpx2.TransportError]) -> None:
    async def reply(request: httpx2.Request, _: Body) -> httpx2.Response:
        raise failure("no route", request=request)

    async with client_of(reply) as tools:
        with pytest.raises(ToolAccessError):
            await tools.call_many([ASK, ASK])


@pytest.mark.parametrize("status", [403, 404, 421])
async def test_an_address_without_a_tool_server_stops_the_run(status: int) -> None:
    async with client_of(answers(httpx2.Response(status))) as tools:
        with pytest.raises(ToolAccessError):
            await tools.call_many([ASK])


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (httpx2.ReadError, ToolFailureCode.FAILED),
        (httpx2.RemoteProtocolError, ToolFailureCode.FAILED),
        (httpx2.ReadTimeout, ToolFailureCode.TIMED_OUT),
    ],
)
async def test_one_broken_connection_does_not_touch_the_other_calls(
    failure: type[httpx2.TransportError], code: ToolFailureCode
) -> None:
    async def reply(request: httpx2.Request, body: Body) -> httpx2.Response:
        if body["params"]["name"] == "cpu_cores":
            raise failure("cut", request=request)
        await asyncio.sleep(0.05)
        return good(body)

    other = tool_request("cpu_cores", **ASK.arguments)
    async with client_of(reply) as tools:
        answered = await tools.call_many([ASK, other, ASK])

    assert [type(item) for item in answered] == [Evidence, ToolFailure, Evidence]
    assert answered[1] == ToolFailure(request=other, code=code)


async def test_a_hanging_call_times_out_and_the_others_are_answered() -> None:
    async def reply(_: httpx2.Request, body: Body) -> httpx2.Response:
        if body["params"]["name"] == "cpu_cores":
            await asyncio.Event().wait()
        return good(body)

    other = tool_request("cpu_cores", **ASK.arguments)
    async with client_of(reply, timeout_s=0.3) as tools:
        answered = await asyncio.wait_for(tools.call_many([other, ASK]), 5)

    assert answered[0] == ToolFailure(request=other, code=ToolFailureCode.TIMED_OUT)
    assert isinstance(answered[1], Evidence)


async def test_at_most_three_calls_at_once_and_the_results_in_request_order() -> None:
    running, most = 0, 0

    async def reply(_: httpx2.Request, body: Body) -> httpx2.Response:
        nonlocal running, most
        running += 1
        most = max(most, running)
        number = int(body["params"]["arguments"]["contains"])
        await asyncio.sleep(0.02 * (10 - number))  # the first asked is the last answered
        running -= 1
        return good(body, json.dumps({"status": "ok", "number": number}))

    requests = [tool_request("log_errors", **ASK.arguments, contains=str(n)) for n in range(10)]
    async with client_of(reply) as tools:
        first, second = await asyncio.gather(tools.call_many(requests[:5]), tools.call_many(requests[5:]))

    assert most == 3
    assert [item.request for item in first + second] == requests
    assert [json.loads(item.text)["number"] for item in first + second if isinstance(item, Evidence)] == list(
        range(10)
    )


async def test_cancelling_the_run_cancels_every_call_and_leaves_no_task() -> None:
    started, cancelled = asyncio.Event(), []

    async def reply(_: httpx2.Request, body: Body) -> httpx2.Response:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(body["id"])
            raise
        return good(body)

    before = asyncio.all_tasks()
    async with client_of(reply) as tools:
        run = asyncio.create_task(tools.call_many([ASK] * 5))
        await started.wait()
        await asyncio.sleep(0.05)
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(run, 5)

    assert len(cancelled) == 3  # the other two were never sent
    assert asyncio.all_tasks() == before


async def test_an_answer_that_first_wants_something_from_us_is_refused() -> None:
    async def reply(_: httpx2.Request, body: Body) -> httpx2.Response:
        return result(body, '{"status": "ok"}', f"evidence_id: {GOOD_ID}", kind="input_required")

    async with client_of(reply) as tools:
        [answer] = await tools.call_many([ASK])

    assert isinstance(answer, ToolFailure)
    assert answer.code is ToolFailureCode.INVALID_ANSWER
