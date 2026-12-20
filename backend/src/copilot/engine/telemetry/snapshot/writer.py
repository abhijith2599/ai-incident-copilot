"""Atomic snapshot writer: stage in `<id>.tmp`, hash, leak-check, then rename."""

import os
import secrets
import shutil
from collections.abc import Sequence
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, TypeAdapter

from copilot.engine.telemetry.models import Alert
from copilot.engine.telemetry.snapshot.errors import SnapshotExistsError, SnapshotLeakError
from copilot.engine.telemetry.snapshot.format import (
    SOURCES,
    TABLE_SCHEMAS,
    DeployEntry,
    FileEntry,
    SnapshotHeader,
    SnapshotLayout,
    SnapshotTables,
    Source,
    SourceState,
    new_manifest,
    sha256_of,
)
from copilot.engine.telemetry.snapshot.leakage import find_snapshot_leaks

_ALERTS = TypeAdapter(list[Alert])
_DEPLOYS = TypeAdapter(list[DeployEntry])
_TMP_SUFFIX = ".tmp"


def write_snapshot(out_dir: Path, header: SnapshotHeader, tables: SnapshotTables) -> SnapshotLayout:
    """Write a snapshot to `<out_dir>/<incident_id>/` and return its layout.

    Raises:
        SnapshotExistsError: a snapshot with this id is already on disk.
        SnapshotLeakError: the staged files reveal ground truth; nothing is left on disk.
    """
    final = out_dir / header.incident_id
    if final.exists():
        raise SnapshotExistsError(f"{header.incident_id} already exists")
    staging = out_dir / f"{header.incident_id}.{os.getpid()}.{secrets.token_hex(4)}{_TMP_SUFFIX}"
    staging.mkdir(parents=True)
    try:
        _stage(SnapshotLayout(staging), header, tables)
        leaks = find_snapshot_leaks(staging)
        if leaks:
            raise SnapshotLeakError("; ".join(leaks))
        _publish(staging, final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return SnapshotLayout(final)


def _publish(staging: Path, final: Path) -> None:
    try:
        staging.rename(final)
    except OSError as exc:  # FileExistsError included: another writer finished first
        raise SnapshotExistsError(f"{final.name} already exists") from exc


def _stage(layout: SnapshotLayout, header: SnapshotHeader, tables: SnapshotTables) -> None:
    sources: dict[Source, SourceState] = {}
    files: dict[str, FileEntry] = {}
    for source in SOURCES:
        data = getattr(tables, source)
        sources[source] = "unavailable" if data is None else "ok"
        if data is not None:
            path = layout.path_for(source)
            rows = _write_source(path, source, data)
            files[path.name] = FileEntry(rows=rows, sha256=sha256_of(path))
    manifest = new_manifest(header, sources, files)
    layout.manifest.write_bytes(manifest.model_dump_json(indent=2).encode() + b"\n")


def _write_source(path: Path, source: Source, data: pa.Table | Sequence[BaseModel]) -> int:
    if isinstance(data, pa.Table):
        table = data.select(TABLE_SCHEMAS[source].names).cast(TABLE_SCHEMAS[source])
        pq.write_table(table, path, compression="zstd")
        return int(table.num_rows)
    adapter = _ALERTS if source == "alerts" else _DEPLOYS
    path.write_bytes(adapter.dump_json(list(data), indent=2) + b"\n")  # type: ignore[arg-type]  # list is Alert or DeployEntry per source
    return len(data)
