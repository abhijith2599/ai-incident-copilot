"""Why the executor waits or does not start."""

from copilot.core.errors import AppError
from copilot.executor.messages import ExecutorMessages


class ShopBusyError(AppError):
    """Something else is changing the shop. Wait, and claim nothing."""

    message = ExecutorMessages.SHOP_BUSY


class ShopNotReadyError(AppError):
    """The shop could not be looked at, for example because Docker is off. Nothing was changed."""

    message = ExecutorMessages.SHOP_NOT_READY


class HealthUnknownError(AppError):
    """Prometheus does not answer, so nobody can tell whether the shop still needs the action."""

    message = ExecutorMessages.HEALTH_UNKNOWN


class AlreadyRunningError(AppError):
    """There is an executor on this machine."""

    message = ExecutorMessages.ALREADY_RUNNING


class LoginMissingError(AppError):
    """The database logins were not set up."""

    message = ExecutorMessages.LOGIN_MISSING
