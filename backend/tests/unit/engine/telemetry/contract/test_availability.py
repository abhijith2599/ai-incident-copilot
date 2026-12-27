import re
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest

from copilot.engine.telemetry import (
    LogQuery,
    MetricName,
    QueryResult,
    TelemetryProvider,
    TimeWindow,
    TraceQuery,
    UnavailableReason,
)
from tests.unit.engine.telemetry.contract.conftest import Serve
from tests.unit.engine.telemetry.contract.scenario import FULL, SECOND_SHA, SERVICES, START, incident

Ask = Callable[[TelemetryProvider, str, TimeWindow], Awaitable[QueryResult[Any]]]  # any item type
BY_SERVICE: dict[str, tuple[str, Ask]] = {
    "metric_range": ("metrics", lambda p, s, w: p.metric_range(s, MetricName.ERROR_RATE, w)),
    "search_logs": ("logs", lambda p, s, w: p.search_logs(s, w, LogQuery())),
    "log_examples": ("logs", lambda p, s, w: p.log_examples(s, w, LogQuery())),
    "process_starts": ("logs", lambda p, s, w: p.process_starts(s, w)),
    "error_signatures": ("logs", lambda p, s, w: p.error_signatures(s, w)),
    "traces": ("spans", lambda p, s, w: p.traces(s, w, TraceQuery())),
    "deploys": ("deploys", lambda p, s, w: p.deploys(w, s)),
}
BY_WINDOW = BY_SERVICE | {
    "service_graph": ("spans", lambda p, s, w: p.service_graph(w, SERVICES)),
    "alerts": ("alerts", lambda p, s, w: p.alerts(w)),
}
ALL = BY_WINDOW | {
    "trace": ("spans", lambda p, s, w: p.trace("1" * 32)),
    "commit_diff": ("deploys", lambda p, s, w: p.commit_diff("payments", SECOND_SHA)),
}
_TELLTALE = re.compile(r"snapshot|\blive\b|\beval|inc-\d|https?://(?!orders-upstream)|parquet", re.IGNORECASE)


@pytest.mark.parametrize("name", ALL)
async def test_failed_source_is_unavailable(serve: Serve, name: str) -> None:
    source, ask = ALL[name]
    down = await ask(serve(incident(), frozenset({source})), "gateway", FULL)
    assert (down.reason, down.items) == (UnavailableReason.SOURCE_UNAVAILABLE, [])


@pytest.mark.parametrize("name", BY_SERVICE)
@pytest.mark.parametrize("service", ["nope", 'gateway"} or {service_name="orders', "", "gateway\n"])
async def test_unknown_service_is_unavailable(provider: TelemetryProvider, name: str, service: str) -> None:
    result = await BY_SERVICE[name][1](provider, service, FULL)
    assert result.reason is UnavailableReason.NO_SUCH_SERVICE


@pytest.mark.parametrize("name", BY_WINDOW)
async def test_window_without_coverage_is_unavailable(provider: TelemetryProvider, name: str) -> None:
    later = TimeWindow(start=FULL.end, end=FULL.end + timedelta(hours=1))
    result = await BY_WINDOW[name][1](provider, "gateway", later)
    assert result.reason is UnavailableReason.OUTSIDE_COVERAGE


@pytest.mark.parametrize("name", BY_WINDOW)
async def test_window_is_reported_only_when_it_was_clipped(provider: TelemetryProvider, name: str) -> None:
    ask = BY_WINDOW[name][1]
    assert (await ask(provider, "gateway", FULL)).window is None
    beyond = TimeWindow(start=START + timedelta(minutes=1), end=FULL.end + timedelta(minutes=5))
    clipped = await ask(provider, "gateway", beyond)
    assert (clipped.status, clipped.window) == ("ok", TimeWindow(start=beyond.start, end=FULL.end))


@pytest.mark.parametrize("name", ALL)
async def test_no_answer_tells_where_the_data_comes_from(serve: Serve, name: str) -> None:
    source, ask = ALL[name]
    later = TimeWindow(start=FULL.end, end=FULL.end + timedelta(hours=1))
    provider = serve(incident())
    answers = [await ask(provider, service, w) for service in ("gateway", "nope") for w in (FULL, later)]
    answers.append(await ask(serve(incident(), frozenset({source})), "gateway", FULL))
    for answer in answers:
        assert _TELLTALE.search(answer.model_dump_json()) is None
