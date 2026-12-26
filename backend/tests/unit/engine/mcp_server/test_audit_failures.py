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
