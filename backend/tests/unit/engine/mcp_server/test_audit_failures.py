"""The Postgres log against a fake session factory: deadlines and clean errors, without a database."""

import asyncio
import time
from types import TracebackType
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from copilot.engine.mcp_server.audit import AUDIT_TIMEOUT_SECONDS, PostgresAuditLog
from copilot.engine.mcp_server.contracts import AuditError
from tests.unit.engine.mcp_server.audit_contract import allowed_call

DEADLINE = 0.1
DRIVER_TEXT = "postgresql://user:hunter2@db INSERT INTO tool_calls"


class StuckSessions:
    """A transaction that never opens, or fails; a stuck one also refuses to be cancelled quickly."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.release = asyncio.Event()

    def begin(self) -> "StuckSessions":
        return self

    async def __aenter__(self) -> None:
        if self.error:
            raise self.error
        try:
            await asyncio.sleep(60)
        finally:
            # Stands for a rollback on a dead connection.
            await self.release.wait()

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        return None


def log_over(sessions: StuckSessions) -> PostgresAuditLog:
    return PostgresAuditLog(cast("async_sessionmaker[AsyncSession]", sessions), deadline_s=DEADLINE)


def test_default_deadline_is_within_the_promise() -> None:
    log = PostgresAuditLog(cast("async_sessionmaker[AsyncSession]", StuckSessions()))

    assert log._deadline_s < AUDIT_TIMEOUT_SECONDS


async def test_hanging_cleanup_does_not_hold_the_caller() -> None:
    sessions = StuckSessions()
    log = log_over(sessions)
    started = time.monotonic()

    with pytest.raises(AuditError, match="audit record failed"):
        await log.record(allowed_call())

    assert time.monotonic() - started < DEADLINE + 0.5
    sessions.release.set()
    await log.close()


async def test_error_message_and_chain_carry_no_driver_text() -> None:
    log = log_over(StuckSessions(OSError(DRIVER_TEXT)))

    with pytest.raises(AuditError) as caught:
        await log.record(allowed_call())

    assert str(caught.value) == "audit record failed (OSError)"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


class SlowSessions:
    """A transaction that takes `delay` to open and notes when it was left, either way."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self.entered = False
        self.cleaned_up = False

    def begin(self) -> "SlowSessions":
        return self

    async def __aenter__(self) -> None:
        try:
            await asyncio.sleep(self.delay)
            self.entered = True
            raise OSError
        finally:
            # One more turn of the loop, as a real rollback needs.
            await asyncio.sleep(0)
            self.cleaned_up = True

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        return None


async def abandon_a_write(sessions: SlowSessions, deadline_s: float) -> PostgresAuditLog:
    log = PostgresAuditLog(cast("async_sessionmaker[AsyncSession]", sessions), deadline_s=deadline_s)
    caller = asyncio.create_task(log.record(allowed_call()))
    await asyncio.sleep(0.01)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    return log


async def test_close_waits_for_a_running_write() -> None:
    sessions = SlowSessions(delay=DEADLINE)
    log = await abandon_a_write(sessions, deadline_s=5)

    await log.close()

    assert sessions.entered


async def test_close_cancels_a_stuck_write_and_lets_it_clean_up() -> None:
    sessions = SlowSessions(delay=60)
    log = await abandon_a_write(sessions, deadline_s=60)
    log._deadline_s = DEADLINE
    started = time.monotonic()

    await log.close()

    assert sessions.cleaned_up
    assert not sessions.entered
    assert time.monotonic() - started < 1


async def test_close_is_bounded_when_cleanup_hangs() -> None:
    sessions = StuckSessions()
    log = log_over(sessions)
    with pytest.raises(AuditError):
        await log.record(allowed_call())
    started = time.monotonic()

    await log.close()

    assert time.monotonic() - started < 2 * DEADLINE + 0.5
    sessions.release.set()
