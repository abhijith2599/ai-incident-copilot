"""`EvidenceTools` over MCP: asks the tool server and takes nothing from an answer that it did not promise.

Every call has its own connection state, so that one failed call cannot end another.
"""

import asyncio
import json
import random
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Final

import anyio
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp_types import PARSE_ERROR, REQUEST_TIMEOUT, CallToolRequest, CallToolRequestParams, CallToolResult
from mcp_types.version import LATEST_MODERN_VERSION
from pydantic import ValidationError

from copilot.core.logging import get_logger
from copilot.engine.agent.contracts import (
    MAX_PARALLEL_CALLS,
    Evidence,
    TokenSource,
    ToolFailure,
    ToolFailureCode,
    ToolRequest,
)
from copilot.engine.agent.errors import ToolAccessError
from copilot.engine.mcp_server.contracts import EVIDENCE_ID_PATTERN, DecisionCode

# Above the server's own limit of 30 s for a call, so that its answer can still arrive.
CALL_TIMEOUT_S: Final = 35.0
# Before the second, third, ... try of a `rate_limited` call.
RATE_LIMIT_PAUSES_S: Final = (0.5, 1.0, 2.0, 4.0)
# No service there, or it does not answer to this address; 401 is handled on its own.
_NO_SERVER_STATUS: Final = frozenset({403, 404, 421})
_EVIDENCE_LINE: Final = re.compile(r"evidence_id: (?P<id>\S+)")
_REFUSED: Final = frozenset(code.value for code in DecisionCode) - {
    DecisionCode.ALLOWED.value,
    DecisionCode.RATE_LIMITED.value,
}
log = get_logger(__name__)


class _UnauthorizedError(Exception):
    """The server refused the token."""


class _Observed(httpx2.AsyncBaseTransport):
    """Notes what the SDK does not tell: the HTTP status and why nothing came back.

    Closing it leaves the shared transport open.
    """

    def __init__(self, shared: httpx2.AsyncBaseTransport) -> None:
        self._shared = shared
        self.status: int | None = None
        self.failure: type[Exception] | None = None

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        try:
            response = await self._shared.handle_async_request(request)
        except Exception as error:
            self.failure = type(error)
            raise
        self.status = response.status_code
        return response


@dataclass(frozen=True, slots=True)
class McpEvidenceTools:
    """The tools of one run. Its token source decides which run and which data."""

    url: str
    tokens: TokenSource
    transport: httpx2.AsyncBaseTransport
    seats: asyncio.Semaphore
    timeout_s: float = CALL_TIMEOUT_S
    pauses_s: tuple[float, ...] = RATE_LIMIT_PAUSES_S

    async def call_many(self, requests: Sequence[ToolRequest]) -> list[Evidence | ToolFailure]:
        """One result per request, in the order of the requests.

        Raises:
            ToolAccessError: The server cannot be reached or refuses the token even after a new one.
        """
        try:
            async with asyncio.TaskGroup() as group:
                calls = [group.create_task(self._call(request)) for request in requests]
        except* ToolAccessError:
            raise ToolAccessError from None
        return [call.result() for call in calls]

    async def _call(self, request: ToolRequest) -> Evidence | ToolFailure:
        async with self.seats:
            answer = await self._authorized(request)
            for pause in self.pauses_s:
                if answer is not ToolFailureCode.RATE_LIMITED:
                    break
                # Jitter: parallel runs that were refused together must not come back together.
                await anyio.sleep(pause * (0.5 + random.random() / 2))  # noqa: S311  # no secret
                answer = await self._authorized(request)
        if isinstance(answer, Evidence):
            return answer
        log.warning("tool_call_without_answer", tool=request.tool.value, code=answer.value)
        return ToolFailure(request=request, code=answer)

    async def _authorized(self, request: ToolRequest) -> Evidence | ToolFailureCode:
        """One try, and a second one with a new token if the first was refused."""
        try:
            return await self._attempt(request, self.tokens.token())
        except _UnauthorizedError:
            pass
        try:
            return await self._attempt(request, self.tokens.token(renew=True))
        except _UnauthorizedError:
            raise ToolAccessError from None

    async def _attempt(self, request: ToolRequest, token: str) -> Evidence | ToolFailureCode:
        seen = _Observed(self.transport)
        try:
            with anyio.fail_after(self.timeout_s):
                result = await self._send(request, token, seen)
        except Exception as error:  # whatever one call does, the others go on
            return _failure(error, seen)
        if isinstance(result, Exception):
            return _failure(result, seen)
        return _evidence(request, result)

    async def _send(self, request: ToolRequest, token: str, seen: _Observed) -> CallToolResult | Exception:
        """The result, or what went wrong with the call itself."""
        params = CallToolRequestParams(name=request.tool.value, arguments=request.arguments)
        async with httpx2.AsyncClient(
            transport=seen,
            headers={"authorization": f"Bearer {token}"},
            timeout=self.timeout_s,
            trust_env=False,  # no proxy between the agent and its tools
        ) as http:
            connection = streamable_http_client(self.url, http_client=http, keep_open_on_network_error=True)
            # A fixed version and no `call_tool`: both would cost a request before the call itself.
            async with Client(connection, mode=LATEST_MODERN_VERSION, cache=None) as client:
                try:
                    return await client.session.send_request(
                        CallToolRequest(params=params),
                        CallToolResult,
                        request_read_timeout_seconds=self.timeout_s,
                    )
                # Returned, not raised: leaving the client's task groups would wrap it in an exception group.
                except Exception as error:
                    return error


