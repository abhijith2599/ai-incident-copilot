"""A run is recorded with a scripted model, written to a file and repeated from it."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from copilot.engine.agent.compression import compress
from copilot.engine.agent.contracts import Compressed, Diagnosis, RunReport, RunRequest
from copilot.engine.agent.prompts import diagnose as prompts
from copilot.engine.agent.run import run_agent
from copilot.engine.agent.store import InMemoryRunStore
from copilot.engine.llm_gateway.contracts import ChatClient
from copilot.engine.llm_gateway.structured import StructuredChat
from copilot.engine.recorder import (
    InMemoryRecordingStore,
    RecordingChat,
    ReplayChat,
    read_recording,
    write_recording,
)
from copilot.engine.recorder.contracts import Recording
from copilot.engine.recorder.errors import StaleRecordingError
from tests.unit.engine.agent.parts import ScriptedChat, deps, recorded_run, tools_for
from tests.unit.engine.agent.test_run import asks_for_more, blames_payments
from tests.unit.engine.recorder.registry import registry

ROOM = 40_000


async def run_with(chat: ChatClient, run: RunRequest, directory: Path) -> RunReport:
    async with tools_for(run, directory) as (tools, _):
        parts = deps(ScriptedChat(), tools, InMemoryRunStore(), max_evidence_chars=ROOM)
        return await run_agent(run, replace(parts, llm=StructuredChat(chat)))


@pytest.fixture
async def recording(tmp_path: Path) -> Recording:
    run, runs = await recorded_run(), InMemoryRunStore()
    calls = InMemoryRecordingStore(runs.has)
    chat = RecordingChat(ScriptedChat(asks_for_more, blames_payments), calls, registry())
    async with tools_for(run, tmp_path) as (tools, _):
        parts = deps(ScriptedChat(), tools, runs, max_evidence_chars=ROOM, compress=compress)
        report = await run_agent(run, replace(parts, llm=StructuredChat(chat)))
    path = tmp_path / "recording.json"
    write_recording(
        path,
        Recording(
            run=run.model_dump(mode="json"),
            report=report.model_dump(mode="json"),
            calls=tuple(await calls.load(run.run_id)),
        ),
    )
    return read_recording(path)


async def replayed(recording: Recording, directory: Path) -> tuple[RunReport, ReplayChat]:
    chat = ReplayChat(recording.calls, registry())
    return await run_with(chat, RunRequest.model_validate(recording.run), directory), chat


async def test_a_replay_gives_the_recorded_report(recording: Recording, tmp_path: Path) -> None:
    report, chat = await replayed(recording, tmp_path)

    assert report.model_dump(mode="json") == recording.report
    assert [call.key.seq for call in recording.calls] == [1, 3]
    chat.check_all_used()


async def test_a_broken_parser_fails_the_replay(
    recording: Recording, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse = Diagnosis.model_validate_json
    monkeypatch.setattr(Diagnosis, "model_validate_json", lambda text: parse(text[:-1]))

    report, chat = await replayed(recording, tmp_path)

    assert report.model_dump(mode="json") != recording.report
    with pytest.raises(StaleRecordingError, match="not asked for"):
        chat.check_all_used()


async def replay_fails(recording: Recording, directory: Path, match: str, **changes: Any) -> None:
    run = RunRequest.model_validate(recording.run)
    # Raised inside the block: the MCP client wraps what leaves it in an exception group.
    async with tools_for(run, directory) as (tools, _):
        parts = deps(ScriptedChat(), tools, InMemoryRunStore(), max_evidence_chars=ROOM, **changes)
        chat = ReplayChat(recording.calls, registry())
        with pytest.raises(StaleRecordingError, match=match):
            await run_agent(run, replace(parts, llm=StructuredChat(chat)))


async def test_a_changed_prompt_fails_the_replay(
    recording: Recording, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prompts, "SYSTEM", prompts.SYSTEM + " Be brief.")

    await replay_fails(recording, tmp_path, r"message 1 \(system\).*Be brief")


async def test_a_changed_renderer_fails_the_replay(recording: Recording, tmp_path: Path) -> None:
    def other(*args: Any) -> Compressed:
        result = compress(*args)
        return result.model_copy(update={"text": result.text.replace("END EVIDENCE", "END")})

    await replay_fails(recording, tmp_path, r"message 2 \(user\)", compress=other)


async def test_a_missing_call_fails_the_replay(recording: Recording, tmp_path: Path) -> None:
    shortened = recording.model_copy(update={"calls": recording.calls[:1]})

    await replay_fails(shortened, tmp_path, "no answer for diagnose call 3")
