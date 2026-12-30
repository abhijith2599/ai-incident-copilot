"""The recording file: the same bytes everywhere, and nothing damaged gets in."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from copilot.engine.llm_gateway.contracts import CallKey
from copilot.engine.recorder import export_recording, read_recording, write_recording
from copilot.engine.recorder.contracts import RecordedCall, Recording
from copilot.engine.recorder.errors import StaleRecordingError
from copilot.engine.recorder.files import MAX_RECORDING_BYTES
from tests.unit.engine.llm_gateway.requests import KEY, RUN_ID, chat_request, chat_response
from tests.unit.engine.recorder.store_contract import HOSTILE, SETTINGS, recorded


def recording(text: str = "{}", **changes: Any) -> Recording:
    values: dict[str, Any] = {
        "run": {"b": 1, "a": "caf\u00e9\nline"},
        "report": {"ratio": 0.1},
        "calls": (recorded(RUN_ID, text=text),),
    }
    return Recording(**values | changes)


def test_the_bytes_are_the_same_on_every_system() -> None:
    data = export_recording(recording())

    assert b"\r" not in data and data.endswith(b"}\n") and data.isascii()
    assert data.index(b'"a": "caf\\u00e9\\nline"') < data.index(b'"b": 1')
    assert (
        hashlib.sha256(data).hexdigest() == "0c8a6ede5a34219e790630ccb8eaf986f2a5512a122661d505745973f1be1417"
    )


def test_a_file_comes_back_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "run.json"
    original = recording(HOSTILE)

    write_recording(path, original)
    loaded = read_recording(path)

    assert loaded == original
    assert export_recording(loaded) == path.read_bytes() == export_recording(original)


@pytest.mark.parametrize(
    "changed",
    [
        recording(report={"\ud800": 1}),
        recording(report={"text": "\ud83d\ude00"}),
        recording(report={"number": float("nan")}),
    ],
)
def test_content_that_a_file_would_change_is_not_exported(changed: Recording) -> None:
    with pytest.raises(StaleRecordingError, match="not survive"):
        export_recording(changed)


def test_an_oversized_recording_is_neither_written_nor_read(tmp_path: Path) -> None:
    path = tmp_path / "run.json"
    with pytest.raises(StaleRecordingError, match="larger than"):
        write_recording(path, recording("x" * MAX_RECORDING_BYTES))
    assert not path.exists()

    path.write_bytes(export_recording(recording()) + b" " * MAX_RECORDING_BYTES)
    with pytest.raises(StaleRecordingError, match="larger than"):
        read_recording(path)


def stored() -> dict[str, Any]:
    result: dict[str, Any] = json.loads(export_recording(recording()))
    return result


def change(*path: str | int, value: object) -> bytes:
    data = stored()
    part: Any = data
    for step in path[:-1]:
        part = part[step]
    part[path[-1]] = value
    return json.dumps(data).encode()


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not json",
        b"\xff\xfe",
        b"[" * 100_000,
        b'{"version": 1, "run": ' + b"[" * 2_000 + b"]" * 2_000 + b', "report": {}, "calls": []}',
        change("run", value={"deep": json.loads("[" * 500 + "]" * 500)}),
        change("version", value=2),
        change("extra", value=1),
        change("calls", value=[]),
        change("calls", 0, "request", "messages", 0, "content", value="sk-not-to-be-shown"),
        change("calls", 0, "response", "text", value="sk-not-to-be-shown"),
        change("calls", 0, "request_sha256", value="0" * 64),
        change("calls", 0, "response", value=None),
        change("calls", 0, "sk-not-to-be-shown", value="sk-not-to-be-shown"),
    ],
)
def test_a_damaged_file_is_refused_with_a_short_reason(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "run.json"
    path.write_bytes(data)

    with pytest.raises(StaleRecordingError) as error:
        read_recording(path)

    shown = str(error.value)
    assert len(shown) < 400 and shown.isprintable()
    assert error.value.__suppress_context__
    if b'"sk-not-to-be-shown": ' not in data:
        assert "sk-not-to-be-shown" not in shown


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(StaleRecordingError, match="cannot be read"):
        read_recording(tmp_path / "run.json")


def test_a_call_with_half_a_character_in_its_request_is_exported() -> None:
    request = chat_request(schema_name="diagnosis", json_schema={"type": "a\ud800"})
    call = RecordedCall.of(CallKey(**KEY.model_dump()), request, chat_response(), SETTINGS)

    assert export_recording(recording(calls=(call,)))
