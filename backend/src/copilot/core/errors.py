"""Domain errors and their RFC 9457 problem details.

Services raise `AppError` subclasses, never HTTP exceptions. This module turns them into a framework-free
`ProblemDetail`; the app factory registers the FastAPI handler that sends it as `application/problem+json`.
"""

from collections.abc import Mapping
from http import HTTPStatus
from types import MappingProxyType
from typing import ClassVar

from pydantic import BaseModel

from copilot.core.constants import PROBLEM_TYPE_PREFIX
from copilot.core.messages import CoreMessages, Message


class AppError(Exception):
    """Base for every expected error. Subclasses set `status` and `message`."""

    status: ClassVar[HTTPStatus] = HTTPStatus.INTERNAL_SERVER_ERROR
    message: ClassVar[Message] = CoreMessages.INTERNAL_ERROR
    headers: ClassVar[Mapping[str, str]] = MappingProxyType({})  # what the answer must say besides the body

    def __init__(self, detail: str | None = None) -> None:
        """Create the error; `detail` replaces the message's default text for this occurrence."""
        self.detail = detail or self.message.text
        super().__init__(self.detail)

    @property
    def code(self) -> str:
        """The stable error code clients match on."""
        return self.message.code


class NotFoundError(AppError):
    """A requested resource does not exist."""

    status = HTTPStatus.NOT_FOUND
    message = CoreMessages.NOT_FOUND


class RequestInvalidError(AppError):
    """The request failed schema validation."""

    status = HTTPStatus.UNPROCESSABLE_ENTITY
    message = CoreMessages.VALIDATION_ERROR


class DatabaseLostError(AppError):
    """The database cannot be reached, or gave up during a request. Whether that was stored is not known."""

    status = HTTPStatus.SERVICE_UNAVAILABLE
    message = CoreMessages.DATABASE_LOST


class WrongDatabaseLoginError(AppError):
    """A process entered the database as somebody else, such as the owner, who may do everything."""

    message = CoreMessages.WRONG_LOGIN


class ForeignHostError(AppError):
    """The request was sent to a name that is not one of this server."""

    status = HTTPStatus.FORBIDDEN
    message = CoreMessages.FOREIGN_HOST


class ForeignOriginError(AppError):
    """A page of another origin made the request."""

    status = HTTPStatus.FORBIDDEN
    message = CoreMessages.FOREIGN_ORIGIN


class ProblemDetail(BaseModel):
    """RFC 9457 problem details, plus the stable `code`."""

    type: str
    title: str
    status: int
    code: str
    detail: str
    instance: str | None


def problem_for(error: AppError, instance: str | None) -> ProblemDetail:
    """Build the problem body for an expected error."""
    return ProblemDetail(
        type=f"{PROBLEM_TYPE_PREFIX}{error.code}",
        title=error.status.phrase,
        status=error.status.value,
        code=error.code,
        detail=error.detail,
        instance=instance,
    )


def problem_for_status(status: int, instance: str | None) -> ProblemDetail:
    """Build the problem body for a bare HTTP status raised by the framework (unknown route, wrong method)."""
    if status == HTTPStatus.NOT_FOUND:
        return problem_for(NotFoundError(), instance)
    if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        message = CoreMessages.INTERNAL_ERROR
    else:
        message = CoreMessages.REQUEST_REJECTED
    return ProblemDetail(
        type=f"{PROBLEM_TYPE_PREFIX}{message.code}",
        title=HTTPStatus(status).phrase,
        status=status,
        code=message.code,
        detail=message.text,
        instance=instance,
    )


def problem_for_unexpected(instance: str | None) -> ProblemDetail:
    """Build the problem body for an unexpected exception, without leaking its details."""
    return problem_for(AppError(), instance)
