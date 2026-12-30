"""The client against the real server process, with the audit log in Postgres."""

import asyncio
import socket
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import text

from copilot.core.config import get_settings
from copilot.core.db import create_database
from copilot.engine.agent.contracts import Evidence
from copilot.engine.agent.errors import ToolAccessError
from copilot.engine.agent.tool_client import open_tools
from copilot.run_token import RunTokenSource
from tests.unit.engine.agent.parts import tool_request
from tests.unit.mcp_app.harness import SNAPSHOT_SCOPE, SNAPSHOTS, WINDOW

pytestmark = pytest.mark.integration
# The port is a constant of the server, so this test sets another one before it starts.
SERVE = """
import sys
from copilot import mcp_app
mcp_app.MCP_PORT = int(sys.argv[1])
mcp_app.ALLOWED_HOSTS = (f"127.0.0.1:{sys.argv[1]}",)
sys.exit(mcp_app.main())
"""
ASKS = [tool_request(tool, service="payments", **WINDOW) for tool in ("error_rate", "latency_p95")]


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


async def wait_until_ready(url: str) -> None:
    async with httpx2.AsyncClient(trust_env=False) as http:
        for _ in range(150):
            try:
                if (await http.get(f"{url}/readyz")).status_code == 200:
                    return
            except httpx2.TransportError:
                pass
            await asyncio.sleep(0.2)
    pytest.fail("the tool server did not start")


@pytest.fixture
def run_id() -> UUID:
    return uuid4()


@pytest.fixture
def tokens(run_id: UUID, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RunTokenSource:
    source = RunTokenSource.throwaway(run_id, SNAPSHOT_SCOPE)
    pem = source.public_key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    (tmp_path / "public.pem").write_bytes(pem)
    monkeypatch.setenv("MCP_PUBLIC_KEY_FILE", str(tmp_path / "public.pem"))
    monkeypatch.setenv("SNAPSHOT_DIR", str(SNAPSHOTS))
    return source


@pytest.fixture
async def server(
    migrated_database: str, tokens: RunTokenSource
) -> AsyncIterator[tuple[str, subprocess.Popen[bytes]]]:
    port = free_port()
    process = subprocess.Popen([sys.executable, "-c", SERVE, str(port)])  # noqa: ASYNC220, S603
    try:
        await wait_until_ready(f"http://127.0.0.1:{port}")
        yield f"http://127.0.0.1:{port}/mcp", process
    finally:
        process.kill()
        process.wait(timeout=10)


async def audit_rows() -> list[tuple[str, str, str, str | None]]:
    database = create_database(get_settings())
    try:
        async with database.sessions() as session:
            found = await session.execute(
                text("select run_id::text, subject, scope, evidence_id from tool_calls")
            )
            return [(row.run_id, row.subject, row.scope, row.evidence_id) for row in found]
    finally:
        await database.close()


async def test_a_run_reads_its_evidence_and_stops_when_the_server_dies(
    server: tuple[str, subprocess.Popen[bytes]], tokens: RunTokenSource, run_id: UUID
) -> None:
    url, process = server
    async with open_tools(url, tokens) as tools:
        results = await tools.call_many(ASKS)
        rows = await audit_rows()
        process.kill()
        process.wait(timeout=10)
        with pytest.raises(ToolAccessError):
            # Connections kept from before can break in their own way first; a new one is always refused.
            for _ in range(2):
                await tools.call_many(ASKS)

    assert all(isinstance(item, Evidence) for item in results)
    assert {(row[0], row[1], row[2]) for row in rows} == {(str(run_id), f"agent:{run_id}", SNAPSHOT_SCOPE)}
    assert {row[3] for row in rows} == {item.evidence_id for item in results if isinstance(item, Evidence)}
