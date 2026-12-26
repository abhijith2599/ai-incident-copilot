"""Behaviour every audit log must have. Each implementation subclasses it and provides `audit`."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest

from copilot.engine.mcp_server.contracts import (
    CATALOGUE,
    MAX_CONTAINS_CHARS,
    AuditError,
    AuditLog,
    Caller,
    CallOutcome,
    CallResult,
    CheckedCall,
    DecisionCode,
    Role,
    ToolCallRecord,
    ToolName,
    evidence_id,
)

Stored = tuple[ToolCallRecord, CallResult | None]
SNAPSHOT = "inc-20261201T100000Z-0a1b2c"


@dataclass
class Harness:
    log: AuditLog
    stored: Callable[[], Awaitable[dict[UUID, Stored]]]


def caller(run_id: UUID | None = None) -> Caller:
    return Caller(
        subject="agent-1", role=Role.AGENT, scope=f"snapshot:{SNAPSHOT}", jti="t" * 64, run_id=run_id
    )


def allowed_call(contains: str = "timeout") -> ToolCallRecord:
    raw = {
        "service": "gateway",
        "start": "2026-12-01T10:00:00Z",
        "end": "2026-12-01T10:15:00Z",
        "contains": contains,
    }
    checked = CheckedCall(
        code=DecisionCode.ALLOWED,
        tool=ToolName.LOG_ERRORS,
        arguments=CATALOGUE[ToolName.LOG_ERRORS].model_validate(raw),
        services=frozenset({"gateway"}),
    )
    return ToolCallRecord.of(caller(uuid4()), "log_errors", raw, checked)


def refused_call(tool: str, raw: object) -> ToolCallRecord:
    return ToolCallRecord.of(caller(), tool, raw, CheckedCall(code=DecisionCode.TOOL_NOT_AVAILABLE))


def ok_result() -> CallResult:
    return CallResult(
        outcome=CallOutcome.OK,
        duration_ms=12,
        chars=2400,
        truncated=True,
        sha256="a" * 64,
        evidence_id=evidence_id("log_errors", {}, "answer"),
    )


class AuditLogContract:
    async def test_recorded_call_reads_back_unchanged(self, audit: Harness) -> None:
        call = allowed_call()

        await audit.log.record(call)

        assert (await audit.stored())[call.id] == (call, None)

    @pytest.mark.parametrize(
        "result", [ok_result(), CallResult(outcome=CallOutcome.ERROR, duration_ms=0)], ids=["ok", "error"]
    )
    async def test_finish_adds_the_outcome(self, audit: Harness, result: CallResult) -> None:
        call = allowed_call()
        await audit.log.record(call)

        await audit.log.finish(call.id, result)

        assert (await audit.stored())[call.id] == (call, result)

    async def test_finish_of_unknown_call_fails(self, audit: Harness) -> None:
        with pytest.raises(AuditError):
            await audit.log.finish(uuid4(), ok_result())

    async def test_second_finish_fails_and_keeps_the_first(self, audit: Harness) -> None:
        call = allowed_call()
        await audit.log.record(call)
        await audit.log.finish(call.id, ok_result())

        with pytest.raises(AuditError):
            await audit.log.finish(call.id, CallResult(outcome=CallOutcome.ERROR, duration_ms=1))

        assert (await audit.stored())[call.id][1] == ok_result()

    async def test_concurrent_finishes_let_exactly_one_through(self, audit: Harness) -> None:
        call = allowed_call()
        await audit.log.record(call)

        done = await asyncio.gather(
            *(audit.log.finish(call.id, ok_result()) for _ in range(8)), return_exceptions=True
        )

        assert sum(item is None for item in done) == 1
        assert sum(isinstance(item, AuditError) for item in done) == 7

    async def test_refused_call_cannot_be_finished(self, audit: Harness) -> None:
        call = refused_call("drop_table", {"x": 1})
        await audit.log.record(call)

        with pytest.raises(AuditError):
            await audit.log.finish(call.id, ok_result())

        assert (await audit.stored())[call.id] == (call, None)

    async def test_repeated_id_fails(self, audit: Harness) -> None:
        call = allowed_call()
        await audit.log.record(call)

        with pytest.raises(AuditError):
            await audit.log.record(call)

    @pytest.mark.parametrize(
        "tool",
        [
            "\x00" * 70,
            "a" * 3_000_000,
            "tool\x1b[2J\r\n\u202e",
            "\ud800\udfff",
            "'; DROP TABLE tool_calls;--",
        ],
        ids=["nul", "3mb", "control", "surrogate", "sql"],
    )
    async def test_hostile_tool_name_leaves_a_bounded_record(self, audit: Harness, tool: str) -> None:
        call = refused_call(tool, {"blob": "\x00" * 65536})

        await audit.log.record(call)

        assert (await audit.stored())[call.id] == (call, None)
        assert call.arguments is None

    async def test_largest_unicode_argument_is_stored_exactly(self, audit: Harness) -> None:
        text = ("\U0001f525\u202e\u2028\\u0000'\"" * MAX_CONTAINS_CHARS)[:MAX_CONTAINS_CHARS]
        call = allowed_call(contains=text)

        await audit.log.record(call)

        stored = (await audit.stored())[call.id][0]
        assert stored.arguments is not None
        assert stored.arguments["contains"] == text

    @pytest.mark.parametrize("update", [{"tool": "a\x00b"}, {"arguments": {"contains": "a\x00b"}}])
    async def test_unstorable_text_is_refused(self, audit: Harness, update: dict[str, object]) -> None:
        call = allowed_call().model_copy(update=update)

        with pytest.raises(AuditError):
            await audit.log.record(call)

        assert await audit.stored() == {}

    async def test_200_concurrent_records_are_all_stored(self, audit: Harness) -> None:
        calls = [allowed_call(contains=str(number)) for number in range(200)]
        await asyncio.gather(*(audit.log.record(call) for call in calls))

        stored = await audit.stored()
        assert stored == {call.id: (call, None) for call in calls}
