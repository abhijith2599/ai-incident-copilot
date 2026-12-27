"""What the host adds around the access checks: scrubbed server errors and the audit log's own pool."""

import asyncio
import logging
import socket
from collections.abc import Callable
from pathlib import Path

import anyio
import pytest

from copilot.core.config import Settings
from copilot.core.db import Database, create_database
from copilot.engine.mcp_server.admission import MAX_CALLS, MAX_REFUSALS
from copilot.engine.mcp_server.log_guard import describe
from copilot.mcp_app import create_mcp_app, postgres_store
from tests.unit.engine.mcp_server.access.conftest import written_logs
from tests.unit.mcp_app.harness import Store, settings_in

__all__ = ["written_logs"]  # the fixture that captures what the served process would print
LEAK = "/data/private/logs.parquet"


@pytest.mark.parametrize("as_text", [False, True])
def test_22_the_server_does_not_print_exception_text(
    tmp_path: Path, written_logs: Callable[[], str], as_text: bool
) -> None:
    create_mcp_app(settings_in(tmp_path), Store().as_store())
    server_log = logging.getLogger("uvicorn.error")
    if as_text:  # how a failure of the application lifespan arrives
        server_log.error(f"Traceback (most recent call last):\n  File x\nOSError: {LEAK}")
    else:
        server_log.error("Exception in ASGI application\n", exc_info=OSError(LEAK))
    server_log.info("Uvicorn running")

    logs = written_logs()
    assert "logs.parquet" not in logs
    assert "Uvicorn running" in logs
    assert as_text or "OSError" in logs


async def test_the_audit_log_has_its_own_pool_and_is_closed_first(monkeypatch: pytest.MonkeyPatch) -> None:
    pools: list[Database] = []
    closed: list[str] = []

    def opened(settings: Settings, **options: float) -> Database:
        pools.append(create_database(settings, **options))
        return pools[-1]

    async def note_audit(_self: object) -> None:
        await anyio.lowlevel.checkpoint()
        closed.append("audit")

    async def note_database(_self: object) -> None:
        await anyio.lowlevel.checkpoint()
        closed.append("database")

    monkeypatch.setattr("copilot.mcp_app.create_database", opened)
    monkeypatch.setattr("copilot.mcp_app.PostgresAuditLog.close", note_audit)
    monkeypatch.setattr(Database, "close", note_database)
    await postgres_store(Settings()).close()

    writing, probing = pools
    assert writing.engine.pool is not probing.engine.pool
    assert writing.engine.pool.size() + 10 >= MAX_CALLS + MAX_REFUSALS  # type: ignore[attr-defined]  # QueuePool
    assert closed == ["audit", "database", "database"]


def test_22_asyncio_reports_no_exception_text(tmp_path: Path, written_logs: Callable[[], str]) -> None:
    create_mcp_app(settings_in(tmp_path), Store().as_store())
    error = socket.gaierror(11001, "getaddrinfo failed for db.internal.example")
    message = f"Future exception was never retrieved\nfuture: <Future finished exception={error!r}>"
    logging.getLogger("asyncio").error(
        message,
        exc_info=error,
    )

    logs = written_logs()
    assert "db.internal.example" not in logs
    assert "Future exception was never retrieved" in logs
    assert "gaierror" in logs


def test_a_timeout_is_named_and_not_the_cancellation_behind_it() -> None:
    error = TimeoutError()
    error.__cause__ = asyncio.CancelledError()

    assert describe(error).startswith("TimeoutError")
