import json
from pathlib import Path

import pytest

from copilot.core.config import get_settings
from copilot.engine.telemetry.models import LogQuery, TimeWindow, TraceQuery
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from scripts.import_rcaeval import DEFAULT_CONFIG, ImportDirs, download_case, import_case, load_cases


@pytest.mark.integration
async def test_rcaeval_cases_load_through_snapshot_provider(tmp_path: Path) -> None:
    cases = load_cases(DEFAULT_CONFIG)
    dirs = ImportDirs(tmp_path / "snapshots", tmp_path / "labels")
    assert len(cases) >= 2

    for case in cases:
        case_dir = download_case(case, get_settings().rcaeval_cache_dir)
        incident_id = import_case(case_dir, dirs).split(":")[0]
        provider = SnapshotProvider.open(dirs.snapshots / incident_id)
        window: TimeWindow = provider.manifest.window

        logs = await provider.search_logs("frontend", window, LogQuery())
        traces = await provider.traces("frontend", window, TraceQuery())
        alerts = await provider.alerts(window)

        assert (logs.status, traces.status, alerts.status) == ("ok", "ok", "unavailable")
        assert logs.items
        assert traces.items
        label = json.loads((dirs.labels / f"{incident_id}.json").read_text(encoding="utf-8"))
        assert label["case"] == case
