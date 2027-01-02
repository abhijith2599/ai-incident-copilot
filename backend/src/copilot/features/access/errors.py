"""How access is refused."""

from http import HTTPStatus
from typing import ClassVar

from copilot.core.errors import AppError
from copilot.features.access.constants import FAILED_LOGIN_WINDOW
from copilot.features.access.messages import AccessMessages


class UnauthorizedError(AppError):
    """No token, or one that opens nothing."""

    status = HTTPStatus.UNAUTHORIZED
    message = AccessMessages.UNAUTHORIZED
    headers: ClassVar = {"WWW-Authenticate": "Bearer"}


class ForbiddenRoleError(AppError):
    """The token is valid and its role does not allow this."""

    status = HTTPStatus.FORBIDDEN
    message = AccessMessages.ROLE


class TooManyFailedLoginsError(AppError):
    """Somebody keeps trying tokens that open nothing."""

    status = HTTPStatus.TOO_MANY_REQUESTS
    message = AccessMessages.TOO_MANY_FAILURES
    headers: ClassVar = {"Retry-After": str(int(FAILED_LOGIN_WINDOW.total_seconds()))}


class TooManyStreamsError(AppError):
    """The token has as many open streams as it may."""

    status = HTTPStatus.TOO_MANY_REQUESTS
    message = AccessMessages.TOO_MANY_STREAMS
