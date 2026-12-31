"""How the webhook fails apart from a refused request."""

from http import HTTPStatus

from copilot.core.errors import AppError
from copilot.features.alerts.messages import AlertMessages


class EventsMissingError(AppError):
    """The app was made without an event log, so an alert would leave no trace. Alertmanager tries again."""

    status = HTTPStatus.SERVICE_UNAVAILABLE
    message = AlertMessages.NO_EVENTS
