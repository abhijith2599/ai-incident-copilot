from typing import Any

import pytest

from copilot.engine.telemetry import (
    LogLevel,
    LogQuery,
    LogRecord,
    QueryResult,
    TelemetryProvider,
    UnavailableReason,
)
from copilot.engine.telemetry.limits import MAX_LOGS, MAX_MESSAGE_CHARS
from tests.unit.engine.telemetry.contract.conftest import Serve
from tests.unit.engine.telemetry.contract.scenario import FULL, HOSTILE, Scenario, at, log, window


async def messages(provider: TelemetryProvider, service: str, query: LogQuery) -> list[str]:
    result = await provider.search_logs(service, FULL, query)
    assert result.status == "ok"
    return [record.message for record in result.items]


@pytest.mark.parametrize("text", HOSTILE)
async def test_contains_is_literal(provider: TelemetryProvider, text: str) -> None:
    assert text in await messages(provider, "orders", LogQuery(contains=text))
    assert await messages(provider, "orders", LogQuery(contains=f"{text}~")) == []


@pytest.mark.parametrize("text", [".*", ".", "|~", "(?i)", "[a-z]", "\\w", "$"])
async def test_patterns_do_not_match_like_patterns(provider: TelemetryProvider, text: str) -> None:
    found = await messages(provider, "orders", LogQuery(contains=text))
    assert found == [message for message in HOSTILE if text in message]


async def test_contains_ignores_case(provider: TelemetryProvider) -> None:
    assert await messages(provider, "payments", LogQuery(contains="slow query")) == ["Slow QUERY"]
    assert len(await messages(provider, "orders", LogQuery(contains="GRÖSSE"))) == 0
    assert len(await messages(provider, "orders", LogQuery(contains="ünÏCODE"))) == 1


async def test_contains_searches_the_exception_but_no_other_attribute(provider: TelemetryProvider) -> None:
    assert len(await messages(provider, "payments", LogQuery(contains="ROUND_amount"))) == 2
    assert await messages(provider, "payments", LogQuery(contains="orders")) == []


async def test_level_and_contains_apply_together(provider: TelemetryProvider) -> None:
    errors = LogQuery(min_level=LogLevel.ERROR, contains="asgi")
    assert await messages(provider, "payments", errors) == ["ASGI\n"]


@pytest.mark.parametrize(
    ("minimum", "count"),
    [(LogLevel.ERROR, 2), (LogLevel.WARN, 3), (LogLevel.INFO, 4), (LogLevel.DEBUG, 4)],
)
async def test_level_includes_everything_above_it(
    provider: TelemetryProvider, minimum: LogLevel, count: int
) -> None:
    assert len(await messages(provider, "payments", LogQuery(min_level=minimum))) == count


async def test_records_come_back_whole(provider: TelemetryProvider) -> None:
    result = await provider.search_logs("payments", FULL, LogQuery(contains="unhandled"))
    [record] = result.items
    assert (record.ts, record.service, record.level) == (at(30), "payments", LogLevel.ERROR)
    assert record.trace_id == "3" * 32
    assert record.attributes["error"] == "KeyError"


async def test_oldest_lines_come_first_and_the_cap_is_reported(provider: TelemetryProvider) -> None:
    result = await provider.search_logs("gateway", FULL, LogQuery(limit=5))
    assert ([r.message for r in result.items], result.truncated) == ([f"request {n}" for n in range(5)], True)
    exact = await provider.search_logs("gateway", FULL, LogQuery(limit=12))
    assert (len(exact.items), exact.truncated) == (12, False)


async def test_window_is_half_open(provider: TelemetryProvider) -> None:
    result = await provider.search_logs("gateway", window(10, 30), LogQuery())
    assert [record.ts for record in result.items] == [at(10), at(20)]


async def test_nothing_found_is_ok(provider: TelemetryProvider) -> None:
    quiet = window(900, 1000)
    result = await provider.search_logs("gateway", quiet, LogQuery())
    assert (result.status, result.items, result.truncated, result.window) == ("ok", [], False, None)
    [report] = (await provider.error_signatures("gateway", quiet)).items
    assert (report.signatures, set(report.lines_by_level.values())) == ([], {0})


async def test_service_whose_logs_nobody_collects_is_unavailable(provider: TelemetryProvider) -> None:
    logs = await provider.search_logs("shoplite-redis", FULL, LogQuery())
    signatures = await provider.error_signatures("shoplite-redis", FULL)
    assert logs.reason is signatures.reason is UnavailableReason.NO_SUCH_SERIES


async def test_lines_of_one_instant_have_a_fixed_order(serve: Serve) -> None:
    provider = serve(Scenario(logs=[log(text, 1) for text in ("c", "a", "b")]))
    assert await messages(provider, "gateway", LogQuery()) == ["a", "b", "c"]


