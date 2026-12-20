"""Build the deterministic fixture snapshot used by the telemetry tests.

Run `uv run python tests/fixtures/snapshots/make_fixture.py` from `backend/` to regenerate it. The story: the
`payments` service gets a rounding bug in a deploy at 10:05 and the gateway error rate climbs.
"""

import json
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa

from copilot.engine.telemetry.models import Alert, MetricName, TimeWindow
from copilot.engine.telemetry.snapshot.format import DeployEntry, SnapshotHeader, SnapshotTables
from copilot.engine.telemetry.snapshot.writer import write_snapshot

INCIDENT_ID = "inc-20261201T100000Z-0a1b2c"
FIXTURE_ROOT = Path(__file__).parent
START = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
SERVICES = ["gateway", "orders", "payments", "inventory"]
STEP = timedelta(seconds=15)
POINTS = 40
DEPLOY_AT = START + timedelta(minutes=5)
DEPLOY_SHA = "c0ffee1234567890c0ffee1234567890c0ffee12"
PREVIOUS_SHA = "abc1234567890abc1234567890abc1234567890a"
DIFF = (
    "--- a/payments/pricing.py\n+++ b/payments/pricing.py\n@@ -1,1 +1,1 @@\n"
    "-total = round(amount, 2)\n+total = int(amount)\n"
)


def _metric_value(metric: MetricName, service: str, index: int) -> float:
    faulty = service in {"gateway", "payments"} and index >= POINTS // 2
    if metric is MetricName.ERROR_RATE:
        return 0.3 + (index - POINTS // 2) * 0.01 if faulty else 0.01
    return float(index % 7) + (10.0 if faulty else 1.0)


def metrics_table() -> pa.Table:
    rows = [
        (START + STEP * i, svc, metric.value, _metric_value(metric, svc, i), "{}")
        for svc in SERVICES
        for metric in MetricName
        for i in range(POINTS)
    ]
    return pa.Table.from_pylist(
        [dict(zip(("ts", "service", "metric", "value", "labels"), row, strict=True)) for row in rows]
    )


def _log(
    index: int, service: str, level: str, message: str, trace_id: str | None = None
) -> dict[str, object]:
    ts = START + STEP * index
    return {
        "ts": ts,
        "service": service,
        "level": level,
        "message": message,
        "trace_id": trace_id,
        "attributes": "{}",
    }


def logs_table() -> pa.Table:
    rows = [_log(i, "gateway", "INFO", f"request completed {i}") for i in range(POINTS)]
    rows += [_log(i, "orders", "INFO", f"order accepted {i}") for i in range(0, POINTS, 2)]
    rows += [_log(i, "payments", "INFO", f"charge ok {i}") for i in range(0, POINTS // 2, 2)]
    rows += [_log(22 + i, "payments", "ERROR", f"rounding mismatch on charge {i}", "t-err") for i in range(3)]
    rows += [_log(30, "payments", "ERROR", "card declined", "t-err")]
    return pa.Table.from_pylist(rows)


SpanSpec = tuple[str, str, str | None, str, int, float, bool]
SPAN_SPECS: list[SpanSpec] = [
    ("t-ok1", "a1", None, "gateway", 0, 120.0, False),
    ("t-ok1", "a2", "a1", "orders", 5, 90.0, False),
    ("t-ok2", "b1", None, "gateway", 1000, 90.0, False),
    ("t-err", "c1", None, "gateway", 2000, 2500.0, True),
    ("t-err", "c2", "c1", "orders", 2010, 2400.0, True),
    ("t-err", "c3", "c2", "payments", 2020, 2300.0, True),
    ("t-err", "c4", "c3", "inventory", 2030, 40.0, False),
]


def _span(spec: SpanSpec) -> dict[str, object]:
    trace, span, parent, service, offset_ms, dur, error = spec
    return {
        "trace_id": trace,
        "span_id": span,
        "parent_span_id": parent,
        "service": service,
        "operation": f"{service}.handle",
        "start": START + timedelta(minutes=6, milliseconds=offset_ms),
        "duration_ms": dur,
        "error": error,
        "attributes": json.dumps({"http.status_code": 500 if error else 200}),
    }


def spans_table() -> pa.Table:
    return pa.Table.from_pylist([_span(spec) for spec in SPAN_SPECS])


def alerts() -> list[Alert]:
    return [
        Alert(
            fingerprint="f1a2b3c4",
            name="GatewayHighErrorRate",
            status="firing",
            starts_at=START + timedelta(minutes=7),
            labels={"service": "gateway", "symptom": "error_rate", "severity": "page"},
        )
    ]


def deploys() -> list[DeployEntry]:
    return [
        DeployEntry(
            service="payments",
            commit_sha=DEPLOY_SHA,
            previous_sha=PREVIOUS_SHA,
            deployed_at=DEPLOY_AT,
            image="shoplite/payments:2",
            message="Update pricing",
            diff=DIFF,
        )
    ]


def header() -> SnapshotHeader:
    return SnapshotHeader(
        incident_id=INCIDENT_ID,
        started_at=START + timedelta(minutes=7),
        window=TimeWindow(start=START, end=START + STEP * POINTS),
        window_truncated=False,
        origin="shoplite",
        services=SERVICES,
        exported_at=START + timedelta(hours=1),
    )


def tables() -> SnapshotTables:
    return SnapshotTables(
        metrics=metrics_table(),
        logs=logs_table(),
        spans=spans_table(),
        alerts=alerts(),
        deploys=deploys(),
    )


def main() -> None:
    shutil.rmtree(FIXTURE_ROOT / INCIDENT_ID, ignore_errors=True)
    layout = write_snapshot(FIXTURE_ROOT, header(), tables())
    sys.stdout.write(f"wrote {layout.root}\n")


if __name__ == "__main__":
    main()
