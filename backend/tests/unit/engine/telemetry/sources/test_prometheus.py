from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx

from copilot.engine.telemetry.models import MetricPoint, TimeWindow
from copilot.engine.telemetry.sources import PrometheusSource, TelemetrySourceError

BASE = "http://prometheus.test"
URL = f"{BASE}/api/v1/query_range"
START_S = 1_796_119_200  # 2026-12-01T10:00:00Z


def matrix(*series: list[list[Any]]) -> dict[str, Any]:  # raw Prometheus JSON
    result = [{"metric": {}, "values": values} for values in series]
    return {"status": "success", "data": {"resultType": "matrix", "result": result}}


@pytest.fixture
def source(client: httpx.AsyncClient) -> PrometheusSource:
    return PrometheusSource(client, BASE)


async def test_prometheus_parses_matrix_to_utc_points(
    source: PrometheusSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json=matrix([[START_S, "0.25"], [START_S + 15.5, "1e-3"]]))
    points = await source.range("up", window, 15)
    assert points == [
        MetricPoint(ts=window.start, value=0.25),
        MetricPoint(ts=window.start + timedelta(seconds=15, milliseconds=500), value=0.001),
    ]
    assert points[0].ts.tzinfo == UTC


async def test_prometheus_sends_rfc3339_utc_and_step(
    source: PrometheusSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.get(URL).respond(json=matrix())
    await source.range('up{job="a&b"}', window, 15)
    assert dict(route.calls.last.request.url.params) == {
        "query": 'up{job="a&b"}',
        "start": "2026-12-01T10:00:00.000000Z",
        "end": "2026-12-01T11:00:00.000000Z",
        "step": "15",
    }


async def test_prometheus_raises_small_steps_to_the_minimum(
    source: PrometheusSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.get(URL).respond(json=matrix())
    await source.range("up", window, 1)
    assert route.calls.last.request.url.params["step"] == "15"


async def test_prometheus_drops_nan_and_infinite_samples(
    source: PrometheusSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    values = ["NaN", "+Inf", "-Inf", "2"]
    respx_mock.get(URL).respond(json=matrix([[START_S + 15 * i, v] for i, v in enumerate(values)]))
    points = await source.range("up", window, 15)
    assert points == [MetricPoint(ts=datetime(2026, 12, 1, 10, 0, 45, tzinfo=UTC), value=2.0)]


async def test_prometheus_window_end_is_exclusive(
    source: PrometheusSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json=matrix([[START_S + 3585, "1"], [START_S + 3600, "2"]]))
    assert [point.value for point in await source.range("up", window, 15)] == [1.0]


async def test_prometheus_no_series_is_empty(
    source: PrometheusSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json=matrix())
    assert await source.range("up", window, 15) == []


async def test_prometheus_error_status_raises(
    source: PrometheusSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json={"status": "error", "errorType": "timeout", "error": "too slow"})
    with pytest.raises(TelemetrySourceError, match="timeout"):
        await source.range("up", window, 15)


async def test_prometheus_refuses_to_mix_several_series(
    source: PrometheusSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json=matrix([[START_S, "1"]], [[START_S, "2"]]))
    with pytest.raises(TelemetrySourceError, match="expected one series, got 2"):
        await source.range("up", window, 15)


async def test_prometheus_keeps_first_sample_when_start_has_microseconds(
    source: PrometheusSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    shifted = TimeWindow(start=window.start + timedelta(microseconds=1500), end=window.end)
    respx_mock.get(URL).respond(json=matrix([[START_S + 0.001, "1"], [START_S + 15.001, "2"]]))
    assert [point.value for point in await source.range("up", shifted, 15)] == [1.0, 2.0]
