"""How the exporter finds the incident's start, and that the injection time stays out of the snapshot."""

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs

from copilot.engine.telemetry.snapshot.errors import StartConflictError, StartUnknownError
from copilot.engine.telemetry.snapshot.exporter import ExportRequest, export_snapshot
from copilot.engine.telemetry.sources import TelemetrySources
from tests.unit.engine.telemetry.fake_stack import FakeStack, raw_alert
from tests.unit.engine.telemetry.snapshot.exporting import (
    ALERT_AT,
    INCIDENT_ID,
    INJECTED_AT,
    export,
    export_manifest,
)

MINUTE = timedelta(minutes=1)


async def test_start_is_the_earliest_gateway_alert_and_is_logged(stack: FakeStack, tmp_path: Path) -> None:
    stack.alerts = [
        raw_alert(ALERT_AT + MINUTE, fingerprint="second"),
        raw_alert(ALERT_AT, fingerprint="first"),
        raw_alert(ALERT_AT - MINUTE, service="orders"),
        raw_alert(ALERT_AT - MINUTE, ends_at="2026-12-01T00:00:00Z"),
    ]
    with capture_logs() as logs:
        manifest = await export_manifest(stack, tmp_path)
    assert manifest.started_at == ALERT_AT
    assert manifest.window.start == ALERT_AT - 30 * MINUTE
    event = next(e for e in logs if e["event"] == "snapshot_anchored_on_alert")
    assert (event["alert"], event["fingerprint"]) == ("GatewayHighErrorRate", "first")


async def test_alert_of_the_previous_hour_is_not_the_start(stack: FakeStack, tmp_path: Path) -> None:
    stack.alerts.append(raw_alert(datetime.fromisoformat("2026-12-28T09:59:59Z")))
    assert (await export_manifest(stack, tmp_path)).started_at == ALERT_AT


async def test_since_skips_an_earlier_run_in_the_same_hour(stack: FakeStack, tmp_path: Path) -> None:
    stack.alerts.append(raw_alert(INJECTED_AT - 5 * MINUTE))
    manifest = await export_manifest(stack, tmp_path, since=INJECTED_AT)
    assert manifest.started_at == ALERT_AT
    # The earlier alert is still telemetry of the window; dropping it would hint at the injection time.
    assert manifest.files["alerts.json"].rows == 2


async def test_alerts_are_read_once(stack: FakeStack, tmp_path: Path) -> None:
    await export(stack, tmp_path)
    assert stack.alertmanager.call_count == 1


async def test_explicit_start_conflicts_with_an_alert(stack: FakeStack, tmp_path: Path) -> None:
    with pytest.raises(StartConflictError):
        await export(stack, tmp_path, started_at=ALERT_AT)


async def test_explicit_start_is_used_without_an_alert(stack: FakeStack, tmp_path: Path) -> None:
    stack.alerts.clear()
    start = ALERT_AT + 3 * MINUTE
    manifest = await export_manifest(stack, tmp_path, started_at=start)
    assert manifest.started_at == start
    assert manifest.sources["alerts"] == "ok"


async def test_explicit_start_is_used_when_alertmanager_is_down(stack: FakeStack, tmp_path: Path) -> None:
    stack.down = {"alertmanager"}
    manifest = await export_manifest(stack, tmp_path, started_at=ALERT_AT)
    assert [name for name, state in manifest.sources.items() if state == "unavailable"] == ["alerts"]


@pytest.mark.parametrize(("down", "reason"), [(set(), "No firing"), ({"alertmanager"}, "unreachable")])
async def test_no_start_at_all_names_the_override(
    down: set[str], reason: str, stack: FakeStack, tmp_path: Path
) -> None:
    stack.alerts.clear()
    stack.down = down
    with pytest.raises(StartUnknownError, match=f"{reason}.*--started-at"):
        await export(stack, tmp_path)
    assert not stack.prometheus.called


async def test_a_start_in_the_future_is_refused(stack: FakeStack, tmp_path: Path) -> None:
    with pytest.raises(StartUnknownError, match="clocks"):
        await export(stack, tmp_path, now=ALERT_AT)


@pytest.mark.parametrize("stamp", ["20261228T101500Z", "20261228T100001Z", "20269999T100000Z"])
def test_incident_id_must_hold_a_full_hour(stamp: str, tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        ExportRequest(incident_id=f"inc-{stamp}-3fa9c1", out_dir=tmp_path)


@pytest.mark.parametrize(("seconds", "warned"), [(119, True), (120, False)])
async def test_short_time_after_the_start_is_reported(
    seconds: int, warned: bool, stack: FakeStack, tmp_path: Path
) -> None:
    with capture_logs() as logs:
        await export(stack, tmp_path, now=ALERT_AT + timedelta(seconds=seconds))
    assert any(e["event"] == "snapshot_ends_soon_after_start" for e in logs) is warned


async def test_wait_after_alert_delays_only_the_second_phase(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = ALERT_AT + timedelta(seconds=30)
    calls_at_sleep: list[tuple[float, int, int]] = []

    async def sleep(seconds: float) -> None:
        nonlocal now
        calls_at_sleep.append((seconds, stack.alertmanager.call_count, stack.prometheus.call_count))
        now += timedelta(seconds=seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    request = ExportRequest(incident_id=INCIDENT_ID, out_dir=tmp_path, wait_after_alert_s=180)
    async with httpx.AsyncClient() as client:
        sources = TelemetrySources.from_settings(stack.settings, client)
        await export_snapshot(request, sources, lambda: now)
    assert calls_at_sleep == [(150, 1, 0)]
    assert stack.prometheus.calls.last.request.url.params["end"] == "2026-12-28T10:19:47.318000Z"


async def test_since_never_reaches_the_snapshot_or_the_log(stack: FakeStack, tmp_path: Path) -> None:
    since = INJECTED_AT - timedelta(seconds=13)  # no telemetry of the fake stack has this time
    with capture_logs() as logs:
        layout = await export(stack, tmp_path / "out", since=since)
    texts = [path.read_text(encoding="utf-8") for path in layout.root.glob("*.json")]
    texts += [str(pq.read_table(path).to_pylist()) for path in layout.root.glob("*.parquet")]
    texts += [str(logs), layout.root.name]
    clock_time, unix_time = since.strftime("%H:%M:%S"), str(int(since.timestamp()))
    assert clock_time == "10:15:34"
    assert not [text for text in texts if clock_time in text or unix_time in text]
    assert not [text for text in texts if "since" in text]
