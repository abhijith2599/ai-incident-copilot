"""The walk finds its way through two small incidents that share no name or time with a recorded one."""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.telemetry import Alert, LogLevel, MetricName, MetricPoint, Span
from scripts.walk_reading import Rise
from scripts.walk_tools import MAX_WALK_CHARS, Focus, Walk, _follow_failures, direct_caller, walk
from tests.unit.engine.telemetry.analysis.builders import http_to, traceback_text
from tests.unit.engine.telemetry.contract.scenario import (
    DIFF,
    FIRST_SHA,
    SECOND_SHA,
    Scenario,
    at,
    deploy,
    log,
)
from tests.unit.engine.telemetry.contract.snapshot_backend import snapshot_provider

ONSET_S = 600


def alert(name: str) -> Alert:
    return Alert(
        fingerprint="f1",
        name=name,
        status="firing",
        starts_at=at(ONSET_S + 90),
        labels={"alertname": name, "service": "gateway"},
    )


def rising(high: float, low: float = 0) -> list[MetricPoint]:
    return [MetricPoint(ts=at(15 * n), value=high if 15 * n >= ONSET_S else low) for n in range(80)]


def call(digit: str, seconds: float, ms: float, error: bool, callee_ms: float = 5) -> list[Span]:
    """gateway calls payments, which answers after `callee_ms`."""

    def span(index: int, service: str, duration: float, **attributes: Any) -> Span:
        return Span(
            trace_id=digit * 32,
            span_id=f"{index}{digit * 15}",
            parent_span_id=f"{index - 1}{digit * 15}" if index else None,
            service=service,
            operation="POST",
            start=at(seconds) + timedelta(milliseconds=index),
            duration_ms=duration,
            error=error,
            attributes=attributes,
        )

    return [
        span(0, "gateway", ms + 2),
        span(1, "gateway", ms, **http_to("payments-upstream:18103")),
        span(2, "payments", callee_ms),
    ]


async def walk_through(scenario: Scenario, name: str, folder: Path) -> tuple[Walk, str]:
    steps = await walk(direct_caller(snapshot_provider(scenario, folder)), alert(name))
    return steps, "\n".join(steps.evidence)


async def test_failures_lead_to_the_code_and_its_deploy(tmp_path: Path) -> None:
    failure = {"exception": traceback_text(), "error": "KeyError"}
    blame = {"upstream": "payments-upstream", "status": "500"}
    scenario = Scenario(
        logs=[
            log("upstream_failed", ONSET_S + 5, level=LogLevel.WARN, attributes=blame),
            log("unhandled_error", ONSET_S + 5, "payments", level=LogLevel.ERROR, attributes=failure),
            log("Started server process [1]", ONSET_S - 2, "payments"),
        ],
        spans=call("1", ONSET_S + 5, 9, error=True),
        metrics={("gateway", MetricName.ERROR_RATE): rising(0.5)},
        deploys=[deploy(FIRST_SHA, None, 1), deploy(SECOND_SHA, FIRST_SHA, ONSET_S - 5)],
        diff=DIFF,
    )
    steps, evidence = await walk_through(scenario, "GatewayHighErrorRate", tmp_path)
    assert steps.component == "payments"
    assert "KeyError: -1 at shoplite/payments/service.py:23 round_amount" in evidence
    assert "the deploy changed pricing.py" in evidence
    assert steps.chars < MAX_WALK_CHARS


async def test_slowness_without_failures_leads_to_the_call(tmp_path: Path) -> None:
    scenario = Scenario(
        spans=call("1", ONSET_S + 5, 700, error=False),
        metrics={("gateway", MetricName.LATENCY_P95): rising(0.7)},
    )
    steps, evidence = await walk_through(scenario, "GatewayHighLatency", tmp_path)
    assert steps.component == "gateway -> payments-upstream:18103"
    assert "p95 700.0 ms at the caller, 5.0 ms at payments" in evidence
    assert "no deploy of payments" in evidence


def to_orders(spans: list[Span], number: int) -> list[Span]:
    """The same requests, but `gateway` calls orders; `number` keeps their ids apart."""

    def moved(span: Span) -> Span:
        ids = {"trace_id": f"{number:032x}", "service": span.service.replace("payments", "orders")}
        attributes = span.attributes | (http_to("orders-upstream:18102") if span.attributes else {})
        return span.model_copy(update=ids | {"attributes": attributes})

    return [moved(span) for span in spans]


