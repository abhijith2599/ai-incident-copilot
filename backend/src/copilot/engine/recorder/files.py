"""The recording file: JSON with the same bytes on every system."""

import json
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from copilot.engine.recorder.contracts import Recording
from copilot.engine.recorder.errors import invalid_recording, stale
from copilot.engine.recorder.messages import RecorderMessages

# A run has at most 4 calls of some 30,000 characters each, so this leaves a wide margin.
MAX_RECORDING_BYTES: Final = 1024 * 1024


def export_recording(recording: Recording) -> bytes:
    """The content of the file.

    Raises:
        StaleRecordingError: The file would be too large, or would not load as this recording.
    """
    # Not `model_dump_json`: it raises on half a surrogate pair, which a model can answer with.
    text = json.dumps(recording.model_dump(mode="json"), indent=1, sort_keys=True, ensure_ascii=True)
    data = f"{text}\n".encode("ascii")
    if _parse(data) != recording:
        raise stale(RecorderMessages.WOULD_CHANGE)
    return data


def write_recording(path: Path, recording: Recording) -> None:
    """Export to `path`. Nothing is written when the export fails."""
    path.write_bytes(export_recording(recording))


def read_recording(path: Path) -> Recording:
    """Load a file through the normal validators, which check every hash.

    Raises:
        StaleRecordingError: The file is missing, too large or no valid recording.
    """
    try:
        with path.open("rb") as file:
            data = file.read(MAX_RECORDING_BYTES + 1)
    except OSError:
        raise stale(RecorderMessages.UNREADABLE) from None
    return _parse(data)


def _parse(data: bytes) -> Recording:
    if len(data) > MAX_RECORDING_BYTES:
        raise stale(RecorderMessages.TOO_LARGE.format(limit=MAX_RECORDING_BYTES))
    try:
        return Recording.model_validate(json.loads(data.decode("utf-8")))
    except ValidationError as error:
        raise invalid_recording(error) from None
    except (ValueError, RecursionError):
        raise stale(RecorderMessages.NOT_JSON) from None
