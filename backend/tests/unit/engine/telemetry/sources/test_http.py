"""Failure handling shared by every HTTP source."""

import httpx
import pytest
import respx
from structlog.testing import capture_logs

from copilot.engine.telemetry.models import TimeWindow
from copilot.engine.telemetry.sources import (
    AlertmanagerSource,
    JaegerSource,
    LokiSource,
    PrometheusSource,
    TelemetrySourceError,
)

BASE = "http://telemetry.test"
SOURCES = ["prometheus", "loki", "jaeger", "alertmanager"]


async def call(name: str, client: httpx.AsyncClient, window: TimeWindow, base: str = BASE) -> object:
    if name == "prometheus":
        return await PrometheusSource(client, base).range("up", window, 15)
    if name == "loki":
        return await LokiSource(client, base).query("gateway", window, 10)
    if name == "jaeger":
        return await JaegerSource(client, base).spans("gateway", window, 10)
    return await AlertmanagerSource(client, base).alerts(window)


@pytest.mark.parametrize("name", SOURCES)
@pytest.mark.parametrize("failure", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
async def test_unreachable_backend_is_an_error_not_an_empty_result(
    name: str, failure: Exception, client: httpx.AsyncClient, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(url__startswith=BASE).mock(side_effect=failure)
    with pytest.raises(TelemetrySourceError, match=f"{name}: {type(failure).__name__}") as caught:
        await call(name, client, window)
    assert caught.value.code == "telemetry.source"


@pytest.mark.parametrize("name", SOURCES)
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(503, text="overloaded"),
        httpx.Response(404, text="404 page not found"),
        httpx.Response(302, headers={"location": "http://elsewhere.test"}),
        httpx.Response(200, text="<html>login</html>"),
        httpx.Response(200, json={"unexpected": True}),
    ],
    ids=["503", "404", "redirect", "html", "wrong-shape"],
)
async def test_bad_response_is_an_error_not_an_empty_result(
    name: str,
    response: httpx.Response,
    client: httpx.AsyncClient,
    window: TimeWindow,
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.get(url__startswith=BASE).mock(return_value=response)
    with pytest.raises(TelemetrySourceError, match=name):
        await call(name, client, window)


@pytest.mark.parametrize("name", SOURCES)
async def test_url_credentials_stay_out_of_logs_and_errors(
    name: str, client: httpx.AsyncClient, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(url__regex=r".*").respond(500)
    with capture_logs() as logs, pytest.raises(TelemetrySourceError) as caught:
        await call(name, client, window, base="http://reader:hunter2@telemetry.test")
    assert logs[0]["event"] == "telemetry_source_failed"
    assert "hunter2" not in f"{logs} {caught.value}"


async def test_trailing_slash_in_base_url_is_tolerated(
    client: httpx.AsyncClient, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.get(f"{BASE}/api/v2/alerts").respond(json=[])
    await call("alertmanager", client, window, base=f"{BASE}/")
    assert route.called
