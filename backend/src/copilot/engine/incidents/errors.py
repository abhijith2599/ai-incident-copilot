"""How the stores of incidents and jobs fail."""

from http import HTTPStatus

from copilot.core.errors import AppError, NotFoundError
from copilot.engine.incidents.messages import IncidentMessages


class IncidentNotFoundError(NotFoundError):
    """No incident has this id."""

    message = IncidentMessages.NOT_FOUND


class LeaseLostError(AppError):
    """The worker was too slow and does not own the job any more."""

    status = HTTPStatus.CONFLICT
    message = IncidentMessages.LEASE_LOST
