from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from fault_injector.errors import InjectorError
from fault_injector.recording.telemetry import Telemetry

START = datetime(2026, 12, 26, 18, 0, tzinfo=UTC)
END = START + timedelta(minutes=5, seconds=30)
LOKI = "http://127.0.0.1:3100/loki/api/v1/query_range"
ALERTS = "http://127.0.0.1:9093/api/v2/alerts"


def _points(*seconds: int) -> httpx.Response:
    values = [[START.timestamp() + second, "12"] for second in seconds]
    result = [{"metric": {}, "values": values}] if values else []
    return httpx.Response(200, json={"data": {"result": result}})


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (range(0, 301, 30), 0),
        ([0, 30, 60, 90, 180, 210, 240, 270, 300], 60),
        (range(120, 301, 30), 90),
        (range(0, 181, 30), 90),
        ([], 270),
    ],
)
@respx.mock
def test_longest_silence(seconds: range, expected: float) -> None:
    respx.get(LOKI).mock(return_value=_points(*seconds))
    assert Telemetry().longest_silence_s(START, END) == expected


@respx.mock
def test_first_alert_that_started_after_the_fault() -> None:
    starts = ["2026-12-26T17:59:00Z", "2026-12-26T18:03:00.040Z", "2026-12-26T18:02:00.040Z"]
    symptoms = ["latency", "error_rate", "latency"]
    alerts = [
        {"startsAt": start, "labels": {"symptom": symptom}}
        for start, symptom in zip(starts, symptoms, strict=True)
    ]
    respx.get(ALERTS).mock(return_value=httpx.Response(200, json=alerts))
    found = Telemetry().alert_firing_since(START)
    assert found == (START + timedelta(minutes=2, microseconds=40_000), "latency")
    assert Telemetry().alert_firing_since(END) is None


@respx.mock
def test_checkout_p95() -> None:
    route = respx.get("http://127.0.0.1:9090/api/v1/query")
    route.mock(return_value=httpx.Response(200, json={"data": {"result": [{"value": [1, "69.1"]}]}}))
    assert Telemetry().checkout_p95_ms(START, END) == 69.1
    assert "[330s]" in route.calls.last.request.url.params["query"]
    empty: list[dict[str, list[object]]] = []
    for nothing in (empty, [{"value": [1, "NaN"]}]):
        route.mock(return_value=httpx.Response(200, json={"data": {"result": nothing}}))
        with pytest.raises(InjectorError, match="no checkout latency"):
            Telemetry().checkout_p95_ms(START, END)


@respx.mock
def test_alert_names_and_unreachable_backend() -> None:
    route = respx.get("http://127.0.0.1:9090/api/v1/query")
    series = [{"metric": {"alertname": "GatewayHighLatency"}, "value": [1, "4"]}]
    route.mock(return_value=httpx.Response(200, json={"data": {"result": series}}))
    assert Telemetry().alerts_since(START, END) == ["GatewayHighLatency"]
    assert 'alertstate=~"firing"' in route.calls.last.request.url.params["query"]
    route.mock(return_value=httpx.Response(503))
    with pytest.raises(InjectorError, match="did not answer"):
        Telemetry().alerts_since(START, END, pending=True)
