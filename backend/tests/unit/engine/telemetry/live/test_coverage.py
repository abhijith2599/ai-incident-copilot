"""A window nobody collected is not a quiet one."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx

from copilot.engine.telemetry import (
    LogQuery,
    MetricName,
    QueryResult,
    TelemetryProvider,
    TimeWindow,
    TraceQuery,
    UnavailableReason,
)
from tests.unit.engine.telemetry.contract.live_backend import live_provider
from tests.unit.engine.telemetry.contract.scenario import END, FULL, SERVICES, at, incident, trace, window

Ask = Callable[[TelemetryProvider, TimeWindow], Awaitable[QueryResult[Any]]]  # any item type
METRICS: dict[str, Ask] = {
    "metric": lambda p, w: p.metric_range("gateway", MetricName.ERROR_RATE, w),
    "samples": lambda p, w: p.metric_range("gateway", MetricName.ERROR_RATE, w, None),
    "alerts": lambda p, w: p.alerts(w),
}
LOGS: dict[str, Ask] = {
    "logs": lambda p, w: p.search_logs("gateway", w, LogQuery()),
    "examples": lambda p, w: p.log_examples("gateway", w, LogQuery()),
    "signatures": lambda p, w: p.error_signatures("gateway", w),
    "starts": lambda p, w: p.process_starts("gateway", w),
}
TRACES: dict[str, Ask] = {
    "traces": lambda p, w: p.traces("gateway", w, TraceQuery()),
    "graph": lambda p, w: p.service_graph(w, SERVICES),
}
ALL = METRICS | LOGS | TRACES


@pytest.mark.parametrize("name", ALL)
async def test_time_when_the_stack_was_off_is_not_covered(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    scenario = incident()
    scenario.alerts = []
    quiet = window(1000, 1100)
    running = await ALL[name](live_provider(scenario, router, http_client), quiet)
    assert (running.status, running.truncated) == ("ok", False)
    scenario.outage = window(900, 1200)
    off = await ALL[name](live_provider(scenario, router, http_client), quiet)
    assert off.reason is UnavailableReason.OUTSIDE_COVERAGE


@pytest.mark.parametrize("name", METRICS | LOGS)
async def test_retention_comes_from_the_settings(
    router: respx.MockRouter, http_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv("PROM_RETENTION" if name in METRICS else "LOKI_RETENTION", "25m")
    provider = live_provider(incident(), router, http_client)
    result = await ALL[name](provider, FULL)
    assert (result.status, result.window) == ("ok", TimeWindow(start=at(300), end=END))
    gone = await ALL[name](provider, window(0, 200))
    assert gone.reason is UnavailableReason.OUTSIDE_COVERAGE


@pytest.mark.parametrize("name", METRICS | LOGS)
async def test_nothing_is_kept_for_longer_than_a_day_by_default(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    old = END - timedelta(hours=24, minutes=1)
    result = await ALL[name](
        live_provider(incident(), router, http_client), TimeWindow(start=old - timedelta(hours=1), end=old)
    )
    assert result.reason is UnavailableReason.OUTSIDE_COVERAGE


@pytest.mark.parametrize("name", TRACES)
async def test_traces_the_backend_forgot_are_not_covered(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    scenario = incident()
    scenario.spans = [span for n in range(6) for span in trace(f"{n:x}", 600 + n, 100)]
    provider = live_provider(scenario, router, http_client)
    result = await TRACES[name](provider, FULL)
    assert result.window == TimeWindow(start=at(600), end=END)
    gone = await TRACES[name](provider, window(0, 500))
    assert gone.reason is UnavailableReason.OUTSIDE_COVERAGE


async def test_old_deploys_are_known(router: respx.MockRouter, http_client: httpx.AsyncClient) -> None:
    provider = live_provider(incident(), router, http_client)
    old = TimeWindow(start=END - timedelta(days=9), end=END - timedelta(days=9, hours=-1))
    result = await provider.deploys(old)
    assert (result.status, result.items, result.window) == ("ok", [], None)
