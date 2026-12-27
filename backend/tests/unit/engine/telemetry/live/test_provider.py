"""What only the live provider can run into: slow and endless backends."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx

from copilot.core.config import Settings
from copilot.engine.telemetry import (
    LogLevel,
    LogQuery,
    QueryResult,
    TimeWindow,
    TraceQuery,
    UnavailableReason,
)
from copilot.engine.telemetry.live import logql
from copilot.engine.telemetry.live.provider import LiveProvider
from copilot.engine.telemetry.sources import TelemetrySources
from tests.unit.engine.telemetry.analysis.builders import START
from tests.unit.engine.telemetry.sources.fake_loki import Entry, streams

WINDOW = TimeWindow(start=START, end=START + timedelta(hours=1))


@pytest.fixture
def provider(http_client: httpx.AsyncClient) -> LiveProvider:
    sources = TelemetrySources.from_settings(Settings(), http_client)
    return LiveProvider(sources, clock=lambda: WINDOW.end, deadline_s=0.3)


@pytest.mark.parametrize("call", ["logs", "signatures", "traces", "graph", "trace", "alerts"])
async def test_backend_that_never_answers_is_given_up(
    provider: LiveProvider, router: respx.MockRouter, call: str
) -> None:
    async def hang(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(60)
        raise AssertionError

    router.get(url__startswith="http://").mock(side_effect=hang)
    asked: dict[str, Callable[[], Awaitable[QueryResult[Any]]]] = {  # any item type
        "logs": lambda: provider.search_logs("gateway", WINDOW, LogQuery()),
        "signatures": lambda: provider.error_signatures("gateway", WINDOW),
        "traces": lambda: provider.traces("gateway", WINDOW, TraceQuery()),
        "graph": lambda: provider.service_graph(WINDOW, frozenset({"gateway"})),
        "trace": lambda: provider.trace("a" * 32),
        "alerts": lambda: provider.alerts(WINDOW),
    }
    async with asyncio.timeout(5):
        result = await asked[call]()
    assert result.reason is UnavailableReason.SOURCE_UNAVAILABLE


async def test_endless_lines_that_do_not_match_end_in_a_truncated_answer(
    http_client: httpx.AsyncClient, router: respx.MockRouter
) -> None:
    served = 0

    def full_page(request: httpx.Request) -> httpx.Response:
        nonlocal served
        start, limit = int(request.url.params["start"]), int(request.url.params["limit"])
        served += limit
        return httpx.Response(200, json=streams([Entry(start + n, "other") for n in range(limit)]))

    router.get(url__startswith=str(Settings().loki_url)).mock(side_effect=full_page)
    router.get(url__startswith=str(Settings().prometheus_url)).respond(500)
    sources = TelemetrySources.from_settings(Settings(), http_client)
    provider = LiveProvider(sources, clock=lambda: WINDOW.end)
    result = await provider.search_logs("gateway", WINDOW, LogQuery(min_level=LogLevel.ERROR, limit=5))
    assert (result.status, result.items, result.truncated) == ("ok", [], True)
    assert logql.MAX_SCANNED_LINES <= served <= logql.MAX_SCANNED_LINES * 1.1
