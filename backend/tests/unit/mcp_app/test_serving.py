"""The assembled server: tools on a snapshot, the probes, and what it needs to start and stop."""

from pathlib import Path

import anyio
import pytest
import uvicorn
from starlette.applications import Starlette

from copilot.engine.mcp_server.contracts import Role, ToolName
from copilot.engine.mcp_server.errors import AuditUnreachableError, KeyFileError, PolicyFileError
from copilot.engine.mcp_server.tools import SERVER_INSTRUCTIONS
from copilot.mcp_app import create_mcp_app, main
from tests.unit.mcp_app.harness import WINDOW, Store, serve, settings_in

LOGS = {"service": "payments", "level": "WARN", **WINDOW}


async def _refuse() -> None:
    await anyio.lowlevel.checkpoint()
    raise ConnectionError("postgresql://copilot:hunter2@db/copilot")


async def test_each_role_gets_its_tools_and_every_call_is_recorded(tmp_path: Path) -> None:
    async with serve(tmp_path) as served:
        async with served.client(served.token()) as client:
            agent = {tool.name for tool in (await client.list_tools()).tools}
            assert client.instructions == SERVER_INSTRUCTIONS
        async with served.client(served.token(Role.EXTERNAL)) as client:
            external = {tool.name for tool in (await client.list_tools()).tools}
        answer = await served.ask("log_errors", LOGS)

    assert agent == {name.value for name in ToolName}
    assert agent - external == {"recent_deploys", "diff"}
    assert answer["status"] == "ok"
    ((call, result),) = served.store.log.entries()
    assert (call.tool, result is not None) == ("log_errors", True)


async def test_data_that_cannot_be_opened_is_unavailable(tmp_path: Path) -> None:
    async with serve(tmp_path) as served:
        answer = await served.ask("log_errors", LOGS, scope="snapshot:inc-20261201T100000Z-ffffff")

    assert answer == {"status": "unavailable", "untrusted": True, "truncated": False,
                      "reason": "source_unavailable"}  # fmt: skip


async def test_the_probes_need_no_token_and_say_only_up_or_down(tmp_path: Path) -> None:
    ready = [True]

    async def check() -> None:
        if not ready[0]:
            await _refuse()

    async with serve(tmp_path, Store(check)) as served, served.http() as http:
        assert (await http.get("/healthz")).json() == {"status": "ok"}
        assert (await http.get("/readyz")).json() == {"status": "ready"}
        ready[0] = False
        down = await http.get("/readyz")

    assert (down.status_code, down.json()) == (503, {"status": "unavailable"})


async def test_stopping_closes_the_audit_store(tmp_path: Path) -> None:
    async with serve(tmp_path) as served:
        assert not served.store.closed
    assert served.store.closed


async def test_it_does_not_start_without_a_database(tmp_path: Path) -> None:
    store = Store(_refuse)
    with pytest.raises(AuditUnreachableError) as caught:
        async with serve(tmp_path, store):
            pytest.fail("served without an audit log")
    assert "hunter2" not in str(caught.value)
    assert caught.value.__suppress_context__
    assert store.closed


async def test_the_served_process_records_in_postgres_and_fails_without_it(tmp_path: Path) -> None:
    # Port 9 of the loopback address has no listener.
    settings = settings_in(tmp_path, database_url="postgresql+asyncpg://u:p@127.0.0.1:9/none")
    app = create_mcp_app(settings)
    with anyio.fail_after(10), pytest.raises(AuditUnreachableError):
        async with app.router.lifespan_context(app):
            pytest.fail("served without an audit log")


@pytest.mark.parametrize(
    ("changes", "error"),
    [({"mcp_public_key_file": "no.pem"}, KeyFileError), ({"mcp_policy_file": "no.yaml"}, PolicyFileError)],
)
def test_it_is_not_built_without_a_key_and_a_policy(
    tmp_path: Path, changes: dict[str, str], error: type[Exception]
) -> None:
    broken = {name: tmp_path / value for name, value in changes.items()}
    with pytest.raises(error):
        create_mcp_app(settings_in(tmp_path, **broken), Store().as_store())


def test_the_command_exits_with_a_message_when_it_cannot_be_set_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_PUBLIC_KEY_FILE", str(tmp_path / "missing.pem"))
    monkeypatch.setattr("copilot.mcp_app.configure_logging", lambda *_: None)
    assert main() == 1


def test_ctrl_c_ends_the_command_without_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(server: uvicorn.Server) -> None:
        server.started = True
        raise KeyboardInterrupt  # uvicorn shuts down first and then repeats the signal

    monkeypatch.setattr("copilot.mcp_app.create_mcp_app", lambda _: Starlette())
    monkeypatch.setattr("copilot.mcp_app.configure_logging", lambda *_: None)
    monkeypatch.setattr(uvicorn.Server, "run", run)
    assert main() == 0
