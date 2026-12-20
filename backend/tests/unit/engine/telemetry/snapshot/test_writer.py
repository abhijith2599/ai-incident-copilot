import hashlib
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from copilot.engine.telemetry.models import Alert
from copilot.engine.telemetry.snapshot.errors import SnapshotExistsError, SnapshotLeakError
from copilot.engine.telemetry.snapshot.format import SnapshotLayout, read_manifest, verify_hashes
from copilot.engine.telemetry.snapshot.writer import write_snapshot
from tests.fixtures.snapshots.make_fixture import INCIDENT_ID, alerts, header, metrics_table, tables


def test_write_snapshot_writes_layout_and_hashes(tmp_path: Path) -> None:
    layout = write_snapshot(tmp_path, header(), tables())
    for path in (layout.manifest, layout.metrics, layout.logs, layout.spans, layout.alerts, layout.deploys):
        assert path.is_file()
    manifest = read_manifest(layout)
    entry = manifest.files["metrics.parquet"]
    assert entry.rows == metrics_table().num_rows
    assert entry.sha256 == hashlib.sha256(layout.metrics.read_bytes()).hexdigest()
    verify_hashes(layout, manifest)


def test_write_snapshot_marks_none_tables_unavailable(tmp_path: Path) -> None:
    layout = write_snapshot(tmp_path, header(), replace(tables(), spans=None))
    manifest = read_manifest(layout)
    assert not layout.spans.exists()
    assert manifest.sources["spans"] == "unavailable"
    assert "spans.parquet" not in manifest.files


def test_write_snapshot_refuses_leaky_output(tmp_path: Path) -> None:
    leaky = Alert(
        fingerprint="x", name="n", status="firing", starts_at=header().started_at, labels={"root_cause": "db"}
    )
    with pytest.raises(SnapshotLeakError):
        write_snapshot(tmp_path, header(), replace(tables(), alerts=[leaky]))
    assert list(tmp_path.iterdir()) == []


def test_write_snapshot_refuses_overwrite(tmp_path: Path) -> None:
    write_snapshot(tmp_path, header(), tables())
    with pytest.raises(SnapshotExistsError):
        write_snapshot(tmp_path, header(), tables())
    assert [p.name for p in tmp_path.iterdir()] == [INCIDENT_ID]


def test_timestamps_stored_as_utc(tmp_path: Path) -> None:
    naive = pa.Table.from_pylist(
        [
            {
                "ts": t.replace(tzinfo=None),
                "service": "s",
                "metric": "error_rate",
                "value": 1.0,
                "labels": "{}",
            }
            for t in metrics_table().column("ts").to_pylist()
        ]
    )
    layout = write_snapshot(tmp_path, header(), replace(tables(), metrics=naive))
    assert pq.read_schema(layout.metrics).field("ts").type == pa.timestamp("us", tz="UTC")


def test_alerts_round_trip(tmp_path: Path) -> None:
    layout = write_snapshot(tmp_path, header(), tables())
    assert SnapshotLayout(layout.root).alerts.read_text(encoding="utf-8").count(alerts()[0].fingerprint) == 1


def test_staging_dirs_are_unique_and_foreign_staging_is_untouched(tmp_path: Path) -> None:
    foreign = tmp_path / f"{INCIDENT_ID}.999.deadbeef.tmp"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("x", encoding="utf-8")
    write_snapshot(tmp_path, header(), tables())
    assert (foreign / "keep.txt").is_file()


def test_rename_race_maps_to_exists_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def racing_rename(self: Path, target: Path) -> Path:
        raise FileExistsError(str(target))

    monkeypatch.setattr(Path, "rename", racing_rename)
    with pytest.raises(SnapshotExistsError):
        write_snapshot(tmp_path, header(), tables())
    assert list(tmp_path.iterdir()) == []
