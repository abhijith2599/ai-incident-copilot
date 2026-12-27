from copilot.engine.telemetry import LogLevel, LogRecord
from copilot.engine.telemetry.analysis.examples import pick_examples
from tests.unit.engine.telemetry.analysis.builders import record


def shown(records: list[LogRecord], limit: int = 4) -> list[str]:
    return [line.message for line in pick_examples(records, limit, {}).lines]


def test_errors_come_before_older_and_more_frequent_warnings() -> None:
    warnings = [record("slow", n, level=LogLevel.WARN) for n in range(9)]
    assert shown([*warnings, record("broken", 10)], limit=2) == ["broken", "slow"]


def test_the_failure_that_repeats_survives_a_flood_of_odd_lines() -> None:
    odd = [record(f"odd {chr(97 + n)}{chr(97 + n)}", n) for n in range(20)]
    repeated = [record("ledger corrupt", 30 + n) for n in range(5)]
    assert shown([*odd, *repeated], limit=3)[0] == "ledger corrupt"


def test_the_oldest_lines_of_a_kind_are_kept_whatever_the_order() -> None:
    lines = [record(f"order {n} failed", n) for n in range(50)]
    assert shown(lines[::-1], limit=2) == shown(lines, limit=2) == ["order 0 failed", "order 1 failed"]
    assert pick_examples(lines, 2, {}).matched == 50


def test_kinds_counts_every_kind_even_those_left_out() -> None:
    odd = [record(f"odd failure {'x' * n}", n) for n in range(1, 8)]
    assert pick_examples([*odd, *odd], 3, {}).kinds == 7
