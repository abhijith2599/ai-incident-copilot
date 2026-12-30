"""A tool server that answers whatever a test wants, to see what the client makes of it."""

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2

from copilot.engine.agent.tool_client import McpEvidenceTools, open_tools

URL = "http://127.0.0.1:8100/mcp"
GOOD_ID = "ev_0123456789abcdef"
Body = dict[str, Any]
Reply = Callable[[httpx2.Request, Body], Awaitable[httpx2.Response]]


class Tokens:
    """A `TokenSource` whose tokens say how often a new one was asked for."""

    def __init__(self) -> None:
        self.minted = 0

    def token(self, *, renew: bool = False) -> str:
        self.minted += renew
        return f"token-{self.minted}"


def result(body: Body, *texts: str, is_error: bool = False, kind: str = "complete") -> httpx2.Response:
    content = [{"type": "text", "text": text} for text in texts]
    answer = {"resultType": kind, "content": content, "isError": is_error}
    return httpx2.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": answer})


def good(body: Body, text: str = '{"status": "ok"}') -> httpx2.Response:
    return result(body, text, f"evidence_id: {GOOD_ID}")


def error(body: Body, code: str, message: str = "server words") -> httpx2.Response:
    failure = {"code": -32602, "message": message, "data": {"code": code}}
    return httpx2.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "error": failure})


@asynccontextmanager
async def client_of(
    reply: Reply, tokens: Tokens | None = None, **options: Any
) -> AsyncIterator[McpEvidenceTools]:
    async def handle(request: httpx2.Request) -> httpx2.Response:
        return await reply(request, json.loads(request.content))

    options.setdefault("pauses_s", (0, 0))
    transport = httpx2.MockTransport(handle)
    async with open_tools(URL, tokens or Tokens(), transport=transport, **options) as tools:
        yield tools
