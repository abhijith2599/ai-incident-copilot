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
    """Every telemetry source failed, so there is nothing to put in a snapshot."""

    message = SnapshotMessages.EXPORT
