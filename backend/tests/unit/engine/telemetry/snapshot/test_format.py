import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from copilot.engine.telemetry.snapshot.errors import SnapshotFormatError
from copilot.engine.telemetry.snapshot.format import (
    SnapshotLayout,
    SnapshotManifest,
    read_manifest,
    sha256_of,
    verify_hashes,
)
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


def _edit_manifest(root: Path, mutate: Callable[[dict[str, Any]], object]) -> None:
    path = root / "manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_manifest_files_must_match_ok_sources(fixture_copy: Path) -> None:
    _edit_manifest(fixture_copy, lambda d: d["files"].pop("logs.parquet"))
    (fixture_copy / "logs.parquet").write_bytes((fixture_copy / "spans.parquet").read_bytes())
    with pytest.raises(SnapshotFormatError, match="files must be exactly"):
        read_manifest(SnapshotLayout(fixture_copy))


def test_manifest_rejects_path_traversal_entry(fixture_copy: Path) -> None:
    _edit_manifest(fixture_copy, lambda d: d["files"].update({"../escape": d["files"]["logs.parquet"]}))
    with pytest.raises(SnapshotFormatError, match="files must be exactly"):
        read_manifest(SnapshotLayout(fixture_copy))


def test_manifest_requires_every_source_key(fixture_copy: Path) -> None:
    _edit_manifest(fixture_copy, lambda d: d["sources"].pop("deploys"))
    with pytest.raises(SnapshotFormatError, match="sources must list"):
        read_manifest(SnapshotLayout(fixture_copy))


def test_verify_rejects_swapped_valid_parquet_with_forged_hash(fixture_copy: Path) -> None:
    spans = fixture_copy / "spans.parquet"
    pq.write_table(pq.read_table(spans).slice(0, 2), spans)
    _edit_manifest(fixture_copy, lambda d: d["files"]["spans.parquet"].update(sha256=sha256_of(spans)))
    layout = SnapshotLayout(fixture_copy)
    with pytest.raises(SnapshotFormatError, match="2 rows but the manifest says 7"):
        verify_hashes(layout, read_manifest(layout))
