"""Serve a scenario from a snapshot directory."""

from pathlib import Path

from copilot.engine.telemetry.snapshot.format import DeployEntry, SnapshotHeader, SnapshotTables
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from copilot.engine.telemetry.snapshot.tables import logs_table, metrics_table, spans_table
from copilot.engine.telemetry.snapshot.writer import write_snapshot
from tests.unit.engine.telemetry.contract.scenario import END, FULL, SERVICES, START, Scenario

INCIDENT_ID = "inc-20261201T100000Z-0a1b2c"


def snapshot_provider(
    scenario: Scenario, folder: Path, down: frozenset[str] = frozenset()
) -> SnapshotProvider:
    """`down` names the sources (metrics, logs, spans, alerts, deploys) that were not exported."""
    header = SnapshotHeader(
        incident_id=INCIDENT_ID,
        started_at=START,
        window=FULL,
        window_truncated=False,
        origin="shoplite",
        services=sorted(SERVICES),
        exported_at=END,
    )
    deploys = [
        DeployEntry(**marker.model_dump(), diff=scenario.diff if marker.previous_sha else None)
        for marker in scenario.deploys
    ]
    tables = SnapshotTables(
        metrics=None if "metrics" in down else metrics_table(scenario.metrics),
        logs=None if "logs" in down else logs_table(scenario.logs),
        spans=None if "spans" in down else spans_table(scenario.spans),
        alerts=None if "alerts" in down else scenario.alerts,
        deploys=None if "deploys" in down else deploys,
    )
    return SnapshotProvider.open(write_snapshot(folder, header, tables).root)
