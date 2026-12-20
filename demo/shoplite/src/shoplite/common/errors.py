"""Errors that become problem+json responses."""

from http import HTTPStatus


class ProblemError(Exception):
    """An error with an HTTP status; rendered as application/problem+json."""

    def __init__(self, status: int, title: str, detail: str) -> None:
        """Store the status, a short title and a human-readable detail."""
        super().__init__(detail)
        self.status = status
        self.title = title
        self.detail = detail


class NotFoundError(ProblemError):
    """The requested resource does not exist."""

    def __init__(self, detail: str) -> None:
        """Build a 404."""
        super().__init__(HTTPStatus.NOT_FOUND, "Not found", detail)


class ConflictError(ProblemError):
    """The request conflicts with current state (for example, not enough stock)."""

    def __init__(self, detail: str) -> None:
        """Build a 409."""
        super().__init__(HTTPStatus.CONFLICT, "Conflict", detail)


class UpstreamError(ProblemError):
    """A downstream service failed or timed out; the caller answers 502 and never retries."""

    def __init__(self, detail: str) -> None:
        """Build a 502."""
        super().__init__(HTTPStatus.BAD_GATEWAY, "Upstream failure", detail)
