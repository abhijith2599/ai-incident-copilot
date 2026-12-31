"""`copilot replay`: repeat a recorded run and compare the report.

Everything runs in this process: the real tool server on the snapshot, the real graph, parser and renderers.
Only the model's answers come from the file. No key, no key file, no database and no network is used.
"""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path

import anyio
import httpx2
from pydantic import JsonValue, ValidationError

from copilot.commands.messages import CommandMessages, SetupError
from copilot.commands.parts import agent_services
from copilot.core.config import Settings
from copilot.core.errors import AppError
from copilot.engine.agent.compression import compress
from copilot.engine.agent.contracts import AgentDeps, Evidence, RunReport, RunRequest
from copilot.engine.agent.run import run_agent
from copilot.engine.agent.store import InMemoryRunStore
from copilot.engine.agent.tool_client import McpEvidenceTools, open_tools
from copilot.engine.llm_gateway.registry import load_registry
from copilot.engine.llm_gateway.structured import StructuredChat
from copilot.engine.mcp_server.audit import InMemoryAuditLog
from copilot.engine.mcp_server.contracts import LIVE_SCOPE
from copilot.engine.recorder import ReplayChat, read_recording
from copilot.engine.recorder.contracts import Recording
from copilot.engine.recorder.errors import invalid_recording
from copilot.mcp_app import MCP_PATH, MCP_PORT, AuditStore, create_mcp_app
from copilot.run_token import RunTokenSource


@dataclass(frozen=True, slots=True)
class Replayed:
    """The outcome of a replay that reached a report."""

    report: RunReport
    calls: int
    differences: tuple[str, ...]  # empty when the report is the recorded one
    evidence: tuple[Evidence, ...]


async def replay_file(settings: Settings, path: Path) -> Replayed:
    """Repeat the run in `path`. `settings` should be `offline_settings()`.

    Raises:
        SetupError: The recording is of a live run, or its snapshot is not there.
        StaleRecordingError: The file is damaged, or the agent now asks something else than was recorded.
        AppError: The run stopped before a report.
    """
    return await replay_recording(settings, read_recording(path))


async def replay_recording(settings: Settings, recording: Recording) -> Replayed:
    """Repeat a recorded run. Raises like `replay_file`."""
    try:
        run = RunRequest.model_validate(recording.run)
    except ValidationError as error:
        raise invalid_recording(error) from None
    _check_scope(settings, run)
    chat = ReplayChat(recording.calls, load_registry(settings.models_file))
    store = InMemoryRunStore()
    async with _tools_in_process(settings, run) as tools:
        deps = AgentDeps(
            llm=StructuredChat(chat),
            tools=tools,
            compress=compress,
            store=store,
            route=recording.calls[0].request.route,
            services=agent_services(settings),
        )
        outcome = await _outcome(run, deps)
    if isinstance(outcome, AppError):
        raise outcome
    chat.check_all_used()
    found = tuple(differences(recording.report, outcome.model_dump(mode="json")))
    evidence = tuple(store.get(run.run_id).evidence)
    return Replayed(report=outcome, calls=len(recording.calls), differences=found, evidence=evidence)


async def _outcome(run: RunRequest, deps: AgentDeps) -> RunReport | AppError:
    """Returned, not raised: the task group of the tool server would wrap it in an exception group."""
    try:
        return await run_agent(run, deps)
    except AppError as error:
        return error


def differences(recorded: JsonValue, now: JsonValue, place: str = "report") -> Iterator[str]:
    """Every value that is not the same, one line each, with its place."""
    if isinstance(recorded, dict) and isinstance(now, dict):
        for name in sorted({*recorded, *now}):
            yield from _between(recorded, now, name, f"{place}.{name}")
    elif isinstance(recorded, list) and isinstance(now, list):
        for number, (old, new) in enumerate(zip_longest(recorded, now, fillvalue=_ABSENT), start=1):
            yield from differences(old, new, f"{place}[{number}]")
    elif recorded != now or type(recorded) is not type(now):
        yield f"{place}: recorded {recorded!r}, now {now!r}"


_ABSENT = "(nothing)"


def _between(old: dict[str, JsonValue], new: dict[str, JsonValue], name: str, place: str) -> Iterator[str]:
    yield from differences(old.get(name, _ABSENT), new.get(name, _ABSENT), place)


def _check_scope(settings: Settings, run: RunRequest) -> None:
    if run.scope == LIVE_SCOPE:
        raise SetupError(CommandMessages.LIVE_RUN)
    incident = run.scope.partition(":")[2]
    if not (settings.snapshot_dir / incident).is_dir():
        text = CommandMessages.NO_SNAPSHOT.format(incident=incident, folder=settings.snapshot_dir)
        raise SetupError(text)


@asynccontextmanager
async def _tools_in_process(settings: Settings, run: RunRequest) -> AsyncIterator[McpEvidenceTools]:
    """The tool server without a socket. It accepts only the key that was made for this replay."""
    tokens = RunTokenSource.throwaway(run.run_id, run.scope)
    audit = AuditStore(InMemoryAuditLog(), _nothing, _nothing)
    app = create_mcp_app(settings, audit, key=tokens.public_key)
    # The server checks the host name although nothing connects to it.
    url = f"http://127.0.0.1:{MCP_PORT}{MCP_PATH}"
    async with (
        app.router.lifespan_context(app),
        open_tools(url, tokens, transport=httpx2.ASGITransport(app=app)) as tools,
    ):
        yield tools


async def _nothing() -> None:
    await anyio.lowlevel.checkpoint()
