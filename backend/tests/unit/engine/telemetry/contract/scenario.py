"""One small incident as plain models. Every provider under test serves exactly this data."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from copilot.engine.telemetry import (
    Alert,
    DeployMarker,
    LogLevel,
    LogRecord,
    MetricName,
    MetricPoint,
    Span,
    TimeWindow,
)
from tests.unit.engine.telemetry.analysis.builders import http_to, redis_at, traceback_text

START: Final = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
END: Final = START + timedelta(minutes=30)
FULL: Final = TimeWindow(start=START, end=END)
SERVICES: Final = frozenset({"gateway", "orders", "payments", "shoplite-redis"})
DIFF: Final = (
    "diff --git a/pricing.py b/pricing.py\n--- a/pricing.py\n+++ b/pricing.py\n@@ -1 +1 @@\n-a\n+b\n"
)
FIRST_SHA, SECOND_SHA = "a1" * 20, "b2" * 20
# Every character that means something in LogQL, a regular expression, SQL or JSON.
HOSTILE: Final = (
    'say "hi"',
    r"C:\temp\new",
    "`tick`",
    '" |= "x" | json',
    '"} or {service_name="orders',
    "a.*b+c?[d](e){2}|f^g$",
    r"\Q.\E(?i)",
    "line one\nline two\ttab",
    "%' OR 1=1 --",
    "{{ .secret }}",
    "Größe Ünïcode 漢字 \U0001f600",
    "null\x00byte",
    "\\",
)


@dataclass
class Scenario:
    """What the backends hold. Trace ids are 32 hex digits made of one repeated digit."""

    logs: list[LogRecord] = field(default_factory=list)
    spans: list[Span] = field(default_factory=list)
    metrics: Mapping[tuple[str, MetricName], list[MetricPoint]] = field(default_factory=dict)
    alerts: list[Alert] = field(default_factory=list)
    deploys: list[DeployMarker] = field(default_factory=list)
    diff: str = ""
    outage: TimeWindow | None = None  # when nothing was collected; only live backends can tell


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


def window(start_s: float, end_s: float) -> TimeWindow:
    return TimeWindow(start=at(start_s), end=at(end_s))


def log(message: str, seconds: float, service: str = "gateway", **fields: Any) -> LogRecord:
    fields = {"level": LogLevel.INFO, **fields}
    return LogRecord(ts=at(seconds), service=service, message=message, **fields)


def trace(digit: str, seconds: float, ms: float, error: bool = False) -> list[Span]:
    """gateway -> orders -> redis; `ms` is how long the gateway took and orders always takes 20 ms."""
    trace_id = digit * 32
    ids = [f"{n}{digit * 15}" for n in range(4)]

    def span(index: int, service: str, duration: float, **attributes: Any) -> Span:
        return Span(
            trace_id=trace_id,
            span_id=ids[index],
            parent_span_id=ids[index - 1] if index else None,
            service=service,
            operation=f"{service} {index}",
            start=at(seconds) + timedelta(milliseconds=index),
            duration_ms=duration,
            error=error,
            attributes=attributes,
        )

    return [
        span(0, "gateway", ms),
        span(1, "gateway", ms - 1, **http_to("orders-upstream:18102")),
        span(2, "orders", 20),
        span(3, "orders", 5, **redis_at("redis-upstream:16379")),
    ]


def noise(digit: str, seconds: float) -> Span:
    """A child of the root span of trace `digit` that must never be shown."""
    return Span(
        trace_id=digit * 32,
        span_id="f" * 15 + digit,
        parent_span_id="0" + digit * 15,
        service="gateway",
        operation="GET /x http send",
        start=at(seconds),
        duration_ms=1,
    )


def incident() -> Scenario:
    failure = {"exception": traceback_text(), "error": "KeyError"}
    logs = [log(message, 60 + n, service="orders") for n, message in enumerate(HOSTILE)]
    logs += [log(f"request {n}", 10 * n) for n in range(12)]
    logs += [
        log("Started server process [1]", 5, service="payments"),
        log("Slow QUERY", 20, service="payments", level=LogLevel.WARN, attributes={"upstream": "orders"}),
        log("unhandled_error", 30, "payments", level=LogLevel.ERROR, trace_id="3" * 32, attributes=failure),
        log("ASGI\n", 30.01, "payments", level=LogLevel.ERROR, attributes={"exception": traceback_text()}),
    ]
    spans = [*trace("1", 0, 100), *trace("2", 100, 300), *trace("3", 200, 200, error=True), noise("1", 0)]
    points = [MetricPoint(ts=at(15 * n), value=n) for n in range(8)]
    alert = Alert(
        fingerprint="f1",
        name="GatewayHighErrorRate",
        status="firing",
        starts_at=at(300),
        labels={"alertname": "GatewayHighErrorRate", "service": "gateway"},
    )
    return Scenario(
        logs=logs,
        spans=spans,
        metrics={("gateway", MetricName.ERROR_RATE): points},
        alerts=[alert],
        deploys=[
            deploy(FIRST_SHA, None, 10),
            deploy(SECOND_SHA, FIRST_SHA, 120),
        ],
        diff=DIFF,
    )


def deploy(sha: str, previous: str | None, seconds: float, service: str = "payments") -> DeployMarker:
    return DeployMarker(
        service=service,
        commit_sha=sha,
        previous_sha=previous,
        deployed_at=at(seconds),
        image=f"shoplite-{service}:1",
        message="refactor rounding helper",
    )
