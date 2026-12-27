"""The audit log in Postgres. Each write is one short transaction with a hard deadline."""

import asyncio
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Insert, Update, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from copilot.engine.mcp_server.audit.models import ToolCall
from copilot.engine.mcp_server.contracts import AuditError, CallResult, DecisionCode, ToolCallRecord

AUDIT_TIMEOUT_SECONDS: Final = 2.0
# Below the 2 s promise, leaving room for scheduling the answer.
_DEADLINE_SECONDS: Final = 1.9


class PostgresAuditLog:
    """Writes calls to `tool_calls`.

    A write runs in its own task and is abandoned at the deadline, so a driver that hangs while rolling
    back cannot hold the caller. A cancelled caller does not cancel the write: the outcome of a call whose
    client went away is still stored. A commit already on the wire at the deadline may still land, leaving
    a row without an outcome for a call that was refused.
    """

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], *, deadline_s: float = _DEADLINE_SECONDS
    ) -> None:
        """Use `sessions` for every write; each write gives up after `deadline_s`."""
        self._sessions = sessions
        self._deadline_s = deadline_s
        self._pending: set[asyncio.Task[None]] = set()

    async def record(self, call: ToolCallRecord) -> None:
        """Store the call before it runs; raise `AuditError` if that fails or is slow."""
        await self._write("record", _insertion(call))

    async def finish(self, call_id: UUID, result: CallResult) -> None:
        """Add the outcome; raise `AuditError` for an unknown, refused or finished call too."""
        await self._write("finish", _completion(call_id, result))

    async def check(self) -> None:
        """Raise unless the table can be read in time: the database is up and migrated."""
        async with asyncio.timeout(self._deadline_s), self._sessions() as session:
            await session.execute(select(ToolCall.id).limit(1))

    async def close(self) -> None:
        """Wait for writes still running, then cancel the rest. Call before closing the database.

        Both waits are bounded by the write deadline.
        """
        if not self._pending:
            return
        _, unfinished = await asyncio.wait(set(self._pending), timeout=self._deadline_s)
        for task in unfinished:
            task.cancel()
        if unfinished:
            await asyncio.wait(unfinished, timeout=self._deadline_s)

    async def _write(self, operation: str, statement: Insert | Update) -> None:
        task = asyncio.create_task(self._execute(statement))
        self._pending.add(task)
        task.add_done_callback(self._settle)
        done, _ = await asyncio.wait({task}, timeout=self._deadline_s)
        if not done:
            task.cancel()
            raise _failure(operation, TimeoutError())
        error = task.exception()
        if error is not None:
            raise _failure(operation, error)

    async def _execute(self, statement: Insert | Update) -> None:
        async with asyncio.timeout(self._deadline_s), self._sessions.begin() as session:
            written = await session.execute(statement.returning(ToolCall.id))
            if written.first() is None:
                raise LookupError

    def _settle(self, task: asyncio.Task[None]) -> None:
        self._pending.discard(task)
        if not task.cancelled():
            task.exception()  # retrieved here too, for a write whose caller stopped waiting


def _failure(operation: str, error: BaseException) -> AuditError:
    # Only the type: driver messages carry the DSN, the SQL and the values.
    return AuditError(f"audit {operation} failed ({type(error).__name__})")


def _insertion(call: ToolCallRecord) -> Insert:
    values: dict[str, Any] = {  # Any: one value per column, of the column's type
        "id": call.id,
        "called_at": call.called_at,
        "subject": call.caller.subject,
        "role": call.caller.role.value,
        "scope": call.caller.scope,
        "jti": call.caller.jti,
        "run_id": call.caller.run_id,
        "tool": call.tool,
        "decision": call.decision.value,
        "arguments": call.arguments,
        "rejected_size": call.rejected.size if call.rejected else None,
        "rejected_sha256": call.rejected.sha256 if call.rejected else None,
    }
    return insert(ToolCall).values(values)


def _completion(call_id: UUID, result: CallResult) -> Update:
    # The conditions make "finish once, allowed calls only" atomic under concurrent finishes.
    return (
        update(ToolCall)
        .where(
            ToolCall.id == call_id,
            ToolCall.decision == DecisionCode.ALLOWED.value,
            ToolCall.outcome.is_(None),
        )
        .values(result.model_dump(mode="json"))
    )
