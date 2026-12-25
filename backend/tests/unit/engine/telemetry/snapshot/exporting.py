"""Helpers of the exporter tests: a stack of one incident and a way to export it."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from copilot.engine.telemetry.snapshot.exporter import ExportRequest, export_snapshot
from copilot.engine.telemetry.snapshot.format import SnapshotLayout, SnapshotManifest, read_manifest
from copilot.engine.telemetry.sources import TelemetrySources
from tests.unit.engine.telemetry.fake_stack import FakeStack

INCIDENT_ID = "inc-20261228T100000Z-3fa9c1"
# Odd digits, so that a search for this time cannot match by chance.
INJECTED_AT = datetime(2026, 12, 28, 10, 15, 47, 318_000, tzinfo=UTC)
ALERT_AT = INJECTED_AT + timedelta(minutes=1)
LATER = INJECTED_AT + timedelta(hours=1)


async def export(stack: FakeStack, out_dir: Path, now: datetime = LATER, **options: Any) -> SnapshotLayout:
    request = ExportRequest(incident_id=INCIDENT_ID, out_dir=out_dir, **options)
    async with httpx.AsyncClient(timeout=1) as client:
        sources = TelemetrySources.from_settings(stack.settings, client)
        return await export_snapshot(request, sources, lambda: now)


async def export_manifest(stack: FakeStack, out_dir: Path, **options: Any) -> SnapshotManifest:
    return read_manifest(await export(stack, out_dir, **options))
