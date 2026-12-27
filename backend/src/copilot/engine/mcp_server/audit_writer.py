"""Writes to the audit log within a time limit, whatever the log does and even if the client has gone."""

import asyncio
from collections.abc import Coroutine
from typing import Any, Final

import anyio

from copilot.core.logging import get_logger
from copilot.engine.mcp_server.admission import Seat
from copilot.engine.mcp_server.answers import FAILED
from copilot.engine.mcp_server.contracts import AuditLog, CallResult, DecisionCode, ToolCallRecord
from copilot.engine.mcp_server.log_guard import describe

AUDIT_TIMEOUT_S: Final = 2.0
FINISH_ATTEMPTS: Final = 2
log = get_logger(__name__)
Write = asyncio.Task[None]


class AuditWriter:
    """Runs each write as its own task: a cancellation inside the log is then only a failed write.

    Every write belongs to the seat of its call, which bounds how many can exist.
    """

    def __init__(self, audit: AuditLog) -> None:
        """Write to `audit`."""
        self._audit = audit
        self._tasks: set[Write] = set()  # the event loop itself keeps only weak references

    async def record(self, call: ToolCallRecord, seat: Seat) -> bool:
        """Store the call and say whether that is certain. If not, the call must not run."""
        write = self._start(self._audit.record(call), seat)
        error = await _settle(write)
        if error is None:
            return True
        log.error("tool_call_not_recorded", call_id=str(call.id), error=describe(error))
        if call.decision is DecisionCode.ALLOWED:
            self._start(self._close(write, call, seat), seat)
        return False

    async def finish(self, call: ToolCallRecord, result: CallResult, seat: Seat) -> None:
        """Add the outcome. A failure is only logged, because the tool has already run.

        So while Postgres is paused, an answered call can be left without an outcome; this is accepted.
        """
        for _ in range(FINISH_ATTEMPTS):
            error = await _settle(self._start(self._audit.finish(call.id, result), seat))
            if error is None:
                return
            log.error("tool_outcome_not_recorded", call_id=str(call.id), error=describe(error))

    async def _close(self, write: Write, call: ToolCallRecord, seat: Seat) -> None:
        """An insert can commit after we gave up on it. Its row says `allowed`, so end it as failed."""
        await asyncio.wait({write}, timeout=AUDIT_TIMEOUT_S)
        await _settle(self._start(self._audit.finish(call.id, FAILED), seat))  # fails when there is no row

    def _start(self, write: Coroutine[Any, Any, None], seat: Seat) -> Write:
        task = asyncio.create_task(write)
        seat.hold()
        task.add_done_callback(lambda _: seat.release())
        self._tasks.add(task)
        task.add_done_callback(self._forget)
        return task

    def _forget(self, task: Write) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()  # marks it as seen, or asyncio logs its text


async def _settle(write: Write) -> BaseException | None:
    """Wait for the write, even if the client is gone, and return what went wrong."""
    with anyio.CancelScope(shield=True):
        await asyncio.wait({write}, timeout=AUDIT_TIMEOUT_S)
    if not write.done():
        write.cancel()
        return TimeoutError()
    return asyncio.CancelledError() if write.cancelled() else write.exception()
