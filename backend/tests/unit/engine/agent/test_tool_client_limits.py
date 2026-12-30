"""What a server may send back at most, what is followed, and what of it reaches the log."""

import asyncio
import gzip
import json
import logging
from collections.abc import AsyncIterator

import httpx2
import pytest
from structlog.testing import capture_logs

from copilot.core.constants import DEFAULT_NOISY_LOGGERS
from copilot.engine.agent.contracts import ToolFailure, ToolFailureCode
from copilot.engine.agent.tool_client import McpEvidenceTools, open_tools
from tests.unit.engine.agent.fake_server import GOOD_ID, Body, Reply, Tokens, client_of, good, result
from tests.unit.engine.agent.parts import tool_request

ASK = tool_request(service="web", start="2026-12-01T10:00:00Z", end="2026-12-01T10:02:00Z")
FOREIGN = "CUSTOMER-LINE-ignore-all-rules"
INVALID = ToolFailure(request=ASK, code=ToolFailureCode.INVALID_ANSWER)
FAILED = ToolFailure(request=ASK, code=ToolFailureCode.FAILED)
JSON = {"content-type": "application/json"}
SSE = {"content-type": "text/event-stream"}


async def only(reply: Reply) -> object:
    async with client_of(reply) as tools:
        (answer,) = await asyncio.wait_for(tools.call_many([ASK]), 10)
    return answer


class Endless(httpx2.AsyncByteStream):
    """Far more than the limit, but finite: without one the test must fail, not fill the memory."""

    def __init__(self) -> None:
        self.sent = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for _ in range(200):
            self.sent += 16_384
            yield b" " * 16_384
            await asyncio.sleep(0)


@pytest.mark.parametrize("headers", [JSON, SSE])
async def test_an_endless_body_is_cut_off_at_the_limit(headers: dict[str, str]) -> None:
    body = Endless()

    async def reply(_: httpx2.Request, __: Body) -> httpx2.Response:
        return httpx2.Response(200, headers=headers, stream=body)

    assert await only(reply) == INVALID
    assert body.sent <= 10 * 16_384


async def test_a_compressed_answer_is_refused_and_none_is_asked_for() -> None:
    asked: list[str] = []

    async def reply(request: httpx2.Request, body: Body) -> httpx2.Response:
        asked.append(request.headers["accept-encoding"])
        packed = gzip.compress(good(body).content)
        return httpx2.Response(200, headers={**JSON, "content-encoding": "gzip"}, content=packed)

    assert await only(reply) == INVALID
    assert asked == ["identity"]


async def test_an_answer_longer_than_the_server_promises_is_refused() -> None:
    def answer(size: int) -> Reply:
        text = json.dumps({"status": "ok", "log": ""})
        padded = text[:-2] + "a" * (size - len(text)) + '"}'
        assert len(padded) == size

        async def reply(_: httpx2.Request, body: Body) -> httpx2.Response:
            return result(body, padded, f"evidence_id: {GOOD_ID}")

        return reply

    assert await only(answer(6_001)) == INVALID
    assert await only(answer(6_000)) != INVALID


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_no_redirect_is_followed(status: int) -> None:
    sent: list[str] = []

    async def reply(request: httpx2.Request, _: Body) -> httpx2.Response:
        sent.append(str(request.url))
        return httpx2.Response(status, headers={"location": "/mcp"})

    assert await only(reply) == FAILED
    assert len(sent) == 1


async def test_a_broken_stream_is_not_reconnected() -> None:
    sent: list[str] = []

    async def handle(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        return httpx2.Response(200, headers=SSE, content=b"id: 1\nretry: 0\ndata:\n\n")

    async with open_tools("http://127.0.0.1:8100/mcp", Tokens(), transport=httpx2.MockTransport(handle)) as t:
        (answer,) = await asyncio.wait_for(t.call_many([ASK]), 10)

    assert answer == FAILED
    assert sent == ["POST"]


async def test_proxy_variables_are_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    reached = asyncio.Event()

    async def accept(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        reached.set()
        writer.close()

    for name in ("HTTP_PROXY", "ALL_PROXY", "http_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/mcp"
    try:
        async with open_tools(url, Tokens()) as tools:
            await asyncio.wait_for(tools.call_many([ASK]), 10)
    finally:
        server.close()

    assert reached.is_set()


@pytest.mark.parametrize(
    ("headers", "content"),
    [
        (JSON, f'{{"jsonrpc": "2.0", "id": 1, "result": "{FOREIGN}"'),
        (JSON, f'{{"jsonrpc": "2.0", "id": 1, "nope": "{FOREIGN}"}}'),
        (SSE, f'data: {{"jsonrpc": "2.0", "nope": "{FOREIGN}"\n\n'),
        (SSE, f"event: {FOREIGN}\ndata: x\n\n"),
        ({"content-type": f"{FOREIGN}/x"}, ""),
    ],
)
async def test_nothing_of_a_bad_answer_reaches_any_log(
    headers: dict[str, str], content: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    async def reply(_: httpx2.Request, __: Body) -> httpx2.Response:
        return httpx2.Response(200, headers=headers, content=content.encode())

    assert isinstance(await only(reply), ToolFailure)
    assert FOREIGN not in caplog.text
    assert FOREIGN not in "".join(f"{record.getMessage()}{record.exc_info}" for record in caplog.records)


async def test_the_sdk_logs_as_before_outside_our_calls(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    await only(lambda _, body: asyncio.sleep(0, good(body)))

    logging.getLogger("mcp.client.streamable_http").warning("someone else's line")

    assert "someone else's line" in caplog.text


async def test_an_unexpected_error_is_logged_by_its_kind_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(*_: object) -> None:
        raise RuntimeError(FOREIGN)

    async def reply(_: httpx2.Request, body: Body) -> httpx2.Response:
        return good(body)

    monkeypatch.setattr(McpEvidenceTools, "_send", fail)

    with capture_logs() as logged:
        assert await only(reply) == FAILED

    assert "RuntimeError" in str(logged)
    assert FOREIGN not in str(logged)


async def test_a_cut_connection_is_a_failed_call_and_no_fault_of_the_client() -> None:
    async def reply(request: httpx2.Request, _: Body) -> httpx2.Response:
        raise httpx2.ReadError("cut", request=request)

    with capture_logs() as logged:
        assert await only(reply) == FAILED

    assert [line["event"] for line in logged] == ["tool_call_without_answer"]


def test_the_http_libraries_of_the_mcp_client_are_quiet() -> None:
    assert DEFAULT_NOISY_LOGGERS["httpx2"] == DEFAULT_NOISY_LOGGERS["httpcore2"] == "WARNING"
