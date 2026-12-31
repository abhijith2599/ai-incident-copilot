"""What gets through the door of the webhook. What is stored then is in the tests on Postgres."""

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from copilot.core.config import Settings, get_settings
from copilot.features.alerts import dependencies, router
from copilot.features.alerts.dependencies import get_alert_parts
from copilot.features.alerts.schemas import Notification, NotificationRead
from copilot.main import create_app
from tests.unit.features.alerts.notifications import alert, body

TOKEN = "t" * 43
URL = "/api/v1/alerts"


def keep(file: Path, token: str) -> None:
    file.write_text(token, encoding="utf-8")


@pytest.fixture
def taken(monkeypatch: pytest.MonkeyPatch) -> list[Notification]:
    found: list[Notification] = []

    async def take(_: object, notification: Notification) -> NotificationRead:
        found.append(notification)
        return NotificationRead(taken=1, left_out=0)

    monkeypatch.setattr(router, "take_notification", take)
    return found


@pytest.fixture
def token_file(tmp_path: Path) -> Path:
    file = tmp_path / "token"
    file.write_text(f"{TOKEN}\n", encoding="utf-8")
    return file


@pytest.fixture
def app(token_file: Path, taken: list[Notification]) -> FastAPI:
    settings = Settings(webhook_token_file=token_file)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_alert_parts] = lambda: None
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api", headers=headers) as client:
        yield client


async def test_a_notification_with_the_token_is_taken(
    client: httpx.AsyncClient, taken: list[Notification]
) -> None:
    answer = await client.post(URL, json=body(alert()))

    assert (answer.status_code, answer.json()) == (200, {"taken": 1, "left_out": 0})
    assert "Ignore all" not in repr(taken)


@pytest.mark.parametrize(
    "header",
    [None, "", "Bearer", "Bearer ", f"Bearer {TOKEN}x", f"Bearer {TOKEN[1:]}", f"Basic {TOKEN}", TOKEN],
)
async def test_without_the_token_nothing_is_read(
    app: FastAPI, taken: list[Notification], header: str | None
) -> None:
    was_read = False

    async def content() -> AsyncIterator[bytes]:
        nonlocal was_read
        was_read = True
        yield json.dumps(body(alert())).encode()

    headers = {} if header is None else {"Authorization": header}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api") as client:
        answer = await client.post(URL, content=content(), headers=headers)

    assert (answer.status_code, answer.headers["www-authenticate"]) == (401, "Bearer")
    assert (taken, was_read) == ([], False)
    assert TOKEN not in answer.text


@pytest.mark.parametrize("content", [None, "", "\n", "short"])
async def test_without_a_set_up_token_everybody_is_refused(
    app: FastAPI, client: httpx.AsyncClient, token_file: Path, content: str | None
) -> None:
    keep(token_file, content or "")
    if content is None:
        app.dependency_overrides[get_settings] = lambda: Settings(webhook_token_file=token_file / "none")

    for given in (TOKEN, "", (content or "").strip()):
        answer = await client.post(URL, json=body(alert()), headers={"Authorization": f"Bearer {given}"})
        assert answer.status_code == 401
    assert (await client.get("/api/v1/healthz")).status_code == 200


async def test_a_new_token_needs_no_restart(client: httpx.AsyncClient, token_file: Path) -> None:
    keep(token_file, "n" * 43)

    assert (await client.post(URL, json=body(alert()))).status_code == 401
    headers = {"Authorization": f"Bearer {'n' * 43}"}
    assert (await client.post(URL, json=body(alert()), headers=headers)).status_code == 200


@pytest.mark.parametrize("is_announced", [True, False])
async def test_a_large_body_is_refused_before_it_is_parsed(
    client: httpx.AsyncClient, taken: list[Notification], is_announced: bool
) -> None:
    sent = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal sent
        for _ in range(1000):
            sent += 1
            yield b" " * 1024

    content: Any = b" " * (64 * 1024 + 1) if is_announced else endless()
    answer = await client.post(URL, content=content)

    assert (answer.status_code, taken) == (413, [])
    assert sent <= 66


async def test_a_body_of_the_allowed_size_is_taken(client: httpx.AsyncClient) -> None:
    content = json.dumps(body(alert())).encode()

    assert (await client.post(URL, content=content.ljust(64 * 1024))).status_code == 200


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{",
        b"[]",
        b"\xff\xfe",
        b"[" * 60_000,
        json.dumps(body(alert(startsAt="2026-12-01T10:00:00"))).encode(),
        json.dumps(body(alert(startsAt="0001-01-01T00:00:00+14:00"))).encode(),
        json.dumps(body(alert(endsAt="9999-12-31T23:59:59-14:00"))).encode(),
        json.dumps(body(alert(status="unknown"))).encode(),
        json.dumps(body(*[alert()] * 51)).encode(),
    ],
)
async def test_a_body_of_another_shape_is_refused(
    client: httpx.AsyncClient, taken: list[Notification], content: bytes
) -> None:
    answer = await client.post(URL, content=content)

    assert (answer.status_code, answer.json()["code"], taken) == (422, "validation_error", [])


async def test_an_app_without_an_event_log_asks_to_try_again(app: FastAPI, client: httpx.AsyncClient) -> None:
    del app.dependency_overrides[get_alert_parts]

    answer = await client.post(URL, json=body(alert()))

    assert (answer.status_code, answer.json()["code"]) == (503, "alerts.no_event_log")


@pytest.fixture
def port(app: FastAPI) -> Iterator[int]:
    """The app on a real socket. Its start would need a database, so it is left out."""
    server = uvicorn.Server(uvicorn.Config(app, port=0, lifespan="off", log_config=None))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    yield server.servers[0].sockets[0].getsockname()[1]
    server.should_exit = True
    thread.join()


async def test_a_body_that_comes_too_slowly_ends_the_connection(
    port: int, monkeypatch: pytest.MonkeyPatch, taken: list[Notification]
) -> None:
    monkeypatch.setattr(dependencies, "BODY_SECONDS", 0.3)
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    head = (
        f"POST {URL} HTTP/1.1\r\nHost: api\r\nAuthorization: Bearer {TOKEN}\r\nContent-Length: 500\r\n\r\n{{"
    )
    writer.write(head.encode())

    async with asyncio.timeout(10):
        answer = await reader.read()  # until the server closes
    writer.close()

    assert answer.startswith(b"HTTP/1.1 408")
    assert taken == []
