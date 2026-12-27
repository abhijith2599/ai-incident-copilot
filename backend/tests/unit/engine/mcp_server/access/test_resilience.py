"""One slow, hanging or vanishing party must not cost the others their service, or the audit log its rows."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

import anyio
import pytest

from copilot.engine.mcp_server import middleware
from copilot.engine.mcp_server.admission import MAX_CALLS_PER_SUBJECT
from copilot.engine.mcp_server.answers import conclude
from copilot.engine.mcp_server.contracts import AuditError, CallOutcome, Role, ToolCallRecord, evidence_id
from copilot.engine.mcp_server.log_guard import describe
from copilot.engine.mcp_server.policy import RolePolicyEngine
from copilot.engine.mcp_server.tool_call import ToolCall, ToolReport
from tests.unit.engine.mcp_server.access.harness import (
    DIFF,
    LOGS,
    caller,
    limited_policy,
    serve,
    shipped_policy,
    token,
)

Failure = Callable[[], Awaitable[None]]


async def hang(_: ToolCall) -> str:
    await anyio.sleep_forever()
    return "never"


async def hang_for_greedy(call: ToolCall) -> str:
    return await hang(call) if call.caller.subject == "greedy" else "fast"


async def wait_until(condition: Callable[[], bool]) -> None:
    with anyio.fail_after(5):
        while not condition():  # noqa: ASYNC110  # waits for a state, not for one event
            await anyio.sleep(0.01)


async def test_hung_tool_ends_at_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(middleware, "CALL_TIMEOUT_S", 0.2, raising=False)
    async with serve(body=hang) as bench:
        with anyio.fail_after(3):
            failed = await bench.call("log_errors", LOGS)
        assert failed["error"]["data"] == {"code": "tool_failed"}
        [result] = bench.audit.results.values()
        assert result.outcome is CallOutcome.ERROR
        assert result.duration_ms >= 150


async def test_one_subject_cannot_take_every_slot() -> None:
    async with serve(body=hang_for_greedy) as bench, anyio.create_task_group() as group:
        for _ in range(10):
            group.start_soon(lambda: bench.call("log_errors", LOGS, bearer=token(subject="greedy")))
        await wait_until(lambda: len(bench.ran) >= 2)
        with anyio.fail_after(3):
            assert "result" in await bench.call("log_errors", LOGS, bearer=token(subject="patient"))
        assert sum(call.caller.subject == "greedy" for call, _ in bench.ran) == 2
        group.cancel_scope.cancel()


async def test_slow_audit_of_refusals_starves_nobody() -> None:
    async with serve() as bench:
        record = bench.audit.record

        async def slow_for_refusals(call: ToolCallRecord) -> None:
            if call.decision != "allowed":
                await anyio.sleep_forever()
            await record(call)

        bench.audit.record = slow_for_refusals  # type: ignore[method-assign]  # a slow database
        async with anyio.create_task_group() as group:
            for number in range(20):
                bearer = token(Role.EXTERNAL, subject=f"s{number}")
                group.start_soon(partial(bench.call, "diff", DIFF, bearer=bearer))
            await anyio.sleep(0.3)
            started = time.perf_counter()
            assert "result" in await bench.call("log_errors", LOGS)
            assert time.perf_counter() - started < 1


async def test_call_cancelled_while_it_waits_is_recorded() -> None:
    async with serve(body=hang) as bench:
        async with anyio.create_task_group() as group:
            for _ in range(MAX_CALLS_PER_SUBJECT):  # two run, the rest wait
                group.start_soon(bench.call, "log_errors", LOGS)
            await wait_until(lambda: len(bench.ran) >= 2)
            await anyio.sleep(0.3)
            group.cancel_scope.cancel()
        await wait_until(lambda: len(bench.audit.results) == MAX_CALLS_PER_SUBJECT)
        assert bench.audit.decisions == ["allowed"] * MAX_CALLS_PER_SUBJECT
        assert len(bench.ran) == 2


async def test_refusal_is_recorded_while_every_slot_is_taken() -> None:
    async with serve(limited_policy(4), body=hang) as bench, anyio.create_task_group() as group:
        for _ in range(4):
            group.start_soon(bench.call, "log_errors", LOGS)
        await wait_until(lambda: len(bench.audit.records) == 4)
        with anyio.fail_after(1):
            await bench.call("log_errors", LOGS)
        assert bench.audit.decisions[-1] == "rate_limited"
        group.cancel_scope.cancel()


async def test_refusal_row_is_written_later_when_it_failed_first() -> None:
    async def fail() -> None:
        raise AuditError

    async with serve(limited_policy(1)) as bench:
        works = bench.audit.before_record
        await bench.call("log_errors", LOGS)
        bench.audit.before_record = fail
        await bench.call("log_errors", LOGS)
        bench.audit.before_record = works
        for _ in range(3):
            assert (await bench.call("log_errors", LOGS))["error"]["data"] == {"code": "rate_limited"}
        assert bench.audit.decisions == ["allowed", "rate_limited"]


async def test_insert_that_lands_after_the_limit_is_closed_as_an_error() -> None:
    async with serve() as bench:
        record = bench.audit.record

        async def commits_although_cancelled(call: ToolCallRecord) -> None:
            try:
                await anyio.sleep_forever()
            finally:
                bench.audit.records.append(call)

        bench.audit.record = commits_although_cancelled  # type: ignore[method-assign]  # a late commit
        refused = await bench.call("log_errors", LOGS)
        bench.audit.record = record  # type: ignore[method-assign]
        assert refused["error"]["data"] == {"code": "temporarily_unavailable"}
        await wait_until(lambda: bool(bench.audit.results))
        [late] = bench.audit.records
        assert bench.audit.results[late.id].outcome is CallOutcome.ERROR
        assert bench.ran == []


async def cancelled() -> None:
    raise asyncio.CancelledError


async def group_of_cancelled() -> None:
    raise BaseExceptionGroup("audit", [asyncio.CancelledError()])


@pytest.mark.parametrize("failure", [cancelled, group_of_cancelled])
async def test_cancellation_inside_the_audit_log_is_only_a_failure(failure: Failure) -> None:
    async with serve() as bench:
        works, bench.audit.before_finish = bench.audit.before_finish, failure
        with anyio.fail_after(5):
            assert "result" in await bench.call("log_errors", LOGS)
            bench.audit.before_finish, bench.audit.before_record = works, failure
            refused = await bench.call("log_errors", LOGS)
        assert refused["error"]["data"] == {"code": "temporarily_unavailable"}
        assert len(bench.ran) == 1


async def test_answer_is_only_what_the_audit_identifies() -> None:
    async with serve() as bench:
        result = (await bench.call("log_errors", LOGS))["result"]
        [record], [stored] = bench.audit.records, bench.audit.results.values()
        assert "structuredContent" not in result
        text = result["content"][0]["text"]
        assert stored.evidence_id == evidence_id(record.tool, record.arguments or {}, text)
        # Clients refuse an answer without the structured content that a listed output schema promises.
        async with bench.client(token()) as client:
            assert all(tool.output_schema is None for tool in (await client.list_tools()).tools)
            assert not (await client.call_tool("log_errors", LOGS)).is_error


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def allowed_record() -> ToolCallRecord:
    checked = RolePolicyEngine(shipped_policy()).check(caller(), "log_errors", LOGS)
    return ToolCallRecord.of(caller(), "log_errors", LOGS, checked)


IMAGE = {"type": "image", "data": "aGk=", "mimeType": "image/png"}


@pytest.mark.parametrize("content", [[IMAGE], [text("a"), IMAGE], [text("a"), text("b")], []])
def test_answer_that_is_not_one_text_is_refused(content: list[dict[str, Any]]) -> None:
    with pytest.raises(ValueError, match="one text block"):
        conclude({"content": content}, allowed_record(), ToolReport())


def test_nothing_unrecorded_travels_beside_the_text() -> None:
    raw = {"content": [{**text("a"), "_meta": {"x": "extra"}}], "_meta": {"y": "extra"}, "z": "extra"}
    assert "extra" not in str(conclude(raw, allowed_record(), ToolReport()).answer)


def test_errors_that_cause_each_other_are_described() -> None:
    first, second = ValueError("a"), KeyError("b")
    first.__cause__, second.__cause__ = second, first
    assert describe(first).endswith("in unknown")
