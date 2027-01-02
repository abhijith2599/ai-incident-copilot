"""No request may send more than this api ever needs."""

from http import HTTPStatus
from typing import Final

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES: Final = 64 * 1024


class BodyLimit:
    """A plain ASGI middleware. The framework reads a body before it checks the token."""

    def __init__(self, app: ASGIApp) -> None:
        """Count what is read by `app`."""
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass on, and stop the reader when it got too much."""
        read = 0

        async def limited() -> Message:
            nonlocal read
            message = await receive()
            read += len(message.get("body", b""))
            if read > MAX_BODY_BYTES:
                # An `HTTPException`, because the framework turns any other error while reading into a 400.
                raise HTTPException(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, headers={"Connection": "close"})
            return message

        await self._app(scope, limited if scope["type"] == "http" else receive, send)
