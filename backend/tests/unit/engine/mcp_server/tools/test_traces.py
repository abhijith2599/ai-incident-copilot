from itertools import pairwise
from typing import Any

from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.mcp_server.tools.descriptions import DESCRIPTIONS
from copilot.engine.telemetry import QueryResult, ServiceEdge, Span
from copilot.engine.telemetry.analysis.traces import summarise
from tests.unit.engine.mcp_server.tools.calling import ask
from tests.unit.engine.mcp_server.tools.stub_provider import StubProvider
from tests.unit.engine.telemetry.analysis.builders import at, http_to, redis_at, span


def found(*spans: Span) -> QueryResult[Any]:
    summary = summarise(spans)
    assert summary is not None
    return QueryResult.ok([summary], total=1)


def request(*more: Span) -> list[Span]:
    """gateway waits 900 ms for orders, which reports 20 ms."""
    return [
        span("a", ms=910),
        span("b", "a", ms=900, start=at(0.001), attributes=http_to("orders-upstream:1")),
        span("c", "b", "orders", ms=20, start=at(0.5)),
        *more,
    ]


async def test_a_trace_is_a_tree_in_order() -> None:
    lookup = span(
        "d", "c", "orders", ms=5, start=at(0.51), error=True, attributes=redis_at("redis-upstream:6379")
    )
    late = span("e", "a", ms=1, start=at(0.95))
    answer = await ask(StubProvider(trace=found(*request(late, lookup))), ToolName.GET_TRACE)
    rows = [(row["depth"], row["service"], row["at_ms"], row.get("target")) for row in answer["spans"]]
    assert rows == [
        (0, "gateway", 0, None),
        (1, "gateway", 1, "orders-upstream:1"),
        (2, "orders", 500, None),
        (3, "orders", 510, "redis-upstream:6379"),
        (1, "gateway", 950, None),
    ]
    assert [row["error"] for row in answer["spans"] if "error" in row] == ["failed"]
    assert "hidden_spans" not in answer


async def test_a_long_trace_keeps_the_failure_its_parents_and_the_gap() -> None:
    fillers = [span(f"f{n:03}", "a", ms=30, start=at(1 + n)) for n in range(150)]
    failed = span("z", "f100", ms=1, start=at(101), error=True, attributes={"error.type": "Timeout"})
    answer = await ask(StubProvider(trace=found(*request(*fillers, failed))), ToolName.GET_TRACE)
    shown = [(row["service"], row["ms"], row.get("error")) for row in answer["spans"]]
    assert ("gateway", 1, "Timeout") in shown
    assert ("gateway", 900, None) in shown
    assert ("orders", 20, None) in shown
    depths = [row["depth"] for row in answer["spans"]]
    assert all(after <= before + 1 for before, after in pairwise(depths))
    assert answer["hidden_spans"] == answer["span_count"] - len(shown)
    assert answer["truncated"] is True


async def test_a_circle_of_parents_does_not_hang() -> None:
    circle = [span("a", "b"), span("b", "a")]
    answer = await ask(StubProvider(trace=found(*circle)), ToolName.GET_TRACE)
    assert len(answer["spans"]) == 2


async def test_slow_traces_explain_time_and_failure() -> None:
    failed = span("d", "c", "orders", error=True, attributes=redis_at("redis-upstream:6379"))
    answer = await ask(StubProvider(traces=found(*request(failed))), ToolName.SLOW_TRACES)
    (trace,) = answer["traces"]
    assert trace["widest_gap"] == {
        "caller": "gateway",
        "target": "orders-upstream:1",
        "caller_ms": 900,
        "callee_ms": 20,
    }
    assert trace["error_origin"]["target"] == "redis-upstream:6379"
    assert answer["matched"] == 1


async def test_a_hidden_service_is_nowhere_in_a_trace() -> None:
    allowed = frozenset({"gateway"})
    provider = StubProvider(traces=found(*request()), trace=found(*request()))
    for tool, arguments in ((ToolName.GET_TRACE, {}), (ToolName.SLOW_TRACES, {"service": "gateway"})):
        answer = await ask(provider, tool, allowed, **arguments)
        assert answer["status"] == "ok"
        assert "orders" not in str(answer)


async def test_the_failing_address_of_a_hidden_service_is_left_out() -> None:
    lost = span("b", "a", ms=5, error=True, attributes=http_to("orders-upstream:1"))
    provider = StubProvider(traces=found(span("a"), lost))
    (trace,) = (await ask(provider, ToolName.SLOW_TRACES, frozenset({"gateway"}), service="gateway"))[
        "traces"
    ]
    assert trace["error_origin"] == {"service": "gateway", "op": "gateway.handle"}


async def test_the_filters_reach_the_provider() -> None:
    provider = StubProvider(traces=found(*request()))
    await ask(provider, ToolName.SLOW_TRACES, errors_only=True, min_duration_ms=250)
    query = provider.asked["traces"][2]
    assert (query.errors_only, query.min_duration_ms) == (True, 250)


def edge(callee: str, errors: int = 0, caller_ms: float = 10, callee_ms: float = 9) -> ServiceEdge:
    return ServiceEdge(
        caller="gateway",
        callee=callee,
        target=f"{callee}:1",
        calls=100,
        errors=errors,
        caller_p95_ms=caller_ms,
        callee_p95_ms=callee_ms,
        first_seen=at(0),
        last_seen=at(9),
    )


async def test_edges_with_failures_or_lost_time_come_first() -> None:
    healthy = [edge(f"service-{n}") for n in range(40)]
    edges = [*healthy, edge("slow", caller_ms=900), edge("broken", errors=5)]
    answer = await ask(StubProvider(service_graph=QueryResult.ok(edges)), ToolName.SERVICE_GRAPH)
    assert [row["callee"] for row in answer["edges"][:2]] == ["broken", "slow"]
    assert answer["omitted_edges"] == 42 - len(answer["edges"])
    assert "unsampled_errors" not in answer["edges"][0]


async def test_failures_outside_the_sample_are_shown_first_and_explained() -> None:
    fine = ServiceEdge(caller="a", callee="b", calls=9, errors=0, first_seen=at(0), last_seen=at(1))
    hit = fine.model_copy(update={"callee": "c", "calls": 0, "unsampled_errors": 4})
    provider = StubProvider(service_graph=QueryResult.ok([fine, hit], truncated=True))
    first = (await ask(provider, ToolName.SERVICE_GRAPH))["edges"][0]
    assert (first["callee"], first["calls"], first["errors"], first["unsampled_errors"]) == ("c", 0, 0, 4)
    assert "unsampled_errors" in DESCRIPTIONS[ToolName.SERVICE_GRAPH]
