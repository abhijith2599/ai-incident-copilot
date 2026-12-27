"""How the parts of the server are put together: limits, pools, order of closing and the compose file."""

from pathlib import Path
from typing import Any

import anyio
import pytest
import yaml

from copilot.core.config import Settings
from copilot.core.db import Database, create_database
from copilot.engine.mcp_server.audit import AUDIT_TIMEOUT_SECONDS, PostgresAuditLog
from copilot.engine.mcp_server.errors import AuditUnreachableError
from copilot.engine.mcp_server.resolver import ScopedProviderResolver
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from copilot.mcp_app import create_mcp_app, postgres_store, server_config
from tests.unit.engine.mcp_server.access.conftest import written_logs
from tests.unit.engine.mcp_server.access.harness import LEGACY, legacy
from tests.unit.mcp_app.harness import WINDOW, Store, serve, settings_in

__all__ = ["written_logs"]  # the fixture that captures what the served process would print
REPO_ROOT = Path(__file__).resolve().parents[4]


def test_the_server_listens_where_it_is_told_and_stops_in_bounded_time(tmp_path: Path) -> None:
    settings = settings_in(tmp_path, mcp_host="127.0.0.2")
    config = server_config(create_mcp_app(settings, Store().as_store()), settings)

    assert (config.host, config.port) == ("127.0.0.2", 8100)
    assert config.timeout_graceful_shutdown == 10
    assert (config.limit_concurrency, config.access_log, config.ws) == (64, False, "none")


async def test_the_audit_store_is_closed_after_what_writes_to_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[str] = []

    async def close_resolver(_self: object) -> None:
        await anyio.lowlevel.checkpoint()
        closed.append("resolver")

    class Recording(Store):
        async def _close(self) -> None:
            await anyio.lowlevel.checkpoint()
            closed.append("audit store")

    monkeypatch.setattr(ScopedProviderResolver, "close", close_resolver)
    async with serve(tmp_path, Recording()):
        pass

    assert closed == ["resolver", "audit store"]


async def test_writes_and_probes_use_their_own_pools_and_give_up_in_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pools: list[Database] = []
    limits: list[float] = []
    probed: list[object] = []

    def opened(settings: Settings, *, timeout_s: float) -> Database:
        limits.append(timeout_s)
        pools.append(create_database(settings, timeout_s=timeout_s))
        return pools[-1]

    async def check(self: PostgresAuditLog) -> None:
        await anyio.lowlevel.checkpoint()
        probed.append(self._sessions)

    monkeypatch.setattr("copilot.mcp_app.create_database", opened)
    monkeypatch.setattr(PostgresAuditLog, "check", check)
    store = postgres_store(Settings())
    await store.check()
    await store.close()

    writing, probing = pools
    assert limits == [AUDIT_TIMEOUT_SECONDS] * 2
    assert isinstance(store.log, PostgresAuditLog)
    assert store.log._sessions is writing.sessions
    assert probed == [probing.sessions]


async def test_a_failed_start_says_why(tmp_path: Path, written_logs: Any) -> None:
    async def refuse() -> None:
        await anyio.lowlevel.checkpoint()
        raise ConnectionError("db.internal.example")

    with pytest.raises(AuditUnreachableError):
        async with serve(tmp_path, Store(refuse)):
            pytest.fail("served without an audit log")

    logs = written_logs()
    assert "mcp.audit_unreachable" in logs
    assert "alembic upgrade head" in logs
    assert "db.internal.example" not in logs


async def test_no_session_is_kept_between_requests(tmp_path: Path) -> None:
    body = legacy(
        "initialize",
        {"protocolVersion": LEGACY, "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
    )
    accept = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
    async with serve(tmp_path) as served, served.http(served.token()) as http:
        response = await http.post("/mcp", json=body, headers=accept)

    assert response.status_code == 200
    assert "mcp-session-id" not in response.headers


async def test_snapshots_are_read_within_the_configured_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits: list[str] = []
    opened = SnapshotProvider.open

    def spy(directory: Path, memory_limit: str) -> SnapshotProvider:
        limits.append(memory_limit)
        return opened(directory, memory_limit)

    monkeypatch.setattr(SnapshotProvider, "open", spy)
    async with serve(tmp_path, duckdb_memory_limit="123MB") as served:
        await served.ask("log_errors", {"service": "payments", **WINDOW})

    assert limits == ["123MB"]


def test_compose_waits_for_the_migration_and_for_readiness() -> None:
    compose = yaml.safe_load((REPO_ROOT / "infra" / "compose.yaml").read_text(encoding="utf-8"))
    service = compose["services"]["mcp"]

    assert service["depends_on"] == {
        "postgres": {"condition": "service_healthy"},
        "migrate": {"condition": "service_completed_successfully"},
    }
    assert "http://127.0.0.1:8100/readyz" in service["healthcheck"]["test"][-1]


def test_compose_mounts_a_folder_that_holds_only_the_public_key() -> None:
    compose = yaml.safe_load((REPO_ROOT / "infra" / "compose.yaml").read_text(encoding="utf-8"))
    key, *_ = compose["services"]["mcp"]["volumes"]

    assert key == "${MCP_PUBLIC_KEY_DIR:-../data/mcp-keys/public}:/run/mcp/public:ro"
    assert Settings().mcp_public_key_file.parts[-3:] == ("mcp-keys", "public", "public.pem")
