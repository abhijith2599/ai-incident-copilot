from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx

from copilot.engine.telemetry.models import TimeWindow
from copilot.engine.telemetry.sources import AlertmanagerSource

BASE = "http://alertmanager.test"
URL = f"{BASE}/api/v2/alerts"


def raw_alert(fingerprint: str, starts_at: str, ends_at: str = "2026-12-01T12:00:00.000Z") -> dict[str, Any]:
    return {
        "fingerprint": fingerprint,
        "labels": {"alertname": "GatewayHighErrorRate", "service": "gateway", "symptom": "error_rate"},
        "annotations": {},
        "startsAt": starts_at,
        "endsAt": ends_at,
        "status": {"state": "active", "silencedBy": [], "inhibitedBy": []},
    }


@pytest.fixture
def source(client: httpx.AsyncClient, window: TimeWindow) -> AlertmanagerSource:
    return AlertmanagerSource(client, BASE, clock=lambda: window.end)


async def test_alertmanager_filters_to_window(
    source: AlertmanagerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    raw = [
        raw_alert("late", "2026-12-01T10:30:00.123456789Z"),
        raw_alert("offset", "2026-12-01T15:30:00+05:30"),
        raw_alert("at-end", "2026-12-01T11:00:00Z"),
        raw_alert("before", "2026-12-01T09:59:59Z"),
    ]
    respx_mock.get(URL).respond(json=raw)
    alerts = await source.alerts(window)
    assert [alert.fingerprint for alert in alerts] == ["offset", "late"]
    assert alerts[0].starts_at == window.start
    assert alerts[1].starts_at == window.start + timedelta(minutes=30, microseconds=123_456)
    assert alerts[1].name == "GatewayHighErrorRate"


@pytest.mark.parametrize("ends_at", ["2026-12-01T12:00:00Z", "0001-01-01T00:00:00.000Z"])
async def test_alertmanager_future_or_zero_end_is_firing(
    ends_at: str, source: AlertmanagerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json=[raw_alert("f", "2026-12-01T10:10:00Z", ends_at)])
    alert = (await source.alerts(window))[0]
    assert (alert.status, alert.ends_at) == ("firing", None)


async def test_alertmanager_past_end_is_resolved(
    source: AlertmanagerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json=[raw_alert("f", "2026-12-01T10:10:00Z", "2026-12-01T10:20:00Z")])
    alert = (await source.alerts(window))[0]
    assert (alert.status, alert.ends_at) == ("resolved", window.start + timedelta(minutes=20))


async def test_alertmanager_no_alerts_is_empty(
    source: AlertmanagerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json=[])
    assert await source.alerts(window) == []


async def test_alertmanager_current_lists_every_alert_oldest_first(
    source: AlertmanagerSource, respx_mock: respx.MockRouter
) -> None:
    raw = [raw_alert("new", "2026-12-01T10:30:00Z"), raw_alert("yesterday", "2026-11-30T10:00:00Z")]
    respx_mock.get(URL).respond(json=raw)
    assert [alert.fingerprint for alert in await source.current()] == ["yesterday", "new"]
