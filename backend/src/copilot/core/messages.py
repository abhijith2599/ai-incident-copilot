"""User-facing messages and error codes shared across the app. Feature messages live in each feature."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Message:
    """A stable machine-readable code with its default human-readable text."""

    code: str
    text: str


class CoreMessages:
    """Messages that are not owned by any one feature."""

    INTERNAL_ERROR = Message(code="internal_error", text="An unexpected error occurred.")
    VALIDATION_ERROR = Message(code="validation_error", text="The request is not valid.")
    NOT_FOUND = Message(code="not_found", text="The requested resource was not found.")
    REQUEST_REJECTED = Message(code="request_rejected", text="The request was rejected.")


class TelemetryMessages:
    """Errors of the live telemetry sources."""

    SOURCE = Message(code="telemetry.source", text="A telemetry source could not be read.")


class SnapshotMessages:
    """Errors of the telemetry snapshot format."""

    FORMAT = Message(code="snapshot.format", text="The snapshot is malformed.")
    LEAK = Message(code="snapshot.leak", text="The snapshot contains ground-truth or fault information.")
    EXISTS = Message(code="snapshot.exists", text="A snapshot with this incident id already exists.")
    EXPORT = Message(code="snapshot.export", text="No telemetry source could be exported.")
