"""The HTTP protocol of the tool server: limits on how long it waits for a client.

Uvicorn has none. A connection that never sends a request stays open for ever, and its keep-alive timeout
ends with the first byte of the next one. Every such connection counts against `limit_concurrency`, so a
client without a token could keep everyone else out. The same holds for a client that sends requests and
never reads the answers: the server waits in the write, with no request awaited.
"""

import asyncio
from typing import Final

from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol

REQUEST_DEADLINE_S: Final = 10.0
WRITE_STALL_S: Final = 10.0


class PipelinedRequestError(Exception):
    """A client did not wait for its answer."""


class RequestDeadlineProtocol(HttpToolsProtocol):
    """Closes a connection whose request is not complete in time, or whose answers are not read.

    The clock runs from the moment a request is awaited: when the connection opens and after each answer. It
    stops once the request is complete, so a slow tool is not cut off. A second clock, independent of the
    first, runs while the transport refuses more data because the client does not take it.
    """

    _deadline: asyncio.TimerHandle | None = None
    _stall: asyncio.TimerHandle | None = None

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]  # as uvicorn
        """Start waiting for the first request."""
        super().connection_made(transport)
        self._watch()

    def on_message_begin(self) -> None:
        """End the connection when a request comes before the last answer has gone out.

        Uvicorn would keep all such requests in memory, without a limit. No MCP client sends them.
        """
        if self.cycle is not None and not self.cycle.response_complete:
            self.transport.abort()
            raise PipelinedRequestError  # makes the parser drop the rest of what has arrived
        super().on_message_begin()

    def on_message_complete(self) -> None:
        """A request has arrived in full."""
        super().on_message_complete()
        self._watch()

    def on_response_complete(self) -> None:
        """An answer has gone out, possibly before its request had arrived in full."""
        super().on_response_complete()
        self._watch()

    def pause_writing(self) -> None:
        """The client has fallen behind; give it a limited time to catch up."""
        super().pause_writing()
        if self._stall is None:
            self._stall = self.loop.call_later(WRITE_STALL_S, self.transport.abort)

    def resume_writing(self) -> None:
        """The client has caught up."""
        self._stop_stall_clock()
        super().resume_writing()

    def connection_lost(self, exc: Exception | None) -> None:
        """Forget the clocks with the connection."""
        self._stop_clock()
        self._stop_stall_clock()
        super().connection_lost(exc)

    def _watch(self) -> None:
        cycle = self.cycle
        awaiting = cycle is None or cycle.response_complete or cycle.more_body
        if not awaiting:
            self._stop_clock()
        elif self._deadline is None:
            # `abort`, not `close`: a peer that reads nothing must not keep the connection by that.
            self._deadline = self.loop.call_later(REQUEST_DEADLINE_S, self.transport.abort)

    def _stop_clock(self) -> None:
        if self._deadline is not None:
            self._deadline.cancel()
            self._deadline = None

    def _stop_stall_clock(self) -> None:
        if self._stall is not None:
            self._stall.cancel()
            self._stall = None
