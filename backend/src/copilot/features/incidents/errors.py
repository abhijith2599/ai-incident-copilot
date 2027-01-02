"""How a request of a run or of a cancel fails."""

from http import HTTPStatus

from copilot.core.errors import AppError, NotFoundError
from copilot.features.incidents.messages import RunControlMessages


class IncidentClosedError(AppError):
    """Only an open incident can be looked at again."""

    status = HTTPStatus.CONFLICT
    message = RunControlMessages.INCIDENT_CLOSED


class RunAlreadyActiveError(AppError):
    """An incident has at most one active job."""

    status = HTTPStatus.CONFLICT
    message = RunControlMessages.ALREADY_ACTIVE


class RunRequestsUnavailableError(AppError):
    """The app was built without a job queue."""

    status = HTTPStatus.SERVICE_UNAVAILABLE
    message = RunControlMessages.UNAVAILABLE


class JobNotFoundError(NotFoundError):
    """No job has this id, or no job's last attempt has this run id."""

    message = RunControlMessages.JOB_NOT_FOUND


class JobNotActiveError(AppError):
    """What has ended cannot be cancelled."""

    status = HTTPStatus.CONFLICT
    message = RunControlMessages.JOB_NOT_ACTIVE
