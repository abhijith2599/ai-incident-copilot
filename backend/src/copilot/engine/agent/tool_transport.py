"""What a call to the tool server may bring back, and what of it may reach the log.

The SDK keeps whatever a server sends, follows redirects, reconnects streams and quotes answers in its own
log lines. Each of these is limited here, for the agent's calls only.
"""

import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final, cast

import httpx2

from copilot.engine.agent.contracts import ToolFailureCode

# The server promises 6,000 characters in an answer; escaped and framed that stays far below this.
MAX_RESPONSE_BYTES: Final = 128 * 1024
_calling: ContextVar[bool] = ContextVar("calling_tools", default=False)


class _RefusedError(httpx2.TransportError):
    """A kind of error that the SDK takes as a failed request and does not log with a traceback."""


class _OwnCallsFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _calling.get()


# These quote answers and headers, which anyone who can write a log line or a commit can influence.
for _name in ("mcp.client.streamable_http", "mcp.client.client", "client", "mcp.shared.jsonrpc_dispatcher"):
    logging.getLogger(_name).addFilter(_OwnCallsFilter())


@contextmanager
def private_logs() -> Iterator[None]:
    """Keep the SDK quiet for the calls made in this block, and in the tasks started by it."""
    token = _calling.set(True)
    try:
        yield
    finally:
        _calling.reset(token)


class ObservedTransport(httpx2.AsyncBaseTransport):
    """One POST, its answer read up to a limit; notes what the SDK does not tell.

    Closing it leaves the shared transport open.
    """

    def __init__(self, shared: httpx2.AsyncBaseTransport) -> None:
        """Observe one call on `shared`."""
        self._shared = shared
        self.status: int | None = None
        self.failure: type[Exception] | None = None  # why nothing came back
        self.refused: ToolFailureCode | None = None  # why what came back was not taken

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Send a POST; raise a transport error for anything that is not taken."""
        # The SDK would reconnect a broken stream with GET, as often as the server tells it to.
        if request.method != "POST":
            raise _RefusedError("only POST is sent", request=request)
        request.headers["accept-encoding"] = "identity"  # a small answer could unpack to any size
        try:
            response = await self._shared.handle_async_request(request)
        except Exception as error:
            self.failure = type(error)
            raise
        self.status = response.status_code
        if response.is_redirect or httpx2.codes.is_redirect(response.status_code):
            await self._refuse(response, request, ToolFailureCode.FAILED)
        if "content-encoding" in response.headers:
            await self._refuse(response, request, ToolFailureCode.INVALID_ANSWER)
        body = _LimitedStream(cast(httpx2.AsyncByteStream, response.stream), self, request)
        return httpx2.Response(
            response.status_code, headers=response.headers, stream=body, extensions=response.extensions
        )

    async def _refuse(
        self, response: httpx2.Response, request: httpx2.Request, code: ToolFailureCode
    ) -> None:
        self.refused = code
        await response.aclose()
        raise _RefusedError("answer refused", request=request)


class _LimitedStream(httpx2.AsyncByteStream):
    def __init__(
        self, body: httpx2.AsyncByteStream, seen: ObservedTransport, request: httpx2.Request
    ) -> None:
        self._body = body
        self._seen = seen
        self._request = request

    async def __aiter__(self) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in self._body:
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                self._seen.refused = ToolFailureCode.INVALID_ANSWER
                raise _RefusedError("answer too large", request=self._request)
            yield chunk

    async def aclose(self) -> None:
        await self._body.aclose()
