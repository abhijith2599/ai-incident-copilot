"""The walk finds its way through two small incidents that share no name or time with a recorded one."""

from datetime import timedelta
from pathlib import Path
from typing import Any

from copilot.engine.telemetry import Alert, LogLevel, MetricName, MetricPoint, Span
from scripts.walk_tools import MAX_WALK_CHARS, Walk, direct_caller, walk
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


def rising(high: float) -> list[MetricPoint]:
    return [MetricPoint(ts=at(15 * n), value=high if 15 * n >= ONSET_S else 0) for n in range(80)]


def call(digit: str, seconds: float, ms: float, error: bool) -> list[Span]:
    """gateway calls payments, which answers after 5 ms."""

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
        span(2, "payments", 5),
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


async def test_no_evidence_gives_no_component(tmp_path: Path) -> None:
    scenario = Scenario(metrics={("gateway", MetricName.ERROR_RATE): rising(1)})
    steps, _ = await walk_through(scenario, "GatewayHighErrorRate", tmp_path)
    assert steps.component is None
