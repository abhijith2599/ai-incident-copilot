import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from copilot.engine.telemetry.snapshot.errors import SnapshotFormatError
from copilot.engine.telemetry.snapshot.format import SnapshotLayout, SnapshotManifest, read_manifest
from tests.unit.engine.telemetry.snapshot.conftest import FIXTURE_DIR


def _manifest_json(root: Path) -> dict[str, object]:
    loaded: dict[str, object] = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    return loaded


def test_manifest_rejects_unknown_fields() -> None:
    data = _manifest_json(FIXTURE_DIR) | {"fault": "cpu"}
    with pytest.raises(ValidationError):
        SnapshotManifest.model_validate(data)


def test_manifest_rejects_non_opaque_id() -> None:
    data = _manifest_json(FIXTURE_DIR) | {"incident_id": "inc-payments-bad-deploy"}
    with pytest.raises(ValidationError):
        SnapshotManifest.model_validate(data)


def test_manifest_rejects_unknown_schema_version() -> None:
    data = _manifest_json(FIXTURE_DIR) | {"schema_version": 2}
    with pytest.raises(ValidationError, match="schema_version"):
        SnapshotManifest.model_validate(data)


def test_manifest_round_trips_fixture() -> None:
    manifest = read_manifest(SnapshotLayout(FIXTURE_DIR))
    assert json.loads(manifest.model_dump_json()) == _manifest_json(FIXTURE_DIR)


def test_missing_file_requires_unavailable_source(fixture_copy: Path) -> None:
    (fixture_copy / "spans.parquet").unlink()
    with pytest.raises(SnapshotFormatError, match=r"spans\.parquet"):
        read_manifest(SnapshotLayout(fixture_copy))


def test_unreadable_manifest_is_a_format_error(tmp_path: Path) -> None:
    with pytest.raises(SnapshotFormatError):
        read_manifest(SnapshotLayout(tmp_path))
