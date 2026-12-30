"""The client on real sockets: a port where nothing listens, and a server that never answers."""

import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from copilot.engine.agent.contracts import ToolFailure, ToolFailureCode
from copilot.engine.agent.errors import ToolAccessError
from copilot.engine.agent.tool_client import open_tools
from tests.unit.engine.agent.fake_server import Tokens
from tests.unit.engine.agent.parts import tool_request

ASK = tool_request(service="web", start="2026-12-01T10:00:00Z", end="2026-12-01T10:02:00Z")


@asynccontextmanager
async def silent_server() -> AsyncIterator[str]:
    """Accepts, reads and never answers."""
    writers: list[asyncio.StreamWriter] = []

    async def accept(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/mcp"
    finally:
        for writer in writers:
            writer.close()
        server.close()


async def test_a_server_that_never_answers_times_out_every_call() -> None:
    async with silent_server() as url, open_tools(url, Tokens(), timeout_s=0.5) as tools:
        answered = await asyncio.wait_for(tools.call_many([ASK] * 4), 10)

    assert answered == [ToolFailure(request=ASK, code=ToolFailureCode.TIMED_OUT)] * 4


def own_tasks() -> set[asyncio.Task[object]]:
    """All tasks but the ones with which Windows accepts connections for the test server."""
    return {task for task in asyncio.all_tasks() if "accept" not in repr(task.get_coro())}


async def test_cancelling_while_the_server_hangs_leaves_no_task() -> None:
    async with silent_server() as url, open_tools(url, Tokens()) as tools:
        before = own_tasks()
        run = asyncio.create_task(tools.call_many([ASK] * 3))
        await asyncio.sleep(0.5)
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(run, 10)

        assert own_tasks() == before


async def test_a_port_where_nothing_listens_stops_the_run() -> None:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{free.getsockname()[1]}/mcp"

    async with open_tools(url, Tokens()) as tools:
        with pytest.raises(ToolAccessError):
            await asyncio.wait_for(tools.call_many([ASK]), 40)
