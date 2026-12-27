from collections.abc import Set as AbstractSet

import pytest

from copilot.engine.telemetry import ServiceEdge, Span
from copilot.engine.telemetry.analysis.graph import ServiceGraph, is_address_of
from tests.unit.engine.telemetry.analysis.builders import at, http_to, postgres_at, redis_at, span

SERVICES = frozenset({"gateway", "orders", "payments", "shoplite-redis"})
TO_ORDERS = http_to("orders-upstream:18102")


def edges(*traces: list[Span], allowed: AbstractSet[str] = SERVICES) -> list[ServiceEdge]:
    graph = ServiceGraph()
    for spans in traces:
        graph.add(spans)
    return graph.edges(allowed, SERVICES)


def checkout(ms: float = 10, seconds: float = 0, error: bool = False) -> list[Span]:
    return [
        span("1", start=at(seconds)),
        span("2", "1", ms=ms + 900, attributes=TO_ORDERS, start=at(seconds), error=error),
        span("3", "2", "orders", ms=ms, start=at(seconds + 1)),
    ]


def test_edge_shows_both_sides_of_the_call() -> None:
    [edge] = edges(checkout(), checkout(20, seconds=60, error=True))
    assert (edge.caller, edge.callee, edge.target) == ("gateway", "orders", "orders-upstream:18102")
    assert (edge.calls, edge.errors, edge.caller_p95_ms, edge.callee_p95_ms) == (2, 1, 920, 20)
    assert (edge.first_seen, edge.last_seen) == (at(0), at(60))


def test_failures_outside_the_sample_change_neither_rates_nor_durations() -> None:
    graph = ServiceGraph()
    graph.add(checkout())
    graph.add_failure(checkout(500, seconds=60, error=True))
    [edge] = graph.edges(SERVICES, SERVICES)
    assert (edge.calls, edge.errors, edge.unsampled_errors) == (1, 0, 1)
    assert (edge.caller_p95_ms, edge.callee_p95_ms) == (910, 10)
    assert (edge.first_seen, edge.last_seen) == (at(0), at(60))


def test_edge_that_only_failed_outside_the_sample_is_shown_without_rates() -> None:
    graph = ServiceGraph()
    graph.add_failure(checkout(error=True))
    [edge] = graph.edges(SERVICES, SERVICES)
    assert (edge.calls, edge.errors, edge.unsampled_errors) == (0, 0, 1)
    assert (edge.caller_p95_ms, edge.callee_p95_ms) == (None, None)
    good = ServiceGraph()
    good.add_failure(checkout())
    assert good.edges(SERVICES, SERVICES) == []


def test_complete_graph_does_not_mention_a_sample() -> None:
    assert edges(checkout(error=True))[0].unsampled_errors is None


def test_databases_are_targets_without_a_callee() -> None:
    spans = [
        span("1", service="orders"),
        span("2", "1", "orders", attributes=redis_at("redis-upstream:16379")),
        span("3", "1", "orders", attributes=redis_at("redis-upstream:16380"), error=True),
        span("4", "1", "orders", attributes=postgres_at("shoplite-postgres:5432")),
    ]
    assert [(e.callee, e.target, e.errors) for e in edges(spans)] == [
        (None, "redis-upstream:16379", 0),
        (None, "redis-upstream:16380", 1),
        (None, "shoplite-postgres:5432", 0),
    ]


def test_call_that_never_arrived_counts_for_the_service_at_that_address() -> None:
    lost = checkout(error=True)[:2]
    [edge] = edges(checkout(), lost)
    assert (edge.callee, edge.calls, edge.errors) == ("orders", 2, 1)
    [alone] = edges(lost)
    assert (alone.callee, alone.target) == (None, "orders-upstream:18102")


def test_callee_without_a_client_span_still_makes_an_edge() -> None:
    [edge] = edges([span("1"), span("2", "1", "orders", ms=5, error=True)])
    assert (edge.target, edge.errors, edge.caller_p95_ms, edge.callee_p95_ms) == (None, 1, None, 5)


def test_missing_parents_cycles_and_duplicates_do_not_add_calls() -> None:
    assert edges([span("3", "gone", "orders")]) == []
    assert [edge.calls for edge in edges([span("1", "2"), span("2", "1", "orders")])] == [1, 1]
    assert edges([span("1", "1")]) == []
    [edge] = edges(checkout() + checkout())
    assert edge.calls == 1


def test_only_allowed_services_are_named() -> None:
    trace = [*checkout(), span("4", "3", "orders", attributes=redis_at("shoplite-redis:6379"))]
    assert [e.caller for e in edges(trace)] == ["gateway", "orders"]
    assert edges(trace, allowed=frozenset({"gateway"})) == []
    assert edges(checkout()[:2], allowed=frozenset({"gateway"})) == []
    assert edges(trace, allowed=frozenset({"gateway", "payments"})) == []
    assert [e.caller for e in edges(trace, allowed=frozenset({"gateway", "orders"}))] == ["gateway"]


def test_fault_proxy_never_shows() -> None:
    trace = [
        span("1"),
        span("2", "1", attributes=http_to("toxiproxy:8474")),
        span("3", "2", "toxiproxy"),
        span("4", "3", "orders"),
    ]
    assert edges(trace, allowed=SERVICES | {"toxiproxy"}) == []


@pytest.mark.parametrize("residents", [("orders", "payments"), ("orders", "shoplite-redis")])
def test_lost_call_to_an_address_with_a_hidden_resident_is_hidden(residents: tuple[str, str]) -> None:
    traces = [
        [span("1"), span("2", "1", attributes=http_to("lb:80")), span("3", "2", name)] for name in residents
    ]
    lost = [span("1"), span("2", "1", attributes=http_to("lb:80"), error=True)]
    found = edges(*traces, lost, allowed=frozenset({"gateway", "shoplite-redis"}))
    assert [edge.callee for edge in found] == [name for name in residents if name == "shoplite-redis"]


def test_lost_call_stays_unresolved_when_several_services_share_the_address() -> None:
    def call(callee: str) -> list[Span]:
        return [span("1"), span("2", "1", attributes=TO_ORDERS), span("3", "2", callee)]

    lost = checkout(error=True)[:2]
    found = edges(call("orders"), call("payments"), lost)
    assert [(edge.callee, edge.calls) for edge in found] == [(None, 1), ("orders", 1), ("payments", 1)]


@pytest.mark.parametrize(
    "target",
    ["orders", "Orders:80", "orders-upstream:18102", "http://ORDERS-upstream:1/x", "u:p@orders.shop.local:1"],
)
def test_an_address_is_recognised_however_it_is_written(target: str) -> None:
    assert is_address_of(target, frozenset({"orders"}))
    assert not is_address_of(target, frozenset({"payments", "order"}))
