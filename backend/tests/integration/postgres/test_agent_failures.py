"""What a user is told when the database, the disk, the process or a clock fails during a run."""

import errno
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func
from sqlalchemy.engine import make_url

from copilot.commands import parts
from copilot.commands.messages import SetupError
from copilot.commands.parts import ModelAccess
from copilot.commands.record import record_run
from copilot.commands.run import run_incident
from copilot.core.config import Settings
from copilot.core.db import create_database
from copilot.core.errors import DatabaseLostError
from copilot.engine.agent.contracts import MAX_RUN_SECONDS, RunStatus, RunStop
from copilot.engine.agent.errors import RunNotStoredError
from copilot.engine.agent.store import PostgresRunStore, StoredRun
from copilot.engine.llm_gateway.contracts import ChatClient, ChatRequest
from copilot.engine.mcp_server.auth import minting
from tests.integration.postgres.run_rows import read_run
from tests.integration.postgres.tcp_proxy import FreezingProxy
from tests.integration.postgres.test_agent_command import (
    NamedChat,
    change_run,
    scripted,
    settings,
    stored_run,
    tool_server,
)
from tests.unit.engine.agent.parts import INCIDENT, RECORDED, ROUTE, Script, run_request
from tests.unit.engine.agent.test_run import asks_for_more, blames_payments

__all__ = ["settings"]  # a fixture
pytestmark = pytest.mark.integration


def answers(*scripts: Script) -> parts.OpenChat:
    @asynccontextmanager
    async def chat(_: ModelAccess) -> AsyncIterator[ChatClient]:
        yield NamedChat(*scripts)

    return chat


@asynccontextmanager
async def freezing(settings: Settings, patch: pytest.MonkeyPatch) -> AsyncIterator[tuple[Settings, Any]]:
    """The settings through a proxy, and what makes a script freeze the database before it answers."""
    patch.setattr(parts, "_DATABASE_SECONDS", 1.0)
    url = make_url(str(settings.database_url))
    async with FreezingProxy(url.host or "127.0.0.1", url.port or 5432) as proxy:
        through = url.set(host="127.0.0.1", port=proxy.port).render_as_string(hide_password=False)

        def freezes(script: Script) -> Script:
            def answer(request: ChatRequest) -> Any:
                proxy.freeze()
                return script(request)

            return answer

        yield settings.model_copy(update={"database_url": through}), freezes


async def test_a_diagnosis_survives_a_database_that_freezes(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with freezing(settings, monkeypatch) as (frozen, freezes), tool_server(tmp_path, RECORDED):
        chat = answers(asks_for_more, freezes(blames_payments))
        with pytest.raises(RunNotStoredError) as caught:
            await run_incident(frozen, INCIDENT, pinned=False, open_chat=chat)

    assert caught.value.report.status is RunStatus.DIAGNOSED
    assert caught.value.report.second_round_problem == "database_lost"


@pytest.mark.parametrize("pinned", [True, False])
async def test_a_database_that_freezes_before_a_diagnosis_is_named(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    async with freezing(settings, monkeypatch) as (frozen, freezes), tool_server(tmp_path, RECORDED):
        with pytest.raises(DatabaseLostError, match="The database stopped answering"):
            chat = answers(freezes(blames_payments))
            await run_incident(frozen, INCIDENT, pinned=pinned, open_chat=chat)


async def running_run(settings: Settings, age: timedelta) -> UUID:
    request, database = run_request(), create_database(settings)
    await PostgresRunStore(database.sessions).start(request, ROUTE)
    await database.close()
    await change_run(settings, request.run_id, created_at=func.clock_timestamp() - age)
    return request.run_id


async def read(settings: Settings, run_id: UUID) -> StoredRun:
    database = create_database(settings)
    stored = await read_run(database, run_id)
    await database.close()
    return stored


async def test_the_next_run_ends_the_ones_that_were_killed(settings: Settings, tmp_path: Path) -> None:
    killed = await running_run(settings, timedelta(seconds=MAX_RUN_SECONDS, minutes=6))
    slow = await running_run(settings, timedelta(seconds=MAX_RUN_SECONDS, minutes=1))
    finished = await stored_run(settings, tmp_path)
    await change_run(settings, finished, created_at=func.clock_timestamp() - timedelta(days=1))

    async with tool_server(tmp_path, RECORDED):
        await run_incident(settings, INCIDENT, pinned=True, open_chat=scripted)

    stored = await read(settings, killed)
    assert (stored.status, stored.stop) == (RunStatus.DEFERRED, RunStop(code="abandoned"))
    assert (await read(settings, slow)).status is RunStatus.RUNNING
    assert (await read(settings, finished)).status is RunStatus.DIAGNOSED


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({}, "Its status is running."),
        (
            {"status": "deferred", "stop_code": "day_limit", "finished_at": func.clock_timestamp()},
            r"Its status is deferred \(day_limit\)\.",
        ),
    ],
)
async def test_the_status_of_a_run_that_cannot_be_recorded_is_named(
    settings: Settings, tmp_path: Path, changes: dict[str, Any], said: str
) -> None:
    run_id = await running_run(settings, timedelta())
    await change_run(settings, run_id, **{"scope": "live", **changes})

    with pytest.raises(SetupError, match=said):
        await record_run(settings, run_id, tmp_path / "recording.json")


async def test_a_full_disk_is_named_and_keeps_the_old_file(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    run_id, path = await stored_run(settings, tmp_path), tmp_path / "recording.json"
    path.write_text("precious", encoding="utf-8")
    monkeypatch.setattr(os, "fsync", full)

    with pytest.raises(SetupError, match=r"cannot be written \(No space left on device\)"):
        await record_run(settings, run_id, path, overwrite=True)

    assert path.read_text(encoding="utf-8") == "precious"


async def test_a_clock_that_is_off_is_mentioned(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Ahead(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Any:
            return datetime.now(tz) + timedelta(seconds=30)

    async with tool_server(tmp_path, RECORDED):
        monkeypatch.setattr(minting, "datetime", Ahead)
        with pytest.raises(SetupError, match="the clock of this computer"):
            await run_incident(settings, INCIDENT, pinned=True, open_chat=answers(blames_payments))
