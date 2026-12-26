import time
from typing import Any

import pytest

from copilot.engine.telemetry import Span, TraceSummary
from copilot.engine.telemetry.analysis import traces
from copilot.engine.telemetry.analysis.traces import is_trimmed, limit_to_services, summarise
from tests.unit.engine.telemetry.analysis.builders import at, http_to, redis_at, span


def summary(*spans: Span) -> TraceSummary:
    trace = summarise(spans)
    assert trace is not None
    return trace


def checkout(**redis: Any) -> list[Span]:
    return [
        span("1", ms=950, error=True),
        span("2", "1", ms=940, attributes=http_to("orders-upstream:18102"), error=True),
        span("3", "2", "orders", ms=30, start=at(0.9), error=True),
        span("4", "3", "orders", ms=5, start=at(0.91), attributes=redis_at("redis-upstream:16380"), **redis),
    ]


def test_noise_is_dropped_and_not_counted() -> None:
    reset = {"db.system": "postgresql", "db.statement": "SELECT pg_advisory_unlock_all();\nCLOSE ALL;"}
    trace = summary(
        span("1"),
        span("2", "1", operation="GET /x http send"),
        span("3", "1", operation="POST /x http receive"),
        span("4", "1", operation="SELECT", attributes=reset),
        span("5", "1", operation="SELECT", attributes={"db.statement": "SELECT 1"}),
    )
    assert ([s.span_id for s in trace.spans], trace.span_count) == (["1", "5"], 2)
    assert summarise([span("2", operation="GET /x http send")]) is None


def test_earliest_root_names_the_trace_or_the_earliest_span_without_one() -> None:
    rooted = summary(span("9", "x", start=at(-1), ms=99), span("1", ms=7), span("2", start=at(1), ms=50))
    assert (rooted.duration_ms, rooted.start) == (7, at(-1))
    assert summary(span("9", "x", start=at(1), ms=99), span("8", "x", ms=7)).duration_ms == 7


def test_widest_gap_is_the_call_the_callee_does_not_explain() -> None:
    gap = summary(*checkout()).widest_gap
    assert gap is not None
    assert (gap.caller, gap.target, gap.caller_ms, gap.callee_ms) == (
        "gateway",
        "orders-upstream:18102",
        940,
        30,
    )
    assert summary(span("1")).widest_gap is None


def test_error_origin_is_the_deepest_failing_span() -> None:
    origin = summary(*checkout(error=True)).error_origin
    assert origin is not None
    assert (origin.service, origin.target) == ("orders", "redis-upstream:16380")
    handler = summary(*checkout()).error_origin
    assert handler is not None
    assert (handler.service, handler.target) == ("orders", None)
    assert summary(span("1")).error_origin is None
    assert summary(span("1", "2", error=True), span("2", "1", error=True)).error_origin is not None


def test_span_cap_keeps_the_root_and_the_true_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(traces, "MAX_SPANS_PER_TRACE", 2)
    trace = summary(span("8", "1", start=at(-2)), span("9", "1", start=at(-1)), span("1"))
    assert ({s.span_id for s in trace.spans}, trace.span_count) == ({"1", "8"}, 3)
    assert is_trimmed(trace)


def test_limiting_to_services_leaves_no_trace_of_the_others() -> None:
    trace = summary(*checkout(error=True))
    assert limit_to_services(trace, frozenset({"gateway", "orders"})) is trace
    assert limit_to_services(trace, frozenset({"payments"})) is None
    orders = limit_to_services(trace, frozenset({"orders"}))
    assert orders is not None
    assert (orders.root_service, orders.duration_ms, orders.span_count) == ("orders", 30, 2)
    gateway = limit_to_services(trace, frozenset({"gateway"}))
    assert gateway is not None
    assert gateway.error_origin is not None
    assert (gateway.span_count, gateway.error_origin.service) == (2, "gateway")
    assert gateway.spans_by_service == {"gateway": 2}


def test_capped_trace_does_not_leak_the_number_of_hidden_spans(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(traces, "MAX_SPANS_PER_TRACE", 2)
    trace = summary(span("1"), *(span(f"o{n}", "1", "orders", start=at(n)) for n in range(5)))
    limited = limit_to_services(trace, frozenset({"gateway"}))
    assert limited is not None
    assert (limited.span_count, is_trimmed(limited)) == (1, False)
    assert trace.spans_by_service == {"gateway": 1, "orders": 5}


def test_spans_that_share_an_id_give_the_same_summary_in_any_order() -> None:
    spans = [span("1", ms=5), span("1", ms=9), span("2", "1", "orders", ms=3)]
    assert summary(*spans) == summary(*spans[::-1])


HUGE = 50_000


@pytest.mark.parametrize("is_chain", [True, False])
def test_huge_trace_is_summarised_in_linear_time(is_chain: bool) -> None:
    spans = [span("0", ms=9)]
    spans += [span(f"{n}", f"{n - 1 if is_chain else 0}", start=at(n), error=True) for n in range(1, HUGE)]
    started = time.perf_counter()
    trace = summary(*spans)
    assert time.perf_counter() - started < 5
    assert (trace.span_count, trace.duration_ms, trace.error) == (HUGE, 9, True)
    assert is_trimmed(trace)


def test_depth_of_a_long_chain_is_found_without_quadratic_work() -> None:
    chain = [span(f"{n}", f"{n - 1}") for n in range(HUGE)]
    started = time.perf_counter()
    depths = traces._depths(chain)
    assert time.perf_counter() - started < 1
    assert depths[f"{HUGE - 1}"] == HUGE
