"""On-disk snapshot format v1: manifest, layout, table schemas and validation.

A snapshot directory holds `manifest.json` plus one file per telemetry source. A source file may be
absent only when the manifest marks that source `unavailable`. The manifest never carries fault or
root-cause fields.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, get_args

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from copilot.engine.telemetry.limits import MAX_DIFF_BYTES
from copilot.engine.telemetry.models import Alert, DeployMarker, IncidentId, TimeWindow, UtcDatetime
from copilot.engine.telemetry.snapshot.errors import SnapshotFormatError

SNAPSHOT_SCHEMA_VERSION: Final = 1
MANIFEST_NAME: Final = "manifest.json"
Source = Literal["metrics", "logs", "spans", "alerts", "deploys"]
SourceState = Literal["ok", "unavailable"]
Origin = Literal["shoplite", "rcaeval", "overlay"]
SOURCES: Final[tuple[Source, ...]] = get_args(Source)
SOURCE_FILES: Final[dict[Source, str]] = {
    "metrics": "metrics.parquet",
    "logs": "logs.parquet",
    "spans": "spans.parquet",
    "alerts": "alerts.json",
    "deploys": "deploys.json",
}
_TS = pa.timestamp("us", tz="UTC")
METRICS_SCHEMA: Final = pa.schema(
    [
        ("ts", _TS),
        ("service", pa.string()),
        ("metric", pa.string()),
        ("value", pa.float64()),
        ("labels", pa.string()),
    ]
)
LOGS_SCHEMA: Final = pa.schema(
    [
        ("ts", _TS),
        ("service", pa.string()),
        ("level", pa.string()),
        ("message", pa.string()),
        ("trace_id", pa.string()),
        ("attributes", pa.string()),
    ]
)
SPANS_SCHEMA: Final = pa.schema(
    [
        ("trace_id", pa.string()),
        ("span_id", pa.string()),
        ("parent_span_id", pa.string()),
        ("service", pa.string()),
        ("operation", pa.string()),
        ("start", _TS),
        ("duration_ms", pa.float64()),
        ("error", pa.bool_()),
        ("attributes", pa.string()),
    ]
)
TABLE_SCHEMAS: Final[dict[Source, pa.Schema]] = {
    "metrics": METRICS_SCHEMA,
    "logs": LOGS_SCHEMA,
    "spans": SPANS_SCHEMA,
}


class FileEntry(BaseModel):
    """Row count and checksum of one snapshot file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class DeployEntry(DeployMarker):
    """A `deploys.json` row: the marker plus the capped diff of its commit."""

    diff: str | None = None

    @field_validator("diff")
    @classmethod
    def _cap_diff(cls, value: str | None) -> str | None:
        if value is not None and len(value.encode()) > MAX_DIFF_BYTES:
            raise ValueError(f"diff exceeds {MAX_DIFF_BYTES} bytes")
        return value


class SnapshotHeader(BaseModel):
    """The manifest fields a producer supplies; sources and file entries are derived on write."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    incident_id: IncidentId
    started_at: UtcDatetime
    window: TimeWindow
    window_truncated: bool
    origin: Origin
    services: list[str]
    exported_at: UtcDatetime
    exporter_commit: str | None = None


class SnapshotManifest(SnapshotHeader):
    """`manifest.json`. Deliberately has no fault, root-cause, inject-time or label fields."""

    schema_version: int
    sources: dict[Source, SourceState]
    files: dict[str, FileEntry]

    @field_validator("schema_version")
    @classmethod
    def _check_version(cls, value: int) -> int:
        if value != SNAPSHOT_SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version {value}")
        return value


@dataclass(frozen=True, slots=True)
class SnapshotLayout:
    """Paths of the files inside one snapshot directory."""

    root: Path

    @property
    def manifest(self) -> Path:
        """Path of `manifest.json`."""
        return self.root / MANIFEST_NAME

    def path_for(self, source: Source) -> Path:
        """Path of the file holding `source`."""
        return self.root / SOURCE_FILES[source]

    @property
    def metrics(self) -> Path:
        """Path of `metrics.parquet`."""
        return self.path_for("metrics")

    @property
    def logs(self) -> Path:
        """Path of `logs.parquet`."""
        return self.path_for("logs")

    @property
    def spans(self) -> Path:
        """Path of `spans.parquet`."""
        return self.path_for("spans")

    @property
    def alerts(self) -> Path:
        """Path of `alerts.json`."""
        return self.path_for("alerts")

    @property
    def deploys(self) -> Path:
        """Path of `deploys.json`."""
        return self.path_for("deploys")


@dataclass(frozen=True, slots=True)
class SnapshotTables:
    """Source data to write; `None` means the source was unavailable at export time."""

    metrics: pa.Table | None = None
    logs: pa.Table | None = None
    spans: pa.Table | None = None
    alerts: list[Alert] | None = None
    deploys: list[DeployEntry] | None = None


def sha256_of(path: Path) -> str:
    """Hex SHA-256 of a file's bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_manifest(layout: SnapshotLayout) -> SnapshotManifest:
    """Parse the manifest and check that sources, files and file entries agree exactly."""
    try:
        manifest = SnapshotManifest.model_validate_json(layout.manifest.read_bytes())
    except (OSError, ValidationError) as exc:
        raise SnapshotFormatError(f"{MANIFEST_NAME}: {exc}") from exc
    if set(manifest.sources) != set(SOURCES):
        raise SnapshotFormatError(f"{MANIFEST_NAME}: sources must list exactly {sorted(SOURCES)}")
    for source in SOURCES:
        present = layout.path_for(source).is_file()
        if manifest.sources[source] == "ok" and not present:
            raise SnapshotFormatError(f"{SOURCE_FILES[source]} is missing but the manifest marks it ok")
        if manifest.sources[source] != "ok" and present:
            raise SnapshotFormatError(f"{SOURCE_FILES[source]} exists but the manifest marks it unavailable")
    expected = {SOURCE_FILES[s] for s in SOURCES if manifest.sources[s] == "ok"}
    if set(manifest.files) != expected:
        raise SnapshotFormatError(f"{MANIFEST_NAME}: files must be exactly {sorted(expected)}")
    return manifest


def count_rows(path: Path) -> int:
    """Rows in a snapshot file: Parquet rows or the length of a JSON list."""
    if path.suffix == ".parquet":
        return int(pq.ParquetFile(path).metadata.num_rows)
    return len(json.loads(path.read_bytes()))


def verify_hashes(layout: SnapshotLayout, manifest: SnapshotManifest) -> None:
    """Raise `SnapshotFormatError` when a file differs from its recorded sha256 or row count.

    Run once when a snapshot is opened; the files are not watched afterwards.
    """
    for name, entry in manifest.files.items():
        path = layout.root / name
        if not path.is_file() or sha256_of(path) != entry.sha256:
            raise SnapshotFormatError(f"{name}: sha256 does not match the manifest")
        try:
            rows = count_rows(path)
        except (OSError, ValueError, pa.ArrowException) as exc:
            raise SnapshotFormatError(f"{name}: unreadable ({exc.__class__.__name__})") from exc
        if rows != entry.rows:
            raise SnapshotFormatError(f"{name}: {rows} rows but the manifest says {entry.rows}")


def new_manifest(
    header: SnapshotHeader, sources: dict[Source, SourceState], files: dict[str, FileEntry]
) -> SnapshotManifest:
    """Combine a producer's header with the derived sources and file entries."""
    return SnapshotManifest(
        **dict(header),
        schema_version=SNAPSHOT_SCHEMA_VERSION,
        sources=sources,
        files=files,
    )
