"""Errors raised while writing or opening a snapshot."""

from copilot.core.errors import AppError
from copilot.core.messages import SnapshotMessages


class SnapshotFormatError(AppError):
    """The snapshot files do not match the manifest or the schema."""

    message = SnapshotMessages.FORMAT


class SnapshotLeakError(AppError):
    """The snapshot carries information only the scorer may see."""

    message = SnapshotMessages.LEAK


class SnapshotExistsError(AppError):
    """A snapshot with the same incident id is already on disk."""

    message = SnapshotMessages.EXISTS


class ExportFailedError(AppError):
    """No source that shows symptoms could be read, so a snapshot would be useless."""

    message = SnapshotMessages.EXPORT


class IncompleteExportError(AppError):
    """A source is unavailable and the caller asked for a complete snapshot."""

    message = SnapshotMessages.INCOMPLETE


class StartUnknownError(AppError):
    """Nothing usable says when the incident became visible."""

    message = SnapshotMessages.START_UNKNOWN


class StartConflictError(AppError):
    """An explicit start was given although a gateway alert already defines it."""

    message = SnapshotMessages.START_CONFLICT
