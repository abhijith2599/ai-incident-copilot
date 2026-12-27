"""An answer from part of the data says so, and a call leaves nothing running."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx

from copilot.engine.telemetry import (
    LogLevel,
    LogQuery,
    MetricName,
    QueryResult,
    TelemetryProvider,
    TimeWindow,
    TraceQuery,
    UnavailableReason,
)
from copilot.engine.telemetry.live import logs, scan
from copilot.engine.telemetry.sources.timestamps import to_rfc3339, to_unix_ns
from tests.unit.engine.telemetry.contract.live_backend import Handler, intercept, live_provider
from tests.unit.engine.telemetry.contract.scenario import FULL, SERVICES, Scenario, at, incident, log, trace

Ask = Callable[[TelemetryProvider], Awaitable[QueryResult[Any]]]  # any item type
LOGS: dict[str, Ask] = {
    "examples": lambda p: p.log_examples("gateway", FULL, LogQuery()),
    "signatures": lambda p: p.error_signatures("gateway", FULL),
}
TRACES: dict[str, Ask] = {
    "traces": lambda p: p.traces("gateway", FULL, TraceQuery(limit=50)),
    "graph": lambda p: p.service_graph(FULL, SERVICES),
}


def busy() -> Scenario:
    """One failed request with one error line in every minute of the window."""
    return Scenario(
        logs=[log("ledger failed", 60 * n + 1, level=LogLevel.ERROR) for n in range(30)],
        spans=[span for n in range(30) for span in _numbered(n)],
    )


def _numbered(n: int, error: bool = True) -> list[Any]:
    return [s.model_copy(update={"trace_id": f"{n + 1:032x}"}) for s in trace("1", 60 * n + 10, 100, error)]


def _is_range(request: httpx.Request) -> bool:
    """Whether lines are read, and not only looked for to see whether anybody was recording."""
    params = request.url.params
    return request.url.path.endswith("/query_range") and not params["query"].startswith("{service_name=~")


class Hanging:
    """Never answers the requests that `is_stuck` picks, and counts those still waiting."""

    def __init__(self, is_stuck: Callable[[httpx.Request], bool]) -> None:
        self.is_stuck = is_stuck
        self.waiting = 0
        self.started = 0

    async def __call__(self, inner: Handler, request: httpx.Request) -> httpx.Response:
        if not self.is_stuck(request):
            return inner(request)
        self.waiting += 1
        self.started += 1
        try:
            await asyncio.sleep(60)
        finally:
            self.waiting -= 1
        raise AssertionError


@pytest.mark.parametrize("name", LOGS)
async def test_lost_part_of_the_lines_is_reported(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    provider = live_provider(busy(), router, http_client)
    assert (await LOGS[name](provider)).truncated is False

    def lose_second_part(inner: Handler, request: httpx.Request) -> httpx.Response:
        is_lost = _is_range(request) and int(request.url.params["start"]) == to_unix_ns(at(450))
        return httpx.Response(500) if is_lost else inner(request)

    intercept(router, "logs", lose_second_part)
    result = await LOGS[name](provider)
    assert (result.status, result.truncated) == ("ok", True)


@pytest.mark.parametrize("name", LOGS)
async def test_lines_without_any_part_are_unavailable(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    provider = live_provider(busy(), router, http_client)
    intercept(router, "logs", lambda inner, r: httpx.Response(500) if _is_range(r) else inner(r))
    assert (await LOGS[name](provider)).reason is UnavailableReason.SOURCE_UNAVAILABLE


@pytest.mark.parametrize("name", LOGS)
async def test_cut_part_of_the_lines_is_reported(
    router: respx.MockRouter, http_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(logs, "MAX_LINES_PER_PART", 5)
    result = await LOGS[name](live_provider(busy(), router, http_client))
    assert (result.status, result.truncated) == ("ok", True)


@pytest.mark.parametrize("name", LOGS)
async def test_failed_count_stops_the_reading(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    provider = live_provider(busy(), router, http_client)
    stuck = Hanging(_is_range)

    async def fail_count(inner: Handler, request: httpx.Request) -> httpx.Response:
        if _is_range(request):
            return await stuck(inner, request)
        if request.url.path.endswith("/query_range"):
            return inner(request)
        await asyncio.sleep(0.05)
        return httpx.Response(500)

    intercept(router, "logs", fail_count)
    async with asyncio.timeout(5):
        result = await LOGS[name](provider)
    assert result.reason is UnavailableReason.SOURCE_UNAVAILABLE
    assert (stuck.started, stuck.waiting) == (logs.LOG_PARTS, 0)


@pytest.mark.parametrize("name", TRACES)
async def test_lost_slice_of_the_traces_is_reported(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    provider = live_provider(busy(), router, http_client)
    assert (await TRACES[name](provider)).truncated is False

    def lose_a_minute(inner: Handler, request: httpx.Request) -> httpx.Response:
        start = request.url.params.get("query.startTimeMin", "")
        is_lost = to_rfc3339(at(600)) <= start < to_rfc3339(at(660))
        return httpx.Response(500) if is_lost else inner(request)

    intercept(router, "spans", lose_a_minute)
    result = await TRACES[name](provider)
    assert (result.status, result.truncated) == ("ok", True)


@pytest.mark.parametrize("name", TRACES)
async def test_slow_traces_become_a_sample_and_nothing_keeps_running(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    provider = live_provider(busy(), router, http_client, deadline_s=2)
    late = to_rfc3339(at(1200))
    stuck = Hanging(lambda request: request.url.params.get("query.startTimeMin", "") >= late)
    intercept(router, "spans", stuck)
    result = await TRACES[name](provider)
    assert (result.status, result.truncated, bool(result.items)) == ("ok", True, True)
    assert stuck.started > 0
    assert stuck.waiting == 0


@pytest.mark.parametrize("name", LOGS)
async def test_slow_lines_become_a_sample(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    provider = live_provider(busy(), router, http_client, deadline_s=2)
    late = to_unix_ns(at(900))
    stuck = Hanging(lambda request: _is_range(request) and int(request.url.params["start"]) >= late)
    intercept(router, "logs", stuck)
    result = await LOGS[name](provider)
    assert (result.status, result.truncated, bool(result.items)) == ("ok", True, True)
    assert (stuck.started > 0, stuck.waiting) == (True, 0)


async def test_failures_outside_the_sample_are_still_in_the_graph(
    router: respx.MockRouter, http_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scan, "MAX_FETCHED_TRACES", 3)
    spans = [span for n in range(30) for span in _numbered(n, error=n == 20)]
    provider = live_provider(Scenario(spans=spans), router, http_client)
    result = await provider.service_graph(FULL, SERVICES)
    edge = result.items[0]
    assert (edge.errors, edge.unsampled_errors, result.truncated) == (0, 1, True)
    assert 0 < edge.calls <= 6
    assert edge.last_seen >= at(20 * 60)


@pytest.mark.parametrize("has_current", [True, False])
async def test_alerts_without_their_history(
    router: respx.MockRouter, http_client: httpx.AsyncClient, has_current: bool
) -> None:
    scenario = Scenario(alerts=incident().alerts if has_current else [])
    result = await live_provider(scenario, router, http_client, frozenset({"metrics"})).alerts(FULL)
    if has_current:
        assert (len(result.items), result.truncated) == (1, True)
    else:
        assert result.reason is UnavailableReason.SOURCE_UNAVAILABLE


async def test_unlevelled_lines_count_as_info(
    router: respx.MockRouter, http_client: httpx.AsyncClient
) -> None:
    bare = log("banner", 1, attributes={"severity_text": None, "detected_level": None})
    provider = live_provider(Scenario(logs=[bare]), router, http_client)
    for minimum, count in ((LogLevel.INFO, 1), (LogLevel.WARN, 0)):
        result = await provider.search_logs("gateway", FULL, LogQuery(min_level=minimum))
        assert (result.status, len(result.items)) == ("ok", count)


async def test_samples_of_a_window_that_starts_between_two(
    router: respx.MockRouter, http_client: httpx.AsyncClient
) -> None:
    provider = live_provider(incident(), router, http_client)
    start = at(16) + timedelta(microseconds=5)
    for end, times in ((at(46), [at(30), at(45)]), (at(20), [])):
        asked = TimeWindow(start=start, end=end)
        result = await provider.metric_range("gateway", MetricName.ERROR_RATE, asked, None)
        assert (result.status, [point.ts for point in result.items]) == ("ok", times)
