"""The error every telemetry source raises when it cannot answer."""

from http import HTTPStatus

from copilot.core.errors import AppError
from copilot.core.logging import get_logger
from copilot.core.messages import TelemetryMessages

log = get_logger(__name__)


class TelemetrySourceError(AppError):
    """A telemetry backend is down, timed out or sent something unreadable."""

    status = HTTPStatus.BAD_GATEWAY
    message = TelemetryMessages.SOURCE


def source_error(source: str, reason: str) -> TelemetrySourceError:
    """Log the failure and build the error. `reason` must never hold a URL: URLs can carry credentials."""
    log.warning("telemetry_source_failed", source=source, reason=reason)
    return TelemetrySourceError(f"{source}: {reason}")
