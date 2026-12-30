"""The recording file: JSON with the same bytes on every system."""

import json
import os
from pathlib import Path
from typing import Final
from uuid import uuid4

from pydantic import JsonValue, ValidationError

from copilot.common.text import plain_text
from copilot.core.constants import SECRET_VALUE_PATTERN
from copilot.engine.recorder.contracts import Recording
from copilot.engine.recorder.errors import invalid_recording, stale
from copilot.engine.recorder.messages import RecorderMessages

# A run has at most 4 calls of some 30,000 characters each, so this leaves a wide margin.
MAX_RECORDING_BYTES: Final = 1024 * 1024
_PLACE_CHARS: Final = 80


def export_recording(recording: Recording) -> bytes:
    """The content of the file.

    Raises:
        StaleRecordingError: The file would be too large, would not load as this recording, or would hold
            something that looks like a secret.
    """
    # Not `model_dump_json`: it raises on half a surrogate pair, which a model can answer with.
    content = recording.model_dump(mode="json")
    # Refused, not replaced: a changed text would no longer match its hash.
    place = _secret_place(content, "")
    if place is not None:
        raise stale(RecorderMessages.LOOKS_PRIVATE.format(place=plain_text(place)[:_PLACE_CHARS]))
    text = json.dumps(_in_order(content), indent=1, ensure_ascii=True)
    data = f"{text}\n".encode("ascii")
    if _parse(data) != recording:
        raise stale(RecorderMessages.WOULD_CHANGE)
    return data


def write_recording(path: Path, recording: Recording) -> None:
    """Export to `path`. Whatever fails, a file that is there stays as it was.

    Raises:
        StaleRecordingError: See `export_recording`.
        OSError: The file cannot be written.
    """
    data = export_recording(recording)
    # In the same folder, because only within one file system does the replacement happen at once.
    unfinished = path.with_name(f"{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        with unfinished.open("xb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())  # some systems report a full disk only now
        unfinished.replace(path)
    finally:
        unfinished.unlink(missing_ok=True)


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


def _in_order(value: JsonValue) -> JsonValue:
    """Sorted keys, except inside a JSON schema: a model fills the fields in the order it lists them."""
    if isinstance(value, dict):
        return {key: value[key] if key == "json_schema" else _in_order(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_in_order(item) for item in value]
    return value


def _secret_place(value: JsonValue, place: str) -> str | None:
    """Where the first thing that looks like a secret is, as a path that does not contain it."""
    if isinstance(value, str):
        return place if SECRET_VALUE_PATTERN.search(value) else None
    if isinstance(value, dict):
        # A key that is one itself must not become part of a path.
        if any(SECRET_VALUE_PATTERN.search(key) for key in value):
            return place
        parts = list(value.items())
    elif isinstance(value, list):
        parts = [(str(index), item) for index, item in enumerate(value)]
    else:
        return None
    found = (_secret_place(item, f"{place}.{name}" if place else name) for name, item in parts)
    return next((path for path in found if path is not None), None)


def _parse(data: bytes) -> Recording:
    if len(data) > MAX_RECORDING_BYTES:
        raise stale(RecorderMessages.TOO_LARGE.format(limit=MAX_RECORDING_BYTES))
    try:
        return Recording.model_validate(json.loads(data.decode("utf-8")))
    except ValidationError as error:
        raise invalid_recording(error) from None
    except (ValueError, RecursionError):
        raise stale(RecorderMessages.NOT_JSON) from None
