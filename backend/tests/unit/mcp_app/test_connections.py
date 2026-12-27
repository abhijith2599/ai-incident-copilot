"""A real server on a loopback port: a connection that does not finish its request is closed."""

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest
import uvicorn

from copilot.engine.mcp_server.auth import ensure_key_pair
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from copilot.mcp_app import MAX_CONNECTIONS, create_mcp_app, server_config
from tests.unit.engine.mcp_server.access.harness import modern
from tests.unit.mcp_app.harness import WINDOW, Served, Store, settings_in

DEADLINE_S = 1.0
IDLE = MAX_CONNECTIONS + 6
PIPELINED = 100_000
HOST = "127.0.0.1:8100"
HEALTH = f"GET /healthz HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode()
HALF_HEADERS = f"POST /mcp HTTP/1.1\r\nHost: {HOST}\r\nContent-".encode()
LOGS = {"name": "log_errors", "arguments": {"service": "payments", **WINDOW}}
Connection = tuple[asyncio.StreamReader, asyncio.StreamWriter]


@pytest.fixture(autouse=True)
def short_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("copilot.request_deadline.REQUEST_DEADLINE_S", DEADLINE_S)
    monkeypatch.setattr("copilot.request_deadline.WRITE_STALL_S", DEADLINE_S, raising=False)


@asynccontextmanager
async def listening(tmp_path: Path) -> AsyncIterator[tuple[Served, int, uvicorn.Server]]:
    """The server as `main` runs it, on a free port."""
    settings = settings_in(tmp_path)
    app = create_mcp_app(settings, Store().as_store())
    config = server_config(app, settings)
    config.port = 0
    server = uvicorn.Server(config)
    serving = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110  # uvicorn has no event to wait for
        await asyncio.sleep(0.02)
    key = ensure_key_pair(settings.mcp_private_key_file, settings.mcp_public_key_file)
    try:
        # The store of this object is unused: only its tokens are.
        yield Served(app, Store(), key), server.servers[0].sockets[0].getsockname()[1], server
    finally:
        server.should_exit = True
        server.force_exit = True
        await serving


async def connect(port: int, sent: bytes = b"") -> Connection:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(sent)
    return reader, writer


async def closed_by_server(connection: Connection, within_s: float = 1.0) -> bool:
    """True when the server ends the connection, after whatever it still sends."""
    try:
        async with asyncio.timeout(within_s):
            while await connection[0].read(4096):
                pass
    except TimeoutError:
        return False
    except ConnectionError:
        pass
    return True


async def healthy(port: int) -> bool:
    reader, writer = await connect(port, HEALTH)
    answer = await reader.readuntil(b"}")
    writer.close()
    return answer.startswith(b"HTTP/1.1 200")


def request_headers(bearer: str) -> dict[str, str]:
    _, headers = modern("tools/call", LOGS)
    return headers | {
        "host": HOST,
        "authorization": f"Bearer {bearer}",
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
    }


def post_head(bearer: str, length: int) -> bytes:
    headers = request_headers(bearer) | {"content-length": str(length)}
    lines = "".join(f"{name}: {value}\r\n" for name, value in headers.items())
    return f"POST /mcp HTTP/1.1\r\n{lines}\r\n".encode()


async def trickle(writer: asyncio.StreamWriter) -> None:
    """A body that never gets complete, one byte at a time."""
    with contextlib.suppress(ConnectionError):
        while not writer.is_closing():
            writer.write(b" ")
            await writer.drain()
            await asyncio.sleep(DEADLINE_S / 5)


async def call(served: Served, port: int) -> int:
    body, _ = modern("tools/call", LOGS)
    url = f"http://127.0.0.1:{port}/mcp"
    async with httpx2.AsyncClient(timeout=10) as http:
        response = await http.post(url, json=body, headers=request_headers(served.token()))
    return response.status_code


async def test_unfinished_requests_do_not_keep_the_server_busy(tmp_path: Path) -> None:
    async with listening(tmp_path) as (served, port, _):
        kept_alive = await connect(port, HEALTH)
        await kept_alive[0].readuntil(b'{"status":"ok"}')
        kept_alive[1].write(HALF_HEADERS)
        slow = await connect(port, post_head(served.token(), 1000))
        sending = asyncio.create_task(trickle(slow[1]))
        stuck = [await connect(port, HALF_HEADERS) for _ in range(5)]
        stuck += [await connect(port) for _ in range(IDLE)]
        await asyncio.sleep(DEADLINE_S + 0.5)

        ended = await asyncio.gather(*(closed_by_server(one) for one in [kept_alive, slow, *stuck]))
        sending.cancel()

        assert ended.count(False) == 0
        assert await healthy(port)
        assert await call(served, port) == 200


@pytest.fixture
def slow_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool that takes longer than both deadlines."""
    read = SnapshotProvider.log_examples

    async def slow(self: SnapshotProvider, *args: object) -> object:
        await asyncio.sleep(2 * DEADLINE_S)
        return await read(self, *args)  # type: ignore[arg-type]  # passed through unchanged

    monkeypatch.setattr(SnapshotProvider, "log_examples", slow)


@pytest.mark.usefixtures("slow_tool")
async def test_an_answer_that_takes_longer_than_the_deadline_is_not_cut(tmp_path: Path) -> None:
    async with listening(tmp_path) as (served, port, _):
        assert await call(served, port) == 200


@pytest.mark.usefixtures("slow_tool")
async def test_a_client_that_caught_up_with_reading_is_not_disconnected(tmp_path: Path) -> None:
    async with listening(tmp_path) as (served, port, server):
        calling = asyncio.create_task(call(served, port))
        while not server.server_state.connections:  # noqa: ASYNC110  # uvicorn has no event
            await asyncio.sleep(0.01)
        (connection,) = server.server_state.connections
        connection.pause_writing()  # as asyncio does when the send buffer is full, and has emptied again
        connection.resume_writing()

        assert await calling == 200


async def test_a_refused_request_does_not_keep_its_connection_by_sending_on(tmp_path: Path) -> None:
    async with listening(tmp_path) as (_, port, _):
        refused = await connect(port, post_head("not-a-token", 1000))
        assert (await refused[0].readuntil(b"\r\n")).startswith(b"HTTP/1.1 401")
        sending = asyncio.create_task(trickle(refused[1]))

        assert await closed_by_server(refused, DEADLINE_S + 1)
        sending.cancel()


async def test_a_connection_between_requests_is_closed(tmp_path: Path) -> None:
    async with listening(tmp_path) as (_, port, _):
        idle = await connect(port, HEALTH)
        await idle[0].readuntil(b'{"status":"ok"}')

        assert await closed_by_server(idle, DEADLINE_S + 1)


async def test_a_client_that_reads_nothing_is_disconnected(tmp_path: Path) -> None:
    async with listening(tmp_path) as (_, port, server):
        deaf = socket.socket()
        deaf.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        deaf.setblocking(False)
        loop = asyncio.get_running_loop()
        await loop.sock_connect(deaf, ("127.0.0.1", port))
        # Far more answers than the socket buffers hold, so the server ends up waiting in a write.
        sending = asyncio.create_task(loop.sock_sendall(deaf, HEALTH * PIPELINED))
        try:
            async with asyncio.timeout(60):
                while not server.server_state.connections:  # noqa: ASYNC110  # uvicorn has no event
                    await asyncio.sleep(0.01)
                # Without reading: that would let the server write again.
                while server.server_state.connections:  # noqa: ASYNC110
                    await asyncio.sleep(0.1)
        finally:
            sending.cancel()
            with contextlib.suppress(asyncio.CancelledError, OSError):
                await sending
            deaf.close()
