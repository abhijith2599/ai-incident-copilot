"""What has to be right before the webhook does anything: the token first, then the body."""

import asyncio
import hashlib
import hmac
from http import HTTPStatus
from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from pydantic import ValidationError
from starlette.requests import ClientDisconnect

from copilot.common.database import DatabaseDep
from copilot.core.config import Settings, get_settings
from copilot.core.errors import RequestInvalidError
from copilot.core.logging import get_logger
from copilot.features.alerts.constants import BODY_SECONDS, MAX_BODY_BYTES, MIN_TOKEN_CHARS
from copilot.features.alerts.errors import EventsMissingError
from copilot.features.alerts.messages import AlertMessages
from copilot.features.alerts.schemas import Notification
from copilot.features.alerts.service import AlertParts, EventLogFactory

_BEARER = "bearer "
# What is left of the body would be taken for the next request.
_CLOSE = {"Connection": "close"}
log = get_logger(__name__)


async def require_webhook_token(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> None:
    """Refuse everybody without the token in `settings.webhook_token_file`, and all while there is none."""
    expected = await asyncio.to_thread(_read_token, settings.webhook_token_file)
    header = request.headers.get("authorization", "")
    given = header[len(_BEARER) :] if header[: len(_BEARER)].lower() == _BEARER else ""
    if expected is None:
        log.error("webhook_has_no_token", hint="run scripts/create_webhook_token.py")
    if expected is None or not hmac.compare_digest(_digest(given), _digest(expected)):
        raise HTTPException(
            HTTPStatus.UNAUTHORIZED, AlertMessages.NO_TOKEN, {"WWW-Authenticate": "Bearer", **_CLOSE}
        )


async def read_notification(
    request: Request, _: Annotated[None, Depends(require_webhook_token)]
) -> Notification:
    """The body, read in full only if it is small and comes quickly."""
    try:
        async with asyncio.timeout(BODY_SECONDS):
            body = await _read_body(request)
    except TimeoutError:
        raise HTTPException(HTTPStatus.REQUEST_TIMEOUT, AlertMessages.TOO_SLOW, _CLOSE) from None
    except ClientDisconnect:
        raise HTTPException(HTTPStatus.BAD_REQUEST, AlertMessages.CUT_OFF, _CLOSE) from None
    try:
        return Notification.model_validate_json(body)
    except (ValidationError, OverflowError):  # the second for a time that no date can hold in UTC
        raise RequestInvalidError from None


def get_alert_parts(
    request: Request, database: DatabaseDep, settings: Annotated[Settings, Depends(get_settings)]
) -> AlertParts:
    """The database, the events and the switch for runs.

    Raises:
        EventsMissingError: The app was made without an event log.
    """
    events: EventLogFactory | None = request.app.state.event_log
    if events is None:
        raise EventsMissingError
    return AlertParts(database.sessions, events, settings.runs_enabled)


async def _read_body(request: Request) -> bytes:
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, AlertMessages.TOO_LARGE, _CLOSE)
    return bytes(body)


def _read_token(path: Path) -> str | None:
    """Read for every call, so that a new token needs no restart."""
    try:
        token = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return token if len(token) >= MIN_TOKEN_CHARS else None


def _digest(token: str) -> bytes:
    # Of equal length, so that the comparison does not tell the length of the token either.
    return hashlib.sha256(token.encode()).digest()
