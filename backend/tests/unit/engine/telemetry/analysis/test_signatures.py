import random

import pytest

from copilot.engine.telemetry import LogLevel
from copilot.engine.telemetry.analysis.signatures import error_report, group_errors
from copilot.engine.telemetry.limits import MAX_EXAMPLE_CHARS, MAX_SIGNATURES
from copilot.engine.telemetry.models import LogRecord
from tests.unit.engine.telemetry.analysis.builders import at, record, traceback_text

FAILURE = {"exception": traceback_text(), "error": "KeyError"}


def test_a_failure_logged_twice_counts_once() -> None:
    records = [
        record("unhandled_error", 0, attributes=FAILURE),
        record("Exception in ASGI application\n", 0.003, trace_id=None, attributes=FAILURE),
        record("unhandled_error", 0.01, trace_id="b" * 32, attributes=FAILURE),
        record("Exception in ASGI application\n", 0.02, trace_id=None, attributes=FAILURE),
    ]
    [group] = group_errors(records)
    assert (group.occurrences, group.lines) == (2, 4)
    assert (group.exception_type, group.example) == ("KeyError", "KeyError: -1")
    assert group.app_frames[0] == "shoplite/payments/service.py:23 round_amount"
    assert group.trace_ids == ["a" * 32, "b" * 32]


def test_untraced_failures_without_a_partner_are_counted() -> None:
    records = [
        record("unhandled_error", 0, attributes=FAILURE),
        record("job failed", 5, trace_id=None, attributes=FAILURE),
        record("job failed", 5.1, trace_id=None, attributes=FAILURE),
    ]
    [group] = group_errors(records)
    assert (group.occurrences, group.lines) == (3, 3)


def test_messages_group_on_text_upstream_error_and_status() -> None:
    failed = {"level": LogLevel.WARN}
    records = [
        record("upstream_failed", 0, attributes={"upstream": "a", "status": "502"}, **failed),
        record("upstream_failed", 1, attributes={"upstream": "a", "status": 502}, **failed),
        record("upstream_failed", 2, attributes={"upstream": "b", "status": "502"}, **failed),
        record("upstream_failed", 3, attributes={"upstream": "a", "error": "ReadTimeout"}, **failed),
        record("upstream_failed", 4, attributes={"upstream": "a", "status": "٥٠٢"}, **failed),
    ]
    groups = group_errors(records)
    assert [(g.upstream, g.http_status, g.exception_type, g.occurrences) for g in groups] == [
        ("a", 502, None, 2),
        ("b", 502, None, 1),
        ("a", None, "ReadTimeout", 1),
        ("a", None, None, 1),
    ]


def test_errors_come_before_more_frequent_warnings() -> None:
    warnings = [record(f"slow {n}", n, level=LogLevel.WARN) for n in range(5)]
    groups = group_errors([*warnings, record("broken", 9), record("ignored", 9, level=LogLevel.INFO)])
    assert [(g.level, g.occurrences) for g in groups] == [(LogLevel.ERROR, 1), (LogLevel.WARN, 5)]


def test_example_is_the_first_line_as_logged_and_bounded() -> None:
    [group] = group_errors([record("port 16380 refused", 1), record("port 16379 refused", 0)])
    assert group.example == "port 16379 refused"
    assert (group.first_seen, group.last_seen) == (at(0), at(1))
    [long] = group_errors([record("x " * 900)])
    assert len(long.example) == MAX_EXAMPLE_CHARS


def test_order_of_the_input_does_not_matter() -> None:
    records = [record(f"{word} {n}", n % 3, trace_id=f"{n:032x}") for n in range(30) for word in ("a", "b")]
    records += [record("same", attributes={"upstream": name}) for name in ("x", "y")]
    shuffled = random.Random(7).sample(records, len(records))  # noqa: S311  # not a secret
    assert group_errors(shuffled) == group_errors(records)


def test_report_says_when_groups_were_left_out() -> None:
    words = [f"{chr(97 + n // 26)}{chr(97 + n % 26)}" for n in range(MAX_SIGNATURES + 1)]
    report, truncated = error_report([record(f"kind {word}") for word in words], {LogLevel.ERROR: 31})
    assert (len(report.signatures), truncated) == (MAX_SIGNATURES, True)
    assert report.lines_by_level == {"DEBUG": 0, "INFO": 0, "WARN": 0, "ERROR": 31}
    assert error_report([], {})[1] is False


@pytest.mark.parametrize("pad", range(200, 300, 7))
def test_a_secret_at_the_cut_is_masked_before_it_is_cut(pad: int) -> None:
    [group] = group_errors([record("x" * pad + " postgresql://shop:correct-horse-battery@db:5432/shop")])
    assert "correct" not in group.example


@pytest.mark.parametrize("hidden", ["\u200b", "\x1b[31m", "\u202e"])
def test_invisible_characters_do_not_hide_a_secret(hidden: str) -> None:
    secret = f"gs{hidden}k_" + "Ab3" * 10
    [group] = group_errors([record(f"key {secret} refused", attributes={"upstream": secret})])
    assert "Ab3" not in group.example
    assert "Ab3" not in (group.upstream or "")


def test_one_client_failing_on_two_addresses_is_two_causes() -> None:
    def refused(address: str, second: int) -> LogRecord:
        text = (
            FAILURE["exception"].rsplit("\n", 1)[0]
            + f"\nConnectionError: Error 111 connecting to {address}. Connection refused."
        )
        return record("unhandled_error", second, trace_id=f"{second:032x}", attributes={"exception": text})

    records = [refused("redis-upstream:16380", n) for n in range(3)] + [refused("payments-upstream:18103", 9)]
    assert [group.occurrences for group in group_errors(records)] == [3, 1]


@pytest.mark.parametrize(
    "value", ["'order:{}'", "stock:{}", "service.py:{}", "gateway:{}", "[::1]:{}", "12:30:{}"]
)
def test_numbers_after_a_colon_do_not_split_a_cause(value: str) -> None:
    head = FAILURE["exception"].rsplit("\n", 1)[0]
    records = [
        record(
            "unhandled_error", n, trace_id=f"{n:032x}", attributes={"exception": f"{head}\nKeyError: {text}"}
        )
        for n in range(20)
        for text in [value.format(10_000 + n)]
    ]
    assert [group.occurrences for group in group_errors(records)] == [20]
