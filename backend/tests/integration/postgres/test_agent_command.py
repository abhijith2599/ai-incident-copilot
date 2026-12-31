"""`run`, `record` and `replay` one after the other, with the real database and a scripted model."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import text, update

from copilot.commands import parts
from copilot.commands.messages import SetupError
from copilot.commands.parts import ModelAccess
from copilot.commands.record import record_run
from copilot.commands.replay import replay_file
from copilot.commands.run import run_incident
from copilot.core.config import Settings
from copilot.core.db import create_database
from copilot.engine.agent.contracts import RunStatus
from copilot.engine.agent.store.models import Run
from copilot.engine.agent.tool_client import open_tools
from copilot.engine.llm_gateway.contracts import CallKey, ChatClient, ChatRequest, ChatResponse
from tests.integration.postgres.run_rows import read_run
from tests.unit.engine.agent.parts import INCIDENT, RECORDED, ScriptedChat
from tests.unit.engine.agent.test_run import asks_for_more, blames_payments
from tests.unit.mcp_app.harness import serve, settings_in

pytestmark = pytest.mark.integration
MODEL = "gemini-flash-lite-strong"


class NamedChat(ScriptedChat):
    """Answers in the name of a model of the real list."""

    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        return (await super().complete(key, request)).model_copy(update={"model": MODEL})


@asynccontextmanager
async def scripted(_: ModelAccess) -> AsyncIterator[ChatClient]:
    yield NamedChat(asks_for_more, blames_payments)


@asynccontextmanager
async def tool_server(directory: Path, snapshots: Path) -> AsyncIterator[None]:
    """The tool server of the command, in this process. It trusts the key in `directory`."""
    with pytest.MonkeyPatch.context() as patch:
        async with serve(directory, snapshot_dir=snapshots) as served:
            transport = httpx2.ASGITransport(app=served.app)
            patch.setattr(parts, "open_tools", partial(open_tools, transport=transport))
            yield


@pytest.fixture
def settings(migrated_database: str, tmp_path: Path) -> Settings:
    return settings_in(tmp_path, snapshot_dir=RECORDED, database_url=migrated_database)


async def test_a_run_is_stored_recorded_and_replayed(settings: Settings, tmp_path: Path) -> None:
    async with tool_server(tmp_path, RECORDED):
        run, report = await run_incident(settings, INCIDENT, pinned=True, open_chat=scripted)

    database = create_database(settings)
    stored = await read_run(database, run.run_id)
    await database.close()
    assert (stored.status, stored.report) == (RunStatus.DIAGNOSED, report)
    assert stored.models == (MODEL,)

    path = tmp_path / "recording.json"
    assert await record_run(settings, run.run_id, path) == 2
    replayed = await replay_file(settings, path)
    assert (replayed.differences, replayed.report) == ((), report)


async def stored_run(settings: Settings, directory: Path) -> UUID:
    async with tool_server(directory, RECORDED):
        run, _ = await run_incident(settings, INCIDENT, pinned=True, open_chat=scripted)
    return run.run_id


async def change_run(settings: Settings, run_id: UUID, **values: Any) -> None:
    database = create_database(settings)
    async with database.sessions.begin() as session:
        # Only the owner of the table can do this: an ended run stays ended.
        await session.execute(text("ALTER TABLE runs DISABLE TRIGGER runs_update"))
        await session.execute(update(Run).where(Run.id == run_id).values(**values))
        await session.execute(text("ALTER TABLE runs ENABLE ALWAYS TRIGGER runs_update"))
    await database.close()


async def test_a_run_on_live_data_cannot_be_recorded(settings: Settings, tmp_path: Path) -> None:
    run_id = await stored_run(settings, tmp_path)
    await change_run(settings, run_id, scope="live")

    with pytest.raises(SetupError, match="Only a run on a snapshot"):
        await record_run(settings, run_id, tmp_path / "recording.json")


async def test_only_a_run_that_can_be_repeated_is_written(settings: Settings, tmp_path: Path) -> None:
    run_id, path = await stored_run(settings, tmp_path), tmp_path / "recording.json"
    database = create_database(settings)
    report = (await read_run(database, run_id)).report
    await database.close()
    assert report is not None
    await change_run(settings, run_id, report=report.model_dump(mode="json") | {"next_check": "Sleep."})

    with pytest.raises(SetupError, match=r"Not written.*report\.next_check: recorded 'Sleep\.'"):
        await record_run(settings, run_id, path)
    assert not path.exists()


async def test_an_existing_file_is_replaced_only_on_request(settings: Settings, tmp_path: Path) -> None:
    run_id, path = await stored_run(settings, tmp_path), tmp_path / "recording.json"
    path.write_text("precious", encoding="utf-8")

    with pytest.raises(SetupError, match="--overwrite"):
        await record_run(settings, run_id, path)
    assert path.read_text(encoding="utf-8") == "precious"
    await record_run(settings, run_id, path, overwrite=True)
    assert path.read_text(encoding="utf-8").startswith("{")


async def test_a_missing_folder_is_named(settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(SetupError, match="There is no folder"):
        await record_run(settings, uuid4(), tmp_path / "none" / "recording.json")


async def test_a_run_that_does_not_exist_cannot_be_recorded(settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(SetupError, match="There is no run"):
        await record_run(settings, uuid4(), tmp_path / "recording.json")

    assert not (tmp_path / "recording.json").exists()


async def test_without_a_provider_key_nothing_is_stored(settings: Settings) -> None:
    with pytest.raises(SetupError, match="GEMINI_API_KEY or GROQ_API_KEY"):
        await run_incident(settings, INCIDENT, pinned=False)
    with pytest.raises(SetupError, match="Set GEMINI_API_KEY in"):
        await run_incident(settings, INCIDENT, pinned=True)


async def test_live_calls_can_be_switched_off(settings: Settings) -> None:
    changes: dict[str, Any] = {"allow_live_llm": False, "gemini_api_key": "x"}

    with pytest.raises(SetupError, match="switched off"):
        await run_incident(settings.model_copy(update=changes), INCIDENT, pinned=True)


async def test_a_database_without_our_tables_is_named(empty_database: str, tmp_path: Path) -> None:
    settings = settings_in(tmp_path, snapshot_dir=RECORDED, database_url=empty_database)

    with pytest.raises(SetupError, match="alembic upgrade head"):
        await run_incident(settings, INCIDENT, pinned=True, open_chat=scripted)


async def test_a_missing_server_is_named_without_the_password(tmp_path: Path) -> None:
    closed = "postgresql+asyncpg://copilot:hidden-word@127.0.0.1:1/copilot"
    settings = settings_in(tmp_path, snapshot_dir=RECORDED, database_url=closed)

    with pytest.raises(SetupError, match=r"127\.0\.0\.1:1 does not answer") as caught:
        await run_incident(settings, INCIDENT, pinned=True, open_chat=scripted)
    assert "hidden-word" not in str(caught.value)


async def test_a_missing_tool_server_is_named(migrated_database: str, tmp_path: Path) -> None:
    settings = settings_in(
        tmp_path, snapshot_dir=RECORDED, database_url=migrated_database, mcp_url="http://127.0.0.1:1/mcp"
    )

    with pytest.raises(SetupError, match=r"tool server at http://127\.0\.0\.1:1/mcp"):
        await run_incident(settings, INCIDENT, pinned=True, open_chat=scripted)


async def test_a_tool_server_without_the_snapshot_is_named(settings: Settings, tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    async with tool_server(tmp_path, tmp_path / "empty"):
        with pytest.raises(SetupError, match="may not have this snapshot"):
            await run_incident(settings, INCIDENT, pinned=True, open_chat=scripted)
