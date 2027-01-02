"""Only requests that name this server, from a page of this server or from no page at all.

There is no CORS: a browser then blocks what other pages read, and this refuses what they could still send,
and names that are made to point at the loopback address.
"""

from collections.abc import Collection

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from copilot.common.http import problem_response
from copilot.core.errors import AppError, ForeignHostError, ForeignOriginError


class OriginGuard:
    """A plain ASGI middleware, so that it never holds back a stream."""

    def __init__(self, app: ASGIApp, *, hosts: Collection[str], origins: Collection[str]) -> None:
        """Let through only these exact values of the headers `Host` and `Origin`."""
        self._app, self._hosts, self._origins = app, frozenset(hosts), frozenset(origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse or pass on."""
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        hosts, origins = headers.getlist("host"), headers.getlist("origin")
        error: AppError
        if len(hosts) != 1 or hosts[0] not in self._hosts:
            error = ForeignHostError()
        elif any(origin not in self._origins for origin in origins):
            error = ForeignOriginError()
        else:
            await self._app(scope, receive, send)
            return
        await problem_response(error, scope)(scope, receive, send)
