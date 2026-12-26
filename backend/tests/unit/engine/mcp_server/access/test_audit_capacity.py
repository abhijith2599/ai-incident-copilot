"""The audit log has few connections. No burst may use them up: a tool that ran needs its outcome."""

import asyncio
import gc
import logging
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.mcpserver.exceptions import ToolError

from copilot.core.config import Settings
from copilot.core.db import create_database
from copilot.engine.mcp_server import admission
from copilot.engine.mcp_server.auth import JwtVerifier
from copilot.engine.mcp_server.contracts import CallOutcome, Role
from copilot.engine.mcp_server.middleware import AccessMiddleware
from copilot.engine.mcp_server.policy import RolePolicyEngine, SlidingWindowLimiter
from copilot.engine.mcp_server.slots import CallSlots
from copilot.engine.mcp_server.tool_call import ToolCall
from tests.unit.engine.mcp_server.access.harness import (
    DIFF,
    KEY,
    LOGS,
    Bench,
    MemoryAudit,
    legacy,
    serve,
    shipped_policy,
    token,
)
from tests.unit.engine.mcp_server.access.test_resilience import hang, wait_until

POOL_SIZE = 15
POOL_TIMEOUT_S = 1.9


def use_pool(audit: MemoryAudit, seconds: float) -> None:
    """Make every write take a connection for `seconds`, or fail when none is free in time."""
    pool = anyio.Semaphore(POOL_SIZE)

    async def write() -> None:
        with anyio.fail_after(POOL_TIMEOUT_S):
            async with pool:
                await anyio.sleep(seconds)

    audit.before_record = audit.before_finish = write


def codes(answers: list[dict[str, Any]]) -> set[str]:
    return {answer["error"]["data"]["code"] for answer in answers if "error" in answer}


async def burst(bench: Bench, role: Role, calls: int) -> list[dict[str, Any]]:
    """Three subjects that send all their calls at once."""
    answers = []

    async def ask(bearer: str) -> None:
        answers.append(await bench.call("log_errors", LOGS, bearer=bearer))

    async with anyio.create_task_group() as group:
        for subject in ("a", "b", "c"):
            for _ in range(calls):
                group.start_soon(ask, token(role, subject=subject))
    return answers


@pytest.mark.parametrize(("role", "calls", "seconds"), [(Role.AGENT, 120, 0.1), (Role.EXTERNAL, 30, 0.3)])
async def test_burst_costs_no_call_its_outcome(role: Role, calls: int, seconds: float) -> None:
    async with serve() as bench:
        use_pool(bench.audit, seconds)
        answers = await burst(bench, role, calls)
        rows = bench.audit.records
        allowed = [row for row in rows if row.decision == "allowed"]
        assert len(allowed) == len(bench.ran) > 0
        assert all(bench.audit.results[row.id].outcome is CallOutcome.OK for row in allowed)
        assert codes(answers) == {"rate_limited"}
        refused = [row.caller.subject for row in rows if row.decision == "rate_limited"]
        assert sorted(refused) == ["a", "b", "c"]


async def test_one_subject_cannot_fill_the_server() -> None:
    async with serve(body=hang) as bench, anyio.create_task_group() as group:
        for _ in range(20):
            group.start_soon(bench.call, "log_errors", LOGS)
        await wait_until(lambda: "rate_limited" in bench.audit.decisions)
        assert bench.audit.decisions.count("allowed") == admission.MAX_CALLS_PER_SUBJECT
        group.start_soon(lambda: bench.call("log_errors", LOGS, bearer=token(subject="other")))
        await wait_until(lambda: any(call.caller.subject == "other" for call, _ in bench.ran))
        group.cancel_scope.cancel()


def test_every_write_fits_into_the_pool() -> None:
    pool: Any = create_database(Settings()).engine.pool  # QueuePool, which the generic type hides
    assert admission.MAX_CALLS + admission.MAX_REFUSALS < pool.size() + pool._max_overflow == POOL_SIZE


async def test_failed_outcome_is_written_again() -> None:
    attempts = []

    async def fail_once() -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError

    async with serve() as bench:
        bench.audit.before_finish = fail_once
        await bench.call("log_errors", LOGS)
        assert [result.outcome for result in bench.audit.results.values()] == [CallOutcome.OK]


async def test_log_that_ignores_cancellation_cannot_pile_up_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("copilot.engine.mcp_server.audit_writer.AUDIT_TIMEOUT_S", 0.02)
    release, started = anyio.Event(), []

    async def stubborn() -> None:
        started.append(1)
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    async with serve() as bench:
        bench.audit.before_record = stubborn
        for _ in range(3):
            for number in range(20):
                await bench.call("log_errors", LOGS, bearer=token(subject=f"s{number}"))
                await bench.call("diff", DIFF, bearer=token(Role.EXTERNAL, subject=f"s{number}"))
        most = len(started)
        release.set()  # before any check, or a failing one leaves tasks that never end
        assert most <= admission.MAX_CALLS + admission.MAX_REFUSALS
        assert bench.ran == []
        bench.audit.before_record = anyio.lowlevel.checkpoint
        await wait_until(lambda: len(bench.audit.records) == len(started))
        await anyio.sleep(0.1)
        assert "result" in await bench.call("log_errors", LOGS)


