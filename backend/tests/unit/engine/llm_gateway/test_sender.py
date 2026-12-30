import asyncio
import gzip
import json
import logging
import traceback
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from copilot.core.config import Settings
from copilot.core.logging import configure_logging
from copilot.engine.llm_gateway import registry as registry_module
from copilot.engine.llm_gateway.contracts import ChatResponse, Route
from copilot.engine.llm_gateway.errors import LlmDeferredError
from copilot.engine.llm_gateway.failures import CallFailure, FailureKind
from copilot.engine.llm_gateway.registry import Provider
from copilot.engine.llm_gateway.routed import RoutedChat
from copilot.engine.llm_gateway.sender import HttpSender
from tests.unit.engine.llm_gateway.gateway_parts import FakeClock, MemoryQuotas, model, registry
from tests.unit.engine.llm_gateway.provider_errors import GEMINI_DAY
from tests.unit.engine.llm_gateway.requests import KEY, chat_request

# No known shape of a key, so that nothing but this code keeps it out of the logs.
FAKE_KEY = "fake-key-of-no-known-shape"
URL = Provider.GEMINI.chat_completions_url
SPEC = model("model-a")
BODY: dict[str, Any] = {
    "model": SPEC.model_id,
    "choices": [{"finish_reason": "stop", "message": {"content": "{}", "reasoning": "secret thoughts"}}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}


@pytest.fixture
async def sender() -> AsyncIterator[HttpSender]:
    sender = HttpSender({Provider.GEMINI: SecretStr(FAKE_KEY)})
    yield sender
    await sender.close()


async def send(sender: HttpSender, timeout_s: float = 5) -> ChatResponse | CallFailure:
    return await sender.send(SPEC, chat_request(), timeout_s=timeout_s)


@respx.mock
async def test_an_answer_holds_only_the_listed_fields(sender: HttpSender) -> None:
    route = respx.post(URL).respond(200, json=BODY)

    answer = await send(sender)

    assert isinstance(answer, ChatResponse)
    assert answer.model_dump(exclude={"latency_ms"}) == {
        "text": "{}",
        "model": "model-a",
        "served_model": SPEC.model_id,
        "finish_reason": "stop",
        "input_tokens": 10,
        "output_tokens": 5,
    }
    request = route.calls.last.request
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert json.loads(request.content)["model"] == SPEC.model_id


@respx.mock
async def test_half_a_surrogate_pair_can_be_sent(sender: HttpSender) -> None:
    respx.post(URL).respond(200, json=BODY)
    request = chat_request(messages=({"role": "user", "content": "\ud800"},))

    assert isinstance(await sender.send(SPEC, request, timeout_s=5), ChatResponse)


@respx.mock
async def test_a_redirect_is_not_followed(sender: HttpSender) -> None:
    respx.post(URL).respond(307, headers={"Location": "https://elsewhere.test/"})
    elsewhere = respx.route(host="elsewhere.test").respond(200, json=BODY)

    assert await send(sender) == CallFailure(FailureKind.REFUSED, 307)
    assert not elsewhere.called


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        ({"text": "<html>"}, FailureKind.UNREADABLE),
        ({"json": {"error": {"message": "x"}}}, FailureKind.UNREADABLE),
        ({"text": "[" * 100_000}, FailureKind.UNREADABLE),
        ({"content": b"\xff\xfe"}, FailureKind.UNREADABLE),
    ],
)
@respx.mock
async def test_a_success_without_an_answer_is_unreadable(
    sender: HttpSender, answer: dict[str, Any], kind: FailureKind
) -> None:
    respx.post(URL).respond(200, **answer)

    assert await send(sender) == CallFailure(kind, 200)


@pytest.mark.parametrize("status", [200, 429])
@respx.mock
async def test_a_compressed_body_is_not_unpacked(sender: HttpSender, status: int) -> None:
    packed = gzip.compress(json.dumps(BODY if status == 200 else GEMINI_DAY).encode())
    route = respx.post(URL).respond(status, content=packed, headers={"Content-Encoding": "gzip"})

    kind = FailureKind.UNREADABLE if status == 200 else FailureKind.UNKNOWN_LIMIT
    assert await send(sender) == CallFailure(kind, status)
    assert route.calls.last.request.headers["Accept-Encoding"] == "identity"


async def test_a_body_without_end_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    line = b"x" * 99_999 + b"\n"
    async with LocalServer(b"HTTP/1.1 200 OK\r\n\r\n" + line * 100) as server:
        point_gemini_at(server, monkeypatch)
        sender = HttpSender({Provider.GEMINI: SecretStr(FAKE_KEY)})

        assert await send(sender) == CallFailure(FailureKind.UNREADABLE, 200)

        await sender.close()
    assert server.sent_bytes < 100 * len(line)


