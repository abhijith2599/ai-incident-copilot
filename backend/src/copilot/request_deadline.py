"""The HTTP protocol of the tool server: a limit on how long it waits for a complete request.

Uvicorn has none. A connection that never sends a request stays open for ever, and its keep-alive timeout
ends with the first byte of the next one. Every such connection counts against `limit_concurrency`, so a
client without a token could keep everyone else out.
"""

import asyncio
from typing import Final

from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol

REQUEST_DEADLINE_S: Final = 10.0


class RequestDeadlineProtocol(HttpToolsProtocol):
    """Closes a connection whose request, headers and body, is not complete in time.

    The clock runs from the moment a request is awaited: when the connection opens and after each answer. It
    stops once the request is complete, so a slow tool is not cut off.
    """

    _deadline: asyncio.TimerHandle | None = None

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]  # as uvicorn
        """Start waiting for the first request."""
        super().connection_made(transport)
        self._watch()

    def on_message_complete(self) -> None:
        """A request has arrived in full."""
        super().on_message_complete()
        self._watch()

    def on_response_complete(self) -> None:
        """An answer has gone out, possibly before its request had arrived in full."""
        super().on_response_complete()
        self._watch()

    def connection_lost(self, exc: Exception | None) -> None:
        """Forget the clock with the connection."""
        self._stop_clock()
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
