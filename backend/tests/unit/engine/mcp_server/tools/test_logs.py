import asyncio
import time
from typing import Any

from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.telemetry import ErrorReport, ErrorSignature, LogLevel, LogRecord, QueryResult
from tests.unit.engine.mcp_server.tools.calling import ask
from tests.unit.engine.mcp_server.tools.stub_provider import StubProvider
from tests.unit.engine.telemetry.analysis.builders import at, record, traceback_text


def report(**lines: int) -> QueryResult[Any]:
    counts = {LogLevel(level): count for level, count in lines.items()}
    return QueryResult.ok([ErrorReport(signatures=[], lines_by_level=counts)])


def warning(message: str, seconds: float, **attributes: Any) -> LogRecord:
    return record(message, seconds, level=LogLevel.WARN, attributes=attributes)


def signature(index: int = 0, **fields: Any) -> ErrorSignature:
    values = {"level": LogLevel.ERROR, "example": f"boom {index}", "occurrences": 1, "lines": 2, **fields}
    return ErrorSignature(first_seen=at(0), last_seen=at(9), **values)


async def test_only_warnings_never_look_healthy() -> None:
    provider = StubProvider(search_logs=QueryResult.ok([]), error_signatures=report(WARN=41, ERROR=0))
    answer = await ask(provider, ToolName.LOG_ERRORS, level="ERROR")
    assert answer["lines"] == []
    assert answer["lines_by_level"] == {"WARN": 41, "ERROR": 0}


async def test_a_rare_line_is_shown_before_repeats_of_a_common_one() -> None:
    common = [warning(f"order {n} failed", n) for n in range(300)]
    lines = [*common, warning("disk full", 301), record("unhandled", 302)]
    answer = await ask(StubProvider(search_logs=QueryResult.ok(lines)), ToolName.LOG_ERRORS)
    messages = [line["message"] for line in answer["lines"]]
    assert messages[-2:] == ["disk full", "unhandled"]
    assert messages[0] == "order 0 failed"
    assert answer["matched"] == 302
    assert answer["omitted"] == 302 - len(messages)
    assert answer["truncated"] is True


async def test_failures_at_different_places_are_different_kinds() -> None:
    first = [record("unhandled", n, attributes={"exception": traceback_text()}) for n in range(50)]
    other = record("unhandled", 60, attributes={"exception": traceback_text("KeyError: 1", "/app/other.py")})
    answer = await ask(StubProvider(search_logs=QueryResult.ok([*first, other])), ToolName.LOG_ERRORS)
    assert answer["lines"][-1]["app_frame"] == "/app/other.py:7 helper"


async def test_matches_nobody_counted_are_a_lower_bound() -> None:
    cut = QueryResult.ok([warning("x", n) for n in range(3)], truncated=True)
    provider = StubProvider(search_logs=cut, error_signatures=report(WARN=900, ERROR=7))
    assert (await ask(provider, ToolName.LOG_ERRORS))["matched"] == 907
    searched = await ask(provider, ToolName.LOG_ERRORS, contains="x")
    assert (searched.get("matched"), searched["matched_at_least"]) == (None, 3)
    assert searched["truncated"] is True


async def test_only_known_attributes_of_a_line_are_shown() -> None:
    attributes = {
        "error": "KeyError",
        "upstream": "orders-upstream",
        "status": "502",
        "container_id": "f00",
        "authorization": "hunter2",
        "exception": traceback_text(),
    }
    provider = StubProvider(search_logs=QueryResult.ok([record("unhandled", attributes=attributes)]))
    (line,) = (await ask(provider, ToolName.LOG_ERRORS))["lines"]
    assert line == {
        "at": "2026-12-01T10:00:00Z",
        "level": "ERROR",
        "message": "unhandled",
        "error": "KeyError",
        "upstream": "orders-upstream",
        "http_status": "502",
        "exception": "KeyError: -1",
        "app_frame": "shoplite/payments/service.py:23 round_amount",
        "trace_id": "a" * 32,
    }


async def test_the_first_groups_are_kept() -> None:
    groups = [signature(n, example=f"{n} " + "x" * 250) for n in range(30)]
    found = ErrorReport(signatures=groups, lines_by_level={LogLevel.ERROR: 60})
    answer = await ask(
        StubProvider(error_signatures=QueryResult.ok([found], truncated=True)), ToolName.ERROR_SIGNATURES
    )
    assert [group["example"].split()[0] for group in answer["groups"][:3]] == ["0", "1", "2"]
    assert answer["omitted_groups"] == 30 - len(answer["groups"])


async def test_the_address_of_a_hidden_service_is_left_out() -> None:
    found = ErrorReport(signatures=[signature(upstream="orders-upstream")], lines_by_level={})
    provider = StubProvider(
        error_signatures=QueryResult.ok([found]),
        search_logs=QueryResult.ok([warning("failed", 0, upstream="orders-upstream")]),
    )
    allowed = frozenset({"payments"})
    (group,) = (await ask(provider, ToolName.ERROR_SIGNATURES, allowed))["groups"]
    (line,) = (await ask(provider, ToolName.LOG_ERRORS, allowed))["lines"]
    assert "upstream" not in group
    assert "upstream" not in line


async def test_hostile_lines_never_block_other_calls() -> None:
    lines = [record("\u200b" * 2000, n, attributes={"error": "\u202e" * 100_000}) for n in range(300)]
    longest, before = 0.0, time.perf_counter()
    call = asyncio.create_task(ask(StubProvider(search_logs=QueryResult.ok(lines)), ToolName.LOG_ERRORS))
    while not call.done():
        await asyncio.sleep(0.005)
        now = time.perf_counter()
        longest, before = max(longest, now - before), now
    assert (await call)["matched"] == 300
    assert longest < 0.5
