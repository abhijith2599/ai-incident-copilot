"""What the worker says when it cannot start."""

from copilot.core.errors import AppError
from copilot.core.messages import Message


class WorkerMessages:
    """Codes and texts."""

    NOT_WIRED = Message(
        code="worker.not_wired", text="This build has no event log and no proposal store for the worker yet."
    )


class NotWiredError(AppError):
    """A part of the worker is missing in this build."""

    message = WorkerMessages.NOT_WIRED
