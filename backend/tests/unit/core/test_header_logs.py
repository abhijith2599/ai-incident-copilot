"""No setting makes HTTP libraries log response headers. A real socket, because respx replaces httpcore."""

import io
import logging
from collections.abc import Iterator
from typing import Any

import httpx
import httpx2
import pytest

from copilot.core.config import Settings
from copilot.core.logging import configure_logging
from tests.unit.engine.llm_gateway.test_sender import FAKE_KEY, LocalServer

ANSWER = f"HTTP/1.1 500 X\r\nX-Echo: {FAKE_KEY}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
CORES = ("httpcore", "httpcore2")
NAMES = ("", "httpx", "httpx2", *CORES, *(f"{core}.http11" for core in CORES))


@pytest.fixture(autouse=True)
def restored_logging() -> Iterator[None]:
    levels = {name: logging.getLogger(name).level for name in NAMES}
    handlers = list(logging.getLogger().handlers)
    for name in NAMES:  # other tests leave the levels of their own settings behind
        logging.getLogger(name).setLevel(logging.NOTSET)
    yield
    logging.getLogger().handlers[:] = handlers
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


@pytest.mark.parametrize(
    "noisy",
    [
        {},
        dict.fromkeys(("httpx", "httpx2", *CORES), "DEBUG"),
        {f"{core}.http11": "DEBUG" for core in CORES},
    ],
    ids=["left out", "asked for", "a child asked for"],
)
@pytest.mark.parametrize("client", [httpx.AsyncClient, httpx2.AsyncClient])
async def test_a_header_is_never_logged(client: Any, noisy: dict[str, str]) -> None:
    logs = io.StringIO()
    settings = Settings.model_validate({"log_level": "DEBUG", "noisy_loggers": noisy})
    configure_logging(settings, stream=logs)

    async with LocalServer(ANSWER) as server, client(trust_env=False) as http:
        response = await http.get(f"http://127.0.0.1:{server.port}")

    assert response.headers["X-Echo"] == FAKE_KEY
    assert "HTTP Request: GET" in logs.getvalue()  # the log works, and this line is harmless
    assert FAKE_KEY not in logs.getvalue()


def test_a_quieter_level_is_kept() -> None:
    configure_logging(Settings(log_level="DEBUG", noisy_loggers={"httpcore": "ERROR"}))

    assert logging.getLogger("httpcore").level == logging.ERROR
