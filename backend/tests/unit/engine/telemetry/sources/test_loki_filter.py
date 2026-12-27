import asyncio
from typing import Any

import httpx
import pytest
import respx

from copilot.engine.telemetry import LogLevel, TimeWindow
from copilot.engine.telemetry.sources import LineFilter, LokiSource, TelemetrySourceError
from copilot.engine.telemetry.sources.timestamps import to_unix_ns
from tests.unit.engine.telemetry.sources.fake_loki import Entry, FakeLoki

BASE = "http://loki.test"
QUERY = f"{BASE}/loki/api/v1/query"


@pytest.fixture
def source(client: httpx.AsyncClient) -> LokiSource:
    return LokiSource(client, BASE)


@pytest.fixture
def lines(window: TimeWindow, respx_mock: respx.MockRouter) -> FakeLoki:
    start = to_unix_ns(window.start)
    fake = FakeLoki([Entry(start + n, "odd" if n % 2 else f"even {n}") for n in range(20)])
    respx_mock.get(f"{BASE}/loki/api/v1/query_range").mock(side_effect=fake)
    return fake


def only_even(**bounds: Any) -> LineFilter:
    return LineFilter(' | x="1"', lambda record: record.message.startswith("even"), page_size=3, **bounds)


@pytest.mark.parametrize("newest", [False, True])
async def test_rejected_lines_do_not_use_up_the_limit(
    source: LokiSource, window: TimeWindow, lines: FakeLoki, newest: bool
) -> None:
    fetched = await source.query("gateway", window, 4, newest=newest, where=only_even())
    kept = range(12, 20, 2) if newest else range(0, 8, 2)
    assert [record.message for record in fetched.items] == [f"even {n}" for n in kept]
    assert fetched.truncated
    assert lines.requests[0]["query"] == '{service_name="gateway"} | x="1"'
    everything = await source.query("gateway", window, 10, newest=newest, where=only_even())
    assert (len(everything.items), everything.truncated) == (10, False)


async def test_scanned_lines_are_bounded(source: LokiSource, window: TimeWindow, lines: FakeLoki) -> None:
    fetched = await source.query("gateway", window, 10, where=only_even(max_scanned=6))
    assert (len(fetched.items), fetched.truncated, len(lines.requests)) == (3, True, 2)


async def test_deadline_returns_what_was_read(
    source: LokiSource, window: TimeWindow, lines: FakeLoki, respx_mock: respx.MockRouter
) -> None:
    async def slow_after_two(request: httpx.Request) -> httpx.Response:
        if len(lines.requests) >= 2:
            await asyncio.sleep(60)
        return lines(request)

    respx_mock.get(f"{BASE}/loki/api/v1/query_range").mock(side_effect=slow_after_two)
    soon = asyncio.get_running_loop().time() + 0.3
    fetched = await source.query("gateway", window, 10, where=only_even(deadline=soon))
    assert (len(fetched.items), fetched.truncated) == (3, True)
    with pytest.raises(TelemetrySourceError, match="in time"):
        await source.query("gateway", window, 10, where=only_even(deadline=soon))


async def test_counts_add_up_the_spellings_of_a_level(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    samples = [({"severity_text": "warning"}, "2"), ({"severity_text": "WARN"}, "3"), ({}, "4")]
    result: list[Any] = [{"metric": metric, "value": [1.5, count]} for metric, count in samples]
    body = {"status": "success", "data": {"resultType": "vector", "result": result}}
    route = respx_mock.get(QUERY).respond(json=body)
    assert await source.count_by_level("gateway", window) == {LogLevel.WARN: 5, LogLevel.INFO: 4}
    params = route.calls.last.request.url.params
    assert '{service_name="gateway"}[3600000ms]' in params["query"]
    assert int(params["time"]) == to_unix_ns(window.end) - 1


async def test_failed_count_is_an_error(
    source: LokiSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(QUERY).respond(json={"status": "error"})
    with pytest.raises(TelemetrySourceError):
        await source.count_by_level("gateway", window)
