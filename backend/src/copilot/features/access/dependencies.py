"""The token of a request: from the `Authorization` header only, never from a cookie or the URL."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from copilot.common.database import DatabaseDep
from copilot.core.db import transaction
from copilot.core.logging import get_logger
from copilot.features.access.errors import ForbiddenRoleError, UnauthorizedError
from copilot.features.access.limits import FailedLogins, StreamSlots
from copilot.features.access.schemas import ApiRole, ApiToken
from copilot.features.access.service import authenticate

log = get_logger(__name__)
_bearer = HTTPBearer(
    auto_error=False, description="A token made by `scripts/api_token.py`, of the role viewer or responder."
)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]


def setup_access(app: FastAPI) -> None:
    """Give the app the counters that these dependencies use."""
    app.state.failed_logins = FailedLogins()
    app.state.stream_slots = StreamSlots()


async def require_viewer(request: Request, credentials: Credentials, database: DatabaseDep) -> ApiToken:
    """The valid token of the request.

    Raises:
        UnauthorizedError: There is none.
        TooManyFailedLoginsError: There is none, and there were too many failures lately.
    """
    token = None
    if credentials is not None:
        async with transaction(database.sessions) as session:
            token = await authenticate(session, credentials.credentials)
    if token is None:
        failed: FailedLogins = request.app.state.failed_logins
        failed.record()
        log.warning("login_refused")
        raise UnauthorizedError
    return token


Viewer = Annotated[ApiToken, Depends(require_viewer)]


def require_responder(token: Viewer) -> ApiToken:
    """A token that may also change things."""
    if not token.allows(ApiRole.RESPONDER):
        log.warning("role_refused", token_name=token.name)
        raise ForbiddenRoleError
    return token


Responder = Annotated[ApiToken, Depends(require_responder)]


async def hold_stream_slot(request: Request, token: Viewer) -> AsyncIterator[ApiToken]:
    """Count one stream of the token until its response is over, however it ends."""
    slots: StreamSlots = request.app.state.stream_slots
    with slots.hold(token.sha256):
        yield token


StreamSlot = Annotated[ApiToken, Depends(hold_stream_slot)]
