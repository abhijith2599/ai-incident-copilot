"""How a replay fails."""

from typing import Final

from pydantic import ValidationError

from copilot.common.text import plain_text
from copilot.core.errors import AppError
from copilot.engine.recorder.messages import RecorderMessages

_PLACE_CHARS: Final = 80


class StaleRecordingError(AppError):
    """The recording is missing, damaged or does not match the run. A hard error: never ask a model instead.

    `detail` shows the difference, such as the first line of the prompt that changed. It goes to a terminal,
    so whoever raises it passes foreign text through `common.text.plain_text`.
    """

    message = RecorderMessages.STALE


def stale(what: str) -> StaleRecordingError:
    """The error with what exactly is wrong after its usual text."""
    return StaleRecordingError(f"{RecorderMessages.STALE.text} {what}")


def differs(what: str) -> StaleRecordingError:
    """The error for a recording that is intact but of another version of the agent."""
    return stale(f"{what} {RecorderMessages.IF_INTENDED}")


def invalid_recording(error: ValidationError) -> StaleRecordingError:
    """The first problem of a recording, without any of its values."""
    first = error.errors(include_url=False, include_context=False, include_input=False)[0]
    place = plain_text(".".join(map(str, first["loc"])))[:_PLACE_CHARS]
    reason = plain_text(first["msg"])[:_PLACE_CHARS]
    return stale(RecorderMessages.INVALID.format(place=place or "recording", reason=reason))