@pytest.mark.parametrize("key", ["", "two words", "line\nbreak", "quote\u201d"])
async def test_a_key_that_no_header_can_hold_is_no_key(key: str) -> None:
    sender = HttpSender({Provider.GEMINI: SecretStr(key)})

    assert not sender.has_key(Provider.GEMINI)
    await sender.close()


@pytest.fixture
def restored_logging() -> Iterator[None]:
    levels = {name: logging.getLogger(name).level for name in ("", "httpx", "httpcore")}
    handlers = list(logging.getLogger().handlers)
    yield
    logging.getLogger().handlers[:] = handlers
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


class LocalServer:
    """Answers each connection with fixed bytes and keeps what it was sent."""

    def __init__(self, answer: bytes, pause_s: float = 0) -> None:
        self._answer, self._pause_s = answer, pause_s
        self.requests: list[bytes] = []
        self.port = 0
        self.sent_bytes = 0

    async def __aenter__(self) -> "LocalServer":
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_: object) -> None:
        self._server.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.requests.append(await reader.readuntil(b"\r\n\r\n"))
        try:
            for part in self._answer.splitlines(keepends=True):
                writer.write(part)
                await writer.drain()
                self.sent_bytes += len(part)
                await asyncio.sleep(self._pause_s)
        except ConnectionError:
            pass
        finally:
            writer.close()


def point_gemini_at(server: LocalServer, monkeypatch: pytest.MonkeyPatch) -> None:
    endpoint = registry_module._ENDPOINTS[Provider.GEMINI]._replace(
        base_url=f"http://127.0.0.1:{server.port}"
    )
    monkeypatch.setitem(registry_module._ENDPOINTS, Provider.GEMINI, endpoint)


async def test_a_proxy_from_the_environment_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    content = json.dumps(BODY).encode()
    head = f"HTTP/1.1 200 OK\r\nContent-Length: {len(content)}\r\n\r\n".encode()
    async with LocalServer(head + content) as target, LocalServer(b"") as proxy:
        point_gemini_at(target, monkeypatch)
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.port}")
        monkeypatch.setenv("NO_PROXY", "")
        sender = HttpSender({Provider.GEMINI: SecretStr(FAKE_KEY)})

        assert isinstance(await send(sender), ChatResponse)

        await sender.close()
    assert len(target.requests) == 1
    assert proxy.requests == []


async def test_an_answer_that_trickles_in_ends_at_the_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = b"".join(b"X-Filler: 1\r\n" for _ in range(100))
    async with LocalServer(b"HTTP/1.1 200 OK\r\n" + lines, pause_s=0.1) as server:
        point_gemini_at(server, monkeypatch)
        sender = HttpSender({Provider.GEMINI: SecretStr(FAKE_KEY)})

        assert await send(sender, timeout_s=0.5) == CallFailure(FailureKind.TIMEOUT)

        await sender.close()


ERROR_PATHS: dict[str, dict[str, Any]] = {
    "timeout": {"side_effect": httpx.ReadTimeout},
    "unreachable": {"side_effect": httpx.ConnectError},
    "protocol": {"side_effect": httpx.RemoteProtocolError},
    "day": {"return_value": httpx.Response(429, json=GEMINI_DAY)},
    "echo_401": {"return_value": httpx.Response(401, text=f"bad key {FAKE_KEY}")},
    "echo_429": {"return_value": httpx.Response(429, json={"error": {"message": FAKE_KEY}})},
    "echo_500": {"return_value": httpx.Response(500, headers={"X-Echo": FAKE_KEY}, text=FAKE_KEY)},
    "other_model": {"return_value": httpx.Response(200, json=BODY | {"model": "other"})},
    "unreadable": {"return_value": httpx.Response(200, text=FAKE_KEY)},
}


@pytest.mark.parametrize("path", ERROR_PATHS)
@pytest.mark.usefixtures("restored_logging")
@respx.mock
async def test_no_error_path_shows_the_key(
    path: str, sender: HttpSender, capsys: pytest.CaptureFixture[str]
) -> None:
    respx.post(URL).mock(**ERROR_PATHS[path])
    configure_logging(Settings(log_level="DEBUG", noisy_loggers={"httpx": "DEBUG", "httpcore": "DEBUG"}))
    clock = FakeClock()
    chat = RoutedChat(registry(SPEC), sender, MemoryQuotas(clock), clock=clock)
    route = Route(tier="strong", models=("model-a",), pinned=True)

    with pytest.raises(LlmDeferredError) as caught:
        await chat.complete(KEY, chat_request(route=route))

    error = caught.value
    assert error.__cause__ is None
    assert error.__context__ is None
    shown = "".join(traceback.format_exception(error)) + repr(error) + repr(vars(error))
    logged = capsys.readouterr().out
    assert "llm_attempt_failed" in logged or path == "other_model"
    assert FAKE_KEY not in shown + logged + repr(sender) + repr(vars(sender))