async def test_signatures_cover_every_line(provider: TelemetryProvider) -> None:
    result = await provider.error_signatures("payments", FULL)
    [report] = result.items
    assert [(s.level, s.exception_type, s.occurrences, s.lines) for s in report.signatures] == [
        (LogLevel.ERROR, "KeyError", 1, 2),
        (LogLevel.WARN, None, 1, 1),
    ]
    assert report.signatures[1].upstream == "orders"
    assert report.lines_by_level == {"DEBUG": 0, "INFO": 1, "WARN": 1, "ERROR": 2}
    assert result.truncated is False


async def test_signatures_are_not_limited_to_one_page_of_lines(serve: Serve) -> None:
    logs = [log(f"failed {n}", n / 10, level=LogLevel.ERROR) for n in range(1200)]
    result = await serve(Scenario(logs=logs)).error_signatures("gateway", FULL)
    [signature] = result.items[0].signatures
    assert (signature.occurrences, result.truncated) == (1200, False)


async def test_process_starts(provider: TelemetryProvider) -> None:
    assert (await provider.process_starts("payments", FULL)).items == [at(5)]
    none = await provider.process_starts("gateway", FULL)
    assert (none.status, none.items) == ("ok", [])


async def test_process_starts_of_a_database_are_unknown(provider: TelemetryProvider) -> None:
    result = await provider.process_starts("shoplite-redis", FULL)
    assert result.reason is UnavailableReason.NO_SUCH_SERIES


async def test_examples_cover_the_whole_window_errors_first(serve: Serve) -> None:
    flood = [log(f"request {n} failed", n / 10, level=LogLevel.WARN) for n in range(MAX_LOGS + 100)]
    late = log("ledger corrupt", 1700, level=LogLevel.ERROR)
    result = await serve(Scenario(logs=[*flood, late])).log_examples(
        "gateway", FULL, LogQuery(min_level=LogLevel.WARN, limit=3)
    )
    [examples] = result.items
    assert [line.message for line in examples.lines] == [
        "ledger corrupt",
        "request 0 failed",
        "request 1 failed",
    ]
    assert (examples.matched, result.truncated) == (MAX_LOGS + 101, False)
    assert examples.lines_by_level[LogLevel.WARN] == MAX_LOGS + 100


async def test_examples_apply_the_filters_but_count_every_level(provider: TelemetryProvider) -> None:
    query = LogQuery(min_level=LogLevel.WARN, contains="slow")
    [examples] = (await provider.log_examples("payments", FULL, query)).items
    assert [line.message for line in examples.lines] == ["Slow QUERY"]
    assert examples.matched == 1
    assert examples.lines_by_level == {"DEBUG": 0, "INFO": 1, "WARN": 1, "ERROR": 2}


async def test_examples_of_a_service_without_logs_are_unavailable(provider: TelemetryProvider) -> None:
    result = await provider.log_examples("shoplite-redis", FULL, LogQuery())
    assert result.reason is UnavailableReason.NO_SUCH_SERIES


TOKEN = "gsk_" + "Ab3" * 10
PASSWORD = "correct-horse-battery"  # noqa: S105  # planted, so that a leak can be seen
DSN = f"postgresql://shop:{PASSWORD}@db:5432/shop"


@pytest.mark.parametrize("place", ["message", "exception", "cut message", "coloured", "zero-width"])
@pytest.mark.parametrize(("secret", "text"), [(TOKEN, f"key {TOKEN} refused"), (PASSWORD, f"no {DSN} here")])
async def test_a_search_never_confirms_a_masked_secret(
    serve: Serve, place: str, secret: str, text: str
) -> None:
    lines = [secret_line(place, text, secret, n) for n in range(6)]
    served = serve(Scenario(logs=lines))
    absent = await search(served, "no-such-text")
    for guess in (secret[:6], secret[5:12], secret, text, "[REDACTED]"):
        assert await search(served, guess) == absent, guess
    assert len((await search(served, "ledger"))[0].items) == 2


def secret_line(place: str, text: str, secret: str, n: int) -> LogRecord:
    if place == "exception":
        return log("ledger failed", n, attributes={"exception": f"ValueError: {text}"})
    if place == "message":
        return log(f"ledger {text}", n)
    if place in {"coloured", "zero-width"}:
        # Shown, both read like the plain secret, so the search has to see them the same way.
        hidden = {"coloured": "\x1b[31m", "zero-width": "\u200b"}[place]
        return log(f"ledger {text.replace('gsk_', f'gs{hidden}k_').replace('://', f':{hidden}//')}", n)
    # The cap on messages falls inside the secret, so what is left no longer looks like one.
    start = text.index(secret) + 8
    return log("ledger " + "x" * (MAX_MESSAGE_CHARS - start - 9) + " " + text, n)


async def search(provider: TelemetryProvider, text: str) -> tuple[QueryResult[Any], QueryResult[Any]]:
    query = LogQuery(contains=text, limit=2)
    return (
        await provider.search_logs("gateway", FULL, query),
        await provider.log_examples("gateway", FULL, query),
    )
