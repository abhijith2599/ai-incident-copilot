"""How a replay fails."""

from copilot.core.errors import AppError
from copilot.engine.recorder.messages import RecorderMessages


class StaleRecordingError(AppError):
    """The recording is missing, damaged or does not match the run. A hard error: never ask a model instead.

    `detail` shows the difference, such as the first line of the prompt that changed. It goes to a terminal,
    so whoever raises it passes foreign text through `common.text.plain_text`.
    """

    message = RecorderMessages.STALE
