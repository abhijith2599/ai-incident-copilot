"""The served app with the real audit log under a burst: every call that ran has its outcome stored."""

import asyncio
from collections import Counter
from pathlib import Path

import pytest
from mcp.shared.exceptions import MCPError
from sqlalchemy import text

from copilot.core.config import get_settings
from copilot.core.db import create_database
from copilot.engine.mcp_server.auth import ensure_key_pair
from copilot.mcp_app import create_mcp_app
from tests.unit.mcp_app.harness import WINDOW, Served, Store, settings_in

pytestmark = pytest.mark.integration
SUBJECTS = ("triage", "review", "editor")
CALLS_EACH = 40


async def _burst(served: Served, subject: str) -> list[bool]:
    """Call one tool many times at once; say which calls were answered."""
    arguments = {"service": "payments", **WINDOW}
    async with served.client(served.token(subject=subject)) as client:

        async def call() -> bool:
            try:
                result = await client.call_tool("log_errors", arguments)
            except MCPError as refused:
                assert refused.error.data == {"code": "rate_limited"}
                return False
            assert not result.is_error
            return True

        return await asyncio.gather(*(call() for _ in range(CALLS_EACH)))


async def _rows() -> list[tuple[str, str, str | None]]:
    database = create_database(get_settings())
    try:
        async with database.sessions() as session:
            found = await session.execute(text("select subject, decision, outcome from tool_calls"))
            return [(row.subject, row.decision, row.outcome) for row in found]
    finally:
        await database.close()


async def test_every_allowed_call_of_a_burst_has_an_outcome(migrated_database: str, tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    app = create_mcp_app(settings)
    async with app.router.lifespan_context(app):
        key = ensure_key_pair(settings.mcp_private_key_file, settings.mcp_public_key_file)
        served = Served(app, Store(), key)  # the store is unused: the app records in Postgres
        answered = await asyncio.gather(*(_burst(served, subject) for subject in SUBJECTS))

    rows = await _rows()
    allowed = [(subject, outcome) for subject, decision, outcome in rows if decision == "allowed"]
    assert all(outcome is not None for _, outcome in allowed)
    assert Counter(subject for subject, _ in allowed) == {
        subject: sum(ran) for subject, ran in zip(SUBJECTS, answered, strict=True)
    }
    assert allowed
