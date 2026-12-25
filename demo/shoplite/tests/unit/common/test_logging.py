import json
import logging

import pytest
from opentelemetry.sdk.trace import TracerProvider

from shoplite.common.logging import (
    TELEMETRY_LOG_MAX_KEYS,
    TELEMETRY_LOG_WINDOW_S,
    TelemetryLogLimiter,
    configure_logging,
    get_logger,
)


def _lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, object]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]


def test_log_line_is_json_with_trace_ids(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("orders")
    tracer = TracerProvider().get_tracer("test")
    with tracer.start_as_current_span("work") as span:
        get_logger("t").info("order_created", order_id="o1")
        ctx = span.get_span_context()
    (line,) = _lines(capsys)
    assert line["trace_id"] == format(ctx.trace_id, "032x")
    assert line["span_id"] == format(ctx.span_id, "016x")
    assert line["service"] == "orders"
    assert line["message"] == "order_created"
    assert line["order_id"] == "o1"
    assert "event" not in line
    assert str(line["timestamp"]).endswith("Z")


def test_log_line_without_span_has_no_trace_ids(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("orders")
    get_logger("t").info("hello")
    (line,) = _lines(capsys)
    assert "trace_id" not in line
    assert "span_id" not in line


def test_stdlib_records_are_json_too(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("gateway")
    logging.getLogger("uvicorn.error").warning("boot")
    (line,) = _lines(capsys)
    assert line["message"] == "boot"
    assert line["level"] == "warning"


def test_configure_logging_is_idempotent() -> None:
    configure_logging("orders")
    configure_logging("orders")
    assert len(logging.getLogger().handlers) == 1


def test_repeated_export_failures_are_logged_once_per_window(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000.0
    monkeypatch.setattr("shoplite.common.logging.time.monotonic", lambda: now)
    configure_logging("orders")
    exporter = logging.getLogger("opentelemetry.exporter.otlp.proto.grpc.exporter")
    for delay in (0.9, 1.1, 2.3):
        exporter.warning("Transient error, retrying in %.2fs", delay)
    exporter.error("Failed to export %s", "traces")
    assert [line["level"] for line in _lines(capsys)] == ["warning", "error"]
    now += TELEMETRY_LOG_WINDOW_S
    exporter.error("Failed to export %s", "traces")
    assert [line["message"] for line in _lines(capsys)] == ["Failed to export traces"]


def test_repeated_application_warnings_are_all_logged(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("orders")
    for _ in range(3):
        get_logger("shoplite.orders").warning("upstream_failed")
    assert len(_lines(capsys)) == 3


def test_export_failures_of_different_signals_are_both_logged(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("orders")
    exporter = logging.getLogger("opentelemetry.exporter.otlp.proto.grpc.exporter")
    for signal in ("traces", "metrics", "traces"):
        exporter.error("Failed to export %s", signal)
    assert [line["message"] for line in _lines(capsys)] == [
        "Failed to export traces",
        "Failed to export metrics",
    ]


def test_different_exception_types_are_both_logged(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("orders")
    for error in (ValueError("a"), OSError("b"), ValueError("c")):
        logging.getLogger("opentelemetry.sdk").error("Exception while exporting", exc_info=error)
    assert len(_lines(capsys)) == 2


def test_limiter_memory_is_bounded() -> None:
    limiter = TelemetryLogLimiter()
    for number in range(TELEMETRY_LOG_MAX_KEYS + 10):
        record = logging.LogRecord("opentelemetry.sdk", logging.ERROR, "", 0, "lost %s", (str(number),), None)
        assert limiter.filter(record)
    assert limiter.tracked == TELEMETRY_LOG_MAX_KEYS