async def raise_group() -> None:
    raise BaseExceptionGroup("tool", [asyncio.CancelledError(), KeyError("x")])


async def exit_process() -> None:
    raise SystemExit(3)


async def exit_generator() -> None:
    raise GeneratorExit


async def pretend_cancelled() -> None:
    raise asyncio.CancelledError


@pytest.mark.parametrize("crash", [raise_group, exit_process, exit_generator, pretend_cancelled])
@pytest.mark.parametrize("old_protocol", [True, False])
async def test_no_crash_of_a_tool_reaches_the_server(
    crash: Callable[[], Awaitable[None]], old_protocol: bool
) -> None:
    async def body(call: ToolCall) -> str:
        if call.caller.subject == "crash":
            await crash()
        return "fine"

    async with serve(body=body) as bench:
        bearer = token(subject="crash")
        with anyio.fail_after(5):
            if old_protocol:
                params = {"name": "log_errors", "arguments": LOGS}
                assert "tool_failed" in (await bench.post(legacy("tools/call", params), bearer=bearer)).text
            else:
                failed = await bench.call("log_errors", LOGS, bearer=bearer)
                assert failed["error"]["data"] == {"code": "tool_failed"}
        assert [result.outcome for result in bench.audit.results.values()] == [CallOutcome.ERROR]
        assert "result" in await bench.call("log_errors", LOGS)


async def test_hanging_up_during_a_write_loses_neither_row_nor_outcome() -> None:
    writing = anyio.Event()

    async def slow_write() -> None:
        writing.set()
        await anyio.sleep(0.2)

    async with serve() as bench:
        bench.audit.before_record = slow_write
        async with anyio.create_task_group() as group:
            group.start_soon(bench.call, "log_errors", LOGS)
            await writing.wait()
            group.cancel_scope.cancel()
        await wait_until(lambda: bool(bench.audit.results))
        assert [row.id for row in bench.audit.records] == list(bench.audit.results)


async def test_client_that_hangs_up_is_no_tool_failure(written_logs: Callable[[], str]) -> None:
    async with serve(body=hang) as bench:
        async with anyio.create_task_group() as group:
            group.start_soon(bench.call, "log_errors", LOGS)
            await wait_until(lambda: bool(bench.ran))
            group.cancel_scope.cancel()
        await wait_until(lambda: bool(bench.audit.results))
    assert "tool_call_failed" not in written_logs()


async def test_only_the_handshake_notification_passes() -> None:
    gate = AccessMiddleware(RolePolicyEngine(shipped_policy()), SlidingWindowLimiter(), MemoryAudit())
    verified = await JwtVerifier(KEY.public_key()).verify_token(token())
    assert verified is not None
    passed = []

    async def call_next(ctx: Any) -> None:
        passed.append(ctx.method)

    auth_context_var.set(AuthenticatedUser(verified))
    for method in ("initialized", "cancelled", "progress", "roots/list_changed"):
        ctx: Any = SimpleNamespace(request_id=None, method=f"notifications/{method}", params={})
        assert await gate(ctx, call_next) is None
    ctx = SimpleNamespace(
        request_id=None, method="tools/call", params={"name": "log_errors", "arguments": LOGS}
    )
    assert await gate(ctx, call_next) is None
    assert passed == ["notifications/initialized"]


async def test_slots_forget_a_subject_that_has_no_calls() -> None:
    slots = CallSlots()
    async with slots.hold("a"), slots.hold("a"):
        assert set(slots._shares) == {"a"}
    assert slots._shares == {}


async def test_tool_gets_no_parameter_that_nobody_checked() -> None:
    async with serve() as bench:
        params = {"name": "log_errors", "arguments": LOGS, "task": {"ttl": 1000}, "extra": 1}
        await bench.post(legacy("tools/call", params))
        assert bench.params == [{"name", "arguments"}]


async def test_text_of_a_deliberate_tool_error_is_not_logged(written_logs: Callable[[], str]) -> None:
    async def refuse(_: ToolCall) -> str:
        raise ToolError("hunter2")

    async with serve(body=refuse) as bench:
        logging.getLogger("mcp.server.mcpserver.server").setLevel(logging.DEBUG)
        assert "hunter2" not in str(await bench.call("log_errors", LOGS))
    assert "hunter2" not in written_logs()


async def test_error_of_a_late_write_is_not_logged_by_asyncio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("copilot.engine.mcp_server.audit_writer.AUDIT_TIMEOUT_S", 0.05)
    reported: list[dict[str, Any]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _, context: reported.append(context))

    async def fail_late() -> None:
        try:
            await anyio.sleep_forever()
        finally:
            raise ConnectionError("hunter2")

    async with serve() as bench:
        bench.audit.before_record = fail_late
        await bench.call("log_errors", LOGS)
        await anyio.sleep(0.2)
        gc.collect()
        assert reported == []
