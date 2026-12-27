from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from copilot.engine.telemetry import (
    LogQuery,
    LogRecord,
    MetricName,
    QueryResult,
    TimeWindow,
    TraceQuery,
    UnavailableReason,
)
from copilot.engine.telemetry.limits import MAX_CONTAINS_CHARS, MAX_MESSAGE_CHARS

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def test_window_rejects_naive_datetimes() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        TimeWindow(start=datetime(2026, 12, 1), end=datetime(2026, 12, 1, 1))  # naive on purpose


def test_window_normalises_to_utc() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    window = TimeWindow(start=datetime(2026, 12, 1, 15, 30, tzinfo=ist), end=T0 + timedelta(hours=1))
    assert window.start.utcoffset() == timedelta(0)
    assert window.start == T0


def test_window_rejects_end_before_start() -> None:
    with pytest.raises(ValidationError, match="end must be after start"):
        TimeWindow(start=T0, end=T0)


def test_window_rejects_span_over_cap() -> None:
    with pytest.raises(ValidationError, match=r"exceeds 2:00:00"):
        TimeWindow(start=T0, end=T0 + timedelta(hours=2, minutes=1))


def test_window_around_centres_on_started_at() -> None:
    window = TimeWindow.around(T0, minutes=30)
    assert (window.start, window.end) == (T0 - timedelta(minutes=30), T0 + timedelta(minutes=30))


def test_log_query_limit_capped() -> None:
    assert LogQuery(limit=500).limit == 500
    with pytest.raises(ValidationError):
        LogQuery(limit=501)


def test_log_query_text_capped() -> None:
    assert LogQuery(contains="x" * MAX_CONTAINS_CHARS).contains
    with pytest.raises(ValidationError):
        LogQuery(contains="x" * (MAX_CONTAINS_CHARS + 1))


def test_trace_query_limit_capped() -> None:
    with pytest.raises(ValidationError):
        TraceQuery(limit=51)


def test_unavailable_result_has_reason_and_no_items() -> None:
    result = QueryResult[int].unavailable(UnavailableReason.NOT_FOUND)
    assert (result.status, result.items, result.reason) == ("unavailable", [], "not_found")


def test_ok_result_rejects_reason() -> None:
    with pytest.raises(ValidationError):
        QueryResult[int](status="ok", reason=UnavailableReason.NOT_FOUND)


def test_log_message_truncated_to_cap() -> None:
    record = LogRecord(ts=T0, service="gateway", level="INFO", message="x" * 3000)
    assert len(record.message) == MAX_MESSAGE_CHARS
    assert record.message.endswith("…")


def test_metric_names_match_design_tools() -> None:
    assert {m.value for m in MetricName} == {
        "error_rate",
        "latency_p95",
        "saturation",
        "db_connections",
        "container_restarts",
    }
