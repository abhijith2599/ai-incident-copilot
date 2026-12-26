import time

import pytest

from copilot.engine.telemetry import TelemetryProvider, TraceQuery, UnavailableReason
from copilot.engine.telemetry.limits import MAX_SPANS_PER_TRACE
from tests.unit.engine.telemetry.contract.conftest import Serve
from tests.unit.engine.telemetry.contract.scenario import (
    FULL,
    SERVICES,
    Scenario,
    at,
    incident,
    trace,
    window,
)

HUGE = 50_000


async def found(provider: TelemetryProvider, query: TraceQuery, service: str = "gateway") -> list[str]:
    result = await provider.traces(service, FULL, query)
    assert result.status == "ok"
    return [summary.trace_id[0] for summary in result.items]


async def test_slowest_traces_come_first(provider: TelemetryProvider) -> None:
    assert await found(provider, TraceQuery()) == ["2", "3", "1"]
    assert await found(provider, TraceQuery(), service="orders") == ["2", "3", "1"]
    assert await found(provider, TraceQuery(), service="payments") == []


async def test_traces_of_a_database_are_unavailable(provider: TelemetryProvider) -> None:
    result = await provider.traces("shoplite-redis", FULL, TraceQuery())
    assert result.reason is UnavailableReason.NO_SUCH_SERIES


async def test_filters_use_the_duration_of_the_whole_trace(provider: TelemetryProvider) -> None:
    assert await found(provider, TraceQuery(errors_only=True)) == ["3"]
    assert await found(provider, TraceQuery(min_duration_ms=200), service="orders") == ["2", "3"]


async def test_cap_leaves_out_the_faster_ones_and_counts_all(provider: TelemetryProvider) -> None:
    result = await provider.traces("gateway", FULL, TraceQuery(limit=1))
    assert [summary.trace_id[0] for summary in result.items] == ["2"]
    assert (result.truncated, result.total) == (True, 3)
    everything = await provider.traces("gateway", FULL, TraceQuery(limit=3))
    assert (everything.truncated, everything.total) == (False, 3)


async def test_summary_explains_the_trace(provider: TelemetryProvider) -> None:
    [summary] = (await provider.traces("gateway", FULL, TraceQuery(errors_only=True))).items
    assert (summary.root_service, summary.start, summary.duration_ms) == ("gateway", at(200), 200)
    assert (summary.error, summary.span_count, len(summary.spans)) == (True, 4, 4)
    assert summary.widest_gap is not None
    assert (summary.widest_gap.caller_ms, summary.widest_gap.callee_ms) == (199, 20)
    assert summary.error_origin is not None
    assert summary.error_origin.target == "redis-upstream:16379"


async def test_noise_spans_are_left_out(provider: TelemetryProvider) -> None:
    [summary] = (await provider.trace("1" * 32)).items
    assert summary.span_count == 4
    assert all("http send" not in span.operation for span in summary.spans)


async def test_trace_belongs_to_the_window_it_started_in(provider: TelemetryProvider) -> None:
    result = await provider.traces("gateway", window(100, 200), TraceQuery())
    assert [summary.trace_id[0] for summary in result.items] == ["2"]
    late = await provider.traces("orders", window(100.001, 200), TraceQuery())
    assert (late.status, late.items, late.total) == ("ok", [], 0)


async def test_one_trace_by_id(provider: TelemetryProvider) -> None:
    result = await provider.trace("2" * 32)
    assert (result.status, result.items[0].duration_ms, result.truncated) == ("ok", 300, False)


@pytest.mark.parametrize("trace_id", ["9" * 32, "", "zz", "2" * 31 + "/", "../" + "2" * 32, "2" * 32 + "\n"])
async def test_unknown_trace_is_not_found(provider: TelemetryProvider, trace_id: str) -> None:
    assert (await provider.trace(trace_id)).reason is UnavailableReason.NOT_FOUND


async def test_graph_counts_every_trace_of_the_window(serve: Serve) -> None:
    spans = [span for n in range(12) for span in trace(f"{n:x}", n * 60, 100 + n, error=n == 5)]
    provider = serve(Scenario(spans=spans))
    result = await provider.service_graph(FULL, SERVICES)
    assert [(e.caller, e.callee, e.target, e.calls, e.errors) for e in result.items] == [
        ("gateway", "orders", "orders-upstream:18102", 12, 1),
        ("orders", None, "redis-upstream:16379", 12, 1),
    ]
    assert (result.items[0].caller_p95_ms, result.items[0].callee_p95_ms) == (110, 20)
    some = await provider.service_graph(window(60, 180), SERVICES)
    assert [edge.calls for edge in some.items] == [2, 2]


async def test_graph_is_limited_to_the_given_services(serve: Serve) -> None:
    provider = serve(incident())
    assert (await provider.service_graph(FULL, frozenset({"gateway"}))).items == []
    only_orders = await provider.service_graph(FULL, frozenset({"orders"}))
    assert [edge.target for edge in only_orders.items] == ["redis-upstream:16379"]


@pytest.mark.parametrize("is_chain", [True, False])
async def test_huge_trace_is_answered_with_true_counts(serve: Serve, is_chain: bool) -> None:
    root = trace("1", 0, 100)[0]
    spans = [
        root.model_copy(
            update={
                "span_id": f"{n:016x}",
                "parent_span_id": f"{n - 1 if is_chain else 0:016x}" if n else None,
                "start": at(n / 1000),
                "error": n == HUGE - 1,
            }
        )
        for n in range(HUGE)
    ]
    provider = serve(Scenario(spans=spans))
    started = time.perf_counter()
    result = await provider.trace("1" * 32)
    assert time.perf_counter() - started < 20
    [summary] = result.items
    assert (summary.span_count, len(summary.spans), summary.error) == (HUGE, MAX_SPANS_PER_TRACE, True)
    assert (summary.spans_by_service, result.truncated) == ({"gateway": HUGE}, True)
