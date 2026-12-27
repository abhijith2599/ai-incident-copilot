import json
import re

import pytest

from copilot.engine.telemetry import LogLevel, LogQuery
from copilot.engine.telemetry.limits import MAX_MESSAGE_CHARS
from copilot.engine.telemetry.live.logql import is_match, line_filter
from tests.unit.engine.telemetry.analysis.builders import record
from tests.unit.engine.telemetry.contract.fake_logql import select
from tests.unit.engine.telemetry.contract.scenario import HOSTILE


def test_no_filter_adds_no_stage() -> None:
    assert line_filter(LogQuery()).logql == ""
    assert line_filter(LogQuery(min_level=LogLevel.DEBUG, contains="")).logql == ""


@pytest.mark.parametrize("text", HOSTILE)
def test_text_stays_inside_one_literal(text: str) -> None:
    logql = line_filter(LogQuery(contains=text)).logql
    literals = re.findall(r'"(?:[^"\\]|\\.)*"', logql)
    assert len(literals) == 2
    assert text.lower() in json.loads(re.findall(r'"(?:[^"\\]|\\.)*"', json.loads(literals[0]))[0])
    outside = re.sub(r'"(?:[^"\\]|\\.)*"', "", logql)
    assert outside == " | label_format copilot_hit= | copilot_hit= | drop copilot_hit"
    assert not re.search(r"[\x00-\x1f]|\\ud[89a-f]", logql)


def test_characters_outside_the_basic_plane_are_not_escaped() -> None:
    assert "\U0001f600" in line_filter(LogQuery(contains="\U0001f600")).logql


def test_match_ignores_text_beyond_the_message_cap() -> None:
    long = record("xx " * MAX_MESSAGE_CHARS + "needle")
    assert not is_match(LogQuery(contains="needle"), long)
    assert is_match(LogQuery(contains="XX", min_level=LogLevel.ERROR), long)
    assert not is_match(LogQuery(min_level=LogLevel.ERROR), record("slow", level=LogLevel.WARN))


@pytest.mark.parametrize(
    ("logged", "detected", "level"),
    [
        ("info", "error", LogLevel.INFO),
        ("Warning", "info", LogLevel.WARN),
        ("notice", "error", LogLevel.ERROR),
        (None, "warn", LogLevel.WARN),
        (None, "unknown", LogLevel.INFO),
        (None, None, LogLevel.INFO),
    ],
)
def test_loki_reads_the_level_like_the_client(
    logged: str | None, detected: str | None, level: LogLevel
) -> None:
    line = record("x", attributes={"severity_text": logged, "detected_level": detected})
    for minimum in LogLevel:
        logql = '{service_name="payments"}' + line_filter(LogQuery(min_level=minimum)).logql
        is_wanted = list(LogLevel).index(level) >= list(LogLevel).index(minimum)
        assert len(select([line], logql)) == is_wanted, minimum
