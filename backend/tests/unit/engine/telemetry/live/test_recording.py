"""What an answer says about a window that was recorded only in part."""

from datetime import timedelta

import httpx
import pytest
import respx

from copilot.engine.telemetry import (
    LogLevel,
    LogQuery,
    LogRecord,
    MetricName,
    MetricPoint,
    TimeWindow,
    TraceQuery,
    UnavailableReason,
)
from tests.unit.engine.telemetry.contract.live_backend import live_provider
from tests.unit.engine.telemetry.contract.scenario import (
    END,
    FULL,
    SERVICES,
    START,
    Scenario,
    at,
    incident,
    log,
    trace,
)
from tests.unit.engine.telemetry.live.test_coverage import ALL, LOGS, TRACES

FORGOTTEN = TimeWindow(start=START - timedelta(hours=1), end=at(900))


def recent() -> Scenario:
    """Only the second half of the window has data, and nothing in it is wrong."""
    points = [MetricPoint(ts=at(900 + 15 * n), value=0) for n in range(60)]
    return Scenario(
        logs=[log("request", 1700)],
        spans=[span for n in range(9) for span in trace(f"{n + 1:x}", 900 + n, 100)],
        metrics={("gateway", MetricName.ERROR_RATE): points},
        alerts=incident().alerts,
    )


@pytest.mark.parametrize("name", ALL)
async def test_window_begins_where_the_recording_does(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    scenario = recent()
    scenario.outage = FORGOTTEN
    result = await ALL[name](live_provider(scenario, router, http_client), FULL)
    assert (result.status, result.window) == ("ok", TimeWindow(start=at(900), end=END))
    assert result.truncated is False


@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize(("start", "end"), [(600, 900), (1500, 1801)])
async def test_later_outage_makes_the_answer_incomplete(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str, start: float, end: float
) -> None:
    scenario = incident()
    assert (await ALL[name](live_provider(scenario, router, http_client), FULL)).truncated is False
    scenario.outage = TimeWindow(start=at(start), end=at(end))
    result = await ALL[name](live_provider(scenario, router, http_client), FULL)
    assert (result.status, result.window, result.truncated) == ("ok", None, True)


@pytest.mark.parametrize("name", ALL)
async def test_a_missed_scrape_is_no_outage(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    scenario = incident()
    scenario.outage = TimeWindow(start=at(600), end=at(630))
    result = await ALL[name](live_provider(scenario, router, http_client), FULL)
    assert (result.status, result.window, result.truncated) == ("ok", None, False)


@pytest.mark.parametrize("name", LOGS | TRACES)
async def test_nobody_knows_about_outages_without_the_metrics(
    router: respx.MockRouter, http_client: httpx.AsyncClient, name: str
) -> None:
    provider = live_provider(incident(), router, http_client, frozenset({"metrics"}))
    result = await ALL[name](provider, FULL)
    assert (result.status, result.truncated) == ("ok", True)


async def test_no_traces_and_no_metrics_is_no_answer(
    router: respx.MockRouter, http_client: httpx.AsyncClient
) -> None:
    scenario = Scenario(spans=trace("1", 0, 100))
    provider = live_provider(scenario, router, http_client, frozenset({"metrics"}))
    later = TimeWindow(start=at(600), end=at(900))
    for result in (
        await provider.traces("gateway", later, TraceQuery()),
        await provider.service_graph(later, SERVICES),
    ):
        assert result.reason is UnavailableReason.SOURCE_UNAVAILABLE


def many(count: int, text: str) -> list[LogRecord]:
    return [log(f"{text} {n}", n / 10, level=LogLevel.WARN) for n in range(count)]


@pytest.mark.parametrize(("count", "is_cut"), [(5000, False), (5001, True)])
async def test_size_of_the_window_and_not_the_matches_decides_what_a_search_admits(
    router: respx.MockRouter, http_client: httpx.AsyncClient, count: int, is_cut: bool
) -> None:
    """Otherwise a guess that hits a masked secret in many lines would look different from a wrong one."""
    secret = "gsk_" + "Ab3" * 10
    provider = live_provider(Scenario(logs=many(count, f"key {secret} refused")), router, http_client)
    for guess in (secret[:8], "no-such-text"):
        query = LogQuery(contains=guess)
        lines = await provider.search_logs("gateway", FULL, query)
        assert (lines.status, lines.items, lines.truncated) == ("ok", [], is_cut)
        examples = await provider.log_examples("gateway", FULL, query)
        assert (examples.items[0].matched, examples.truncated) == (0, is_cut)


async def test_process_starts_of_a_busy_service_are_complete(
    router: respx.MockRouter, http_client: httpx.AsyncClient
) -> None:
    logs = [*many(5001, "request"), log("Started server process [1]", 700)]
    result = await live_provider(Scenario(logs=logs), router, http_client).process_starts("gateway", FULL)
    assert (result.items, result.truncated) == ([at(700)], False)