@asynccontextmanager
async def open_tools(
    url: str,
    tokens: TokenSource,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    timeout_s: float = CALL_TIMEOUT_S,
    pauses_s: tuple[float, ...] = RATE_LIMIT_PAUSES_S,
) -> AsyncIterator[McpEvidenceTools]:
    """The tools of one run for the block. `transport` replaces the network, such as for an app in-process."""
    async with transport or httpx2.AsyncHTTPTransport(trust_env=False) as shared:
        yield McpEvidenceTools(
            url, tokens, shared, asyncio.Semaphore(MAX_PARALLEL_CALLS), timeout_s, pauses_s
        )


def _failure(error: Exception, seen: _Observed) -> ToolFailureCode:
    """What to make of a call without a result. The server's words are read only for their code.

    Raises:
        _UnauthorizedError: The token was refused.
        ToolAccessError: There is no tool server to talk to.
    """
    if seen.status == httpx2.codes.UNAUTHORIZED:
        raise _UnauthorizedError from None
    unreachable = seen.failure in (httpx2.ConnectError, httpx2.ConnectTimeout)
    if unreachable or seen.status in _NO_SERVER_STATUS:
        raise ToolAccessError from None
    timed_out = seen.failure is not None and issubclass(seen.failure, httpx2.TimeoutException)
    if timed_out or isinstance(error, TimeoutError):
        return ToolFailureCode.TIMED_OUT
    if isinstance(error, ValidationError):
        return ToolFailureCode.INVALID_ANSWER
    if not isinstance(error, MCPError):
        log.warning("tool_client_failed", error=type(error).__name__)
        return ToolFailureCode.FAILED
    if error.code == REQUEST_TIMEOUT:
        return ToolFailureCode.TIMED_OUT
    if error.code == PARSE_ERROR:
        return ToolFailureCode.INVALID_ANSWER
    code = error.data.get("code") if isinstance(error.data, dict) else None
    if code == DecisionCode.RATE_LIMITED.value:
        return ToolFailureCode.RATE_LIMITED
    return ToolFailureCode.REFUSED if isinstance(code, str) and code in _REFUSED else ToolFailureCode.FAILED


def _evidence(request: ToolRequest, result: CallToolResult) -> Evidence | ToolFailureCode:
    """The two text blocks the server promises: the answer, and on its own the evidence id.

    The id is never looked for in the answer, which holds logs and code that anyone may have written.
    """
    if result.is_error:
        return ToolFailureCode.FAILED
    texts = [block.text for block in result.content if block.type == "text"]
    match texts:
        case [answer, id_line] if len(result.content) == len(texts):
            pass
        case _:
            return ToolFailureCode.INVALID_ANSWER
    line = _EVIDENCE_LINE.fullmatch(id_line)
    if line is None or not re.fullmatch(EVIDENCE_ID_PATTERN, line["id"]):
        return ToolFailureCode.INVALID_ANSWER
    try:
        status = json.loads(answer)["status"]
        return Evidence(evidence_id=line["id"], request=request, status=status, text=answer)
    # RecursionError: deeply nested JSON. TypeError: JSON that is no object. ValueError: all the rest.
    except (KeyError, TypeError, ValueError, RecursionError):
        return ToolFailureCode.INVALID_ANSWER
