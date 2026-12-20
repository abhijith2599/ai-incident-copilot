import json
import logging

import pytest
from opentelemetry.sdk.trace import TracerProvider

from shoplite.common.logging import configure_logging, get_logger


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