@pytest.mark.parametrize("outliers", [1, 6])
async def test_a_stray_slow_request_does_not_hide_the_slow_call(outliers: int, tmp_path: Path) -> None:
    timeouts = [to_orders(call("2", ONSET_S + n, 2_000, error=True), 100 + n) for n in range(outliers)]
    normal = [to_orders(call("3", ONSET_S + n / 2, 10, error=False), 200 + n) for n in range(200)]
    slow = call("1", ONSET_S + 5, 700, error=False)
    scenario = Scenario(
        spans=[*slow, *(span for spans in [*timeouts, *normal] for span in spans)],
        metrics={("gateway", MetricName.LATENCY_P95): rising(0.7)},
    )
    steps, evidence = await walk_through(scenario, "GatewayHighLatency", tmp_path)
    assert steps.component == "gateway -> payments-upstream:18103"
    assert "orders-upstream:18102: ruled out" in evidence
    shown = [name for name, _ in steps.calls]
    assert len(shown) == len(set(shown)), "asked twice"
    assert sum(name.startswith("get_trace") for name in shown) == 2, "one trace for each slow call"


async def test_no_evidence_gives_no_component(tmp_path: Path) -> None:
    scenario = Scenario(metrics={("gateway", MetricName.ERROR_RATE): rising(1)})
    steps, _ = await walk_through(scenario, "GatewayHighErrorRate", tmp_path)
    assert steps.component is None


async def test_an_alert_without_a_rise_blames_nobody(tmp_path: Path) -> None:
    flat = [MetricPoint(ts=at(15 * n), value=0.06 + 0.01 * (n % 3)) for n in range(80)]
    scenario = Scenario(
        spans=call("1", ONSET_S + 5, 70, error=False),
        metrics={("gateway", MetricName.LATENCY_P95): flat, ("gateway", MetricName.ERROR_RATE): rising(0)},
    )
    for name in ("GatewayHighErrorRate", "GatewayHighLatency"):
        steps, evidence = await walk_through(scenario, name, tmp_path / name)
        assert steps.component is None
        assert "does not rise" in evidence
        assert "rises" not in evidence


async def test_time_spent_inside_a_service_is_not_blamed_on_the_call(tmp_path: Path) -> None:
    slow = rising(0.7, low=0.02)
    scenario = Scenario(
        spans=call("1", ONSET_S + 5, 714, error=False, callee_ms=700),
        metrics={("gateway", MetricName.LATENCY_P95): slow, ("payments", MetricName.LATENCY_P95): slow},
    )
    steps, evidence = await walk_through(scenario, "GatewayHighLatency", tmp_path)
    assert steps.component == "payments"
    assert "payments spends 700.0 ms in its own code" in evidence


async def test_an_unavailable_metric_ends_the_walk(tmp_path: Path) -> None:
    steps, evidence = await walk_through(Scenario(), "GatewayHighErrorRate", tmp_path)
    assert steps.component is None
    assert "no_such_series" in evidence


COUNTS: list[tuple[dict[str, int], str | None]] = [
    ({"calls": 9, "errors": 0}, None),
    ({"calls": 9, "errors": 2}, "2 of 9 calls fail"),
    ({"calls": 0, "errors": 0, "unsampled_errors": 4}, "0 of 0 calls fail and 4 more outside the sample"),
]


@pytest.mark.parametrize(("counts", "failures"), COUNTS)
async def test_failures_outside_the_sample_of_a_live_graph_are_followed(
    counts: dict[str, int], failures: str | None
) -> None:
    edge = {"caller": "front", "callee": "back", "target": "back:80", "first_seen": "12:00", **counts}
    own = {"example": "KeyError", "app_frames": ["a.py:1 f"], "occurrences": 4, "first_seen": "12:00"}
    answers: dict[str | None, Any] = {
        "front": {"groups": [{"upstream": "back"}]},
        "back": {"groups": [own]},
        None: {"edges": [edge, edge | {"caller": "back", "target": "cache:1"}]},
    }

    async def ask(tool: ToolName, arguments: dict[str, Any]) -> str:
        return json.dumps(answers[arguments.get("service")])

    steps = Walk(ask)
    found = await _follow_failures(steps, "front", Focus(Rise(at(0), 0, 1), at(60)))
    assert found == steps.component == (failures and "back")
    assert failures is None or f"back -> cache:1: {failures}, first used 12:00" in steps.evidence
