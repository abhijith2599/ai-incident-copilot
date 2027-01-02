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
    DATABASE_LOST = Message(
        code="database_lost",
        text="The database stopped answering. Check that it is running, then try again.",
    )
    WRONG_LOGIN = Message(
        code="wrong_database_login",
        text="This process may not start with this database login. Run scripts/setup_database_logins.py and "
        "give the process its own DATABASE_URL.",
    )
    FOREIGN_HOST = Message(code="foreign_host", text="This server does not answer under that host name.")
    FOREIGN_ORIGIN = Message(code="foreign_origin", text="Pages of that origin may not use this server.")
    REQUEST_REJECTED = Message(code="request_rejected", text="The request was rejected.")


class TelemetryMessages:
    """Errors of the live telemetry sources."""

    SOURCE = Message(code="telemetry.source", text="A telemetry source could not be read.")


class SnapshotMessages:
    """Errors of the telemetry snapshot format."""

    FORMAT = Message(code="snapshot.format", text="The snapshot is malformed.")
    LEAK = Message(code="snapshot.leak", text="The snapshot contains ground-truth or fault information.")
    EXISTS = Message(code="snapshot.exists", text="A snapshot with this incident id already exists.")
    EXPORT = Message(code="snapshot.export", text="Metrics, logs, spans and alerts are all unavailable.")
    INCOMPLETE = Message(code="snapshot.incomplete", text="A telemetry source is unavailable.")
    START_UNKNOWN = Message(
        code="snapshot.start_unknown",
        text="No firing gateway alert since the lower bound; pass the first symptom time with --started-at.",
    )
    START_CONFLICT = Message(
        code="snapshot.start_conflict",
        text="A gateway alert is firing, so its start is used; drop --started-at.",
    )
