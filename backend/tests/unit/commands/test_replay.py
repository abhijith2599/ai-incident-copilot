"""`copilot replay` on a recording that a scripted model made here."""

import asyncio
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from copilot.agent_cli import main
from copilot.commands.replay import differences
from copilot.core.config import Settings, offline_settings
from copilot.engine.agent.prompts import diagnose as prompts
from copilot.engine.agent.run import run_agent
from copilot.engine.agent.store import InMemoryRunStore
from copilot.engine.llm_gateway.structured import StructuredChat
from copilot.engine.recorder import InMemoryRecordingStore, RecordingChat, read_recording, write_recording
from copilot.engine.recorder.contracts import Recording
from tests.unit.engine.agent.parts import RECORDED, ScriptedChat, deps, recorded_run, tools_for
from tests.unit.engine.agent.test_run import asks_for_more, blames_payments
from tests.unit.engine.recorder.registry import registry

REGISTRY = """
routes: {strong: [model-a]}
models:
  - {name: model-a, provider: groq, model_id: vendor/model-a, tier: strong, limits: {reset_tz: UTC},
     max_input_tokens_per_call: 30000, max_output_tokens: 4000, json_schema: true, tools: true}
"""


@pytest.fixture
async def recorded(tmp_path: Path) -> Path:
    run, runs = await recorded_run(), InMemoryRunStore()
    calls = InMemoryRecordingStore(runs.has)
    chat = RecordingChat(ScriptedChat(asks_for_more, blames_payments), calls, registry())
    async with tools_for(run, tmp_path) as (tools, _):
        report = await run_agent(run, deps(ScriptedChat(), tools, runs, llm=StructuredChat(chat)))
    path = tmp_path / "recording.json"
    dumped = {"run": run.model_dump(mode="json"), "report": report.model_dump(mode="json")}
    write_recording(path, Recording(**dumped, calls=tuple(await calls.load(run.run_id))))
    (tmp_path / "models.yaml").write_text(REGISTRY, encoding="utf-8")
    return path


@pytest.fixture
def bare_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Our snapshot and model list, and otherwise only things that must not be touched."""
    monkeypatch.setenv("SNAPSHOT_DIR", str(RECORDED))
    monkeypatch.setenv("MODELS_FILE", str(tmp_path / "models.yaml"))
    monkeypatch.setenv("GEMINI_API_KEY", "AQ.not-a-real-key-0123456789")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://nobody@127.0.0.1:1/none")
    for name in ("MCP_PRIVATE_KEY_FILE", "MCP_PUBLIC_KEY_FILE"):
        monkeypatch.setenv(name, str(tmp_path / "missing" / "key.pem"))


@pytest.fixture
def attempts(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Refuse everything that asyncio and blocking code use to reach anybody, this machine included.

    Every attempt is noted and fails the test at its end, whatever the code under test made of the error.
    """
    noted: list[str] = []

    def refuse(*_: Any, **__: Any) -> Any:
        noted.append("refused")
        raise ConnectionRefusedError("no network in this test")

    # Python's own pair of sockets for waking an event loop connects over the loopback on Windows.
    pair = socket.socketpair
    connect = socket.socket.connect

    def make_pair(*args: Any, **options: Any) -> tuple[socket.socket, socket.socket]:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(socket.socket, "connect", connect)
            return pair(*args, **options)

    monkeypatch.setattr(socket, "socketpair", make_pair)
    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refuse)
    for name in ("getaddrinfo", "gethostbyname", "create_connection"):
        monkeypatch.setattr(socket, name, refuse)
    for loop in {asyncio.BaseEventLoop, type(asyncio.new_event_loop())}:
        for name in ("create_connection", "create_datagram_endpoint", "sock_connect", "getaddrinfo"):
            monkeypatch.setattr(loop, name, refuse)
    yield noted
    assert noted == []


pytestmark = pytest.mark.usefixtures("bare_machine", "attempts")


@pytest.mark.parametrize("url", ["http://127.0.0.1:9", "http://192.0.2.1", "http://example.invalid"])
def test_the_guard_notices_every_connection(url: str, attempts: list[str]) -> None:
    async def ask() -> None:
        async with httpx.AsyncClient(trust_env=False) as client:
            await client.get(url)

    with pytest.raises(httpx.ConnectError):
        asyncio.run(ask())
    seen = len(attempts)
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", 9))

    assert 0 < seen < len(attempts)
    attempts.clear()


def test_the_env_file_is_not_read(recorded: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = tmp_path / "marker.env"
    marker.write_text("MCP_POLICY_FILE=/marker/policy.yaml\n", encoding="utf-8")
    monkeypatch.setitem(Settings.model_config, "env_file", marker)

    assert Settings().mcp_policy_file == Path("/marker/policy.yaml")  # whoever reads the file notices
    assert main(["replay", str(recorded)]) == 0


def test_the_same_report_exits_with_zero(recorded: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["replay", str(recorded)]) == 0

    printed = capsys.readouterr()
    assert "SAME" in printed.err
    assert "used: 2 of 2" in printed.err
    assert printed.out.startswith("DIAGNOSED")


def test_the_options_of_a_recording_are_shown_offline(
    recorded: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["options", str(recorded)]) == 0

    said = " ".join(capsys.readouterr().out.split())
    assert "* rollback_service service=payments from_commit=6a60ab9e3ee2ce0edb237bd0f6d1ba1cb7abbe08" in said
    assert "- restart_service service=payments" in said
    assert said.endswith("- no_action")


def rewrite(path: Path, **changes: Any) -> None:
    write_recording(path, read_recording(path).model_copy(update=changes))


def test_another_report_shows_every_difference(recorded: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = read_recording(recorded).report
    rewrite(recorded, report=report | {"next_check": "Sleep.", "unavailable": []})

    assert main(["replay", str(recorded)]) == 1
    said = " ".join(capsys.readouterr().err.split())
    assert "DIFFERENT" in said
    assert "report.next_check: recorded 'Sleep.', now " in said
    assert "report.unavailable[1]: recorded '(nothing)', now " in said


def test_a_changed_prompt_shows_the_line(
    recorded: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(prompts, "SYSTEM", prompts.SYSTEM + " Be brief.")

    assert main(["replay", str(recorded)]) == 1
    assert "Be brief" in capsys.readouterr().err


def test_an_unused_answer_fails(recorded: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls = read_recording(recorded).calls
    extra = calls[1].model_copy(update={"key": calls[1].key.model_copy(update={"seq": 4})})
    rewrite(recorded, calls=(*calls, extra))

    assert main(["replay", str(recorded)]) == 1
    assert "not asked for" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("scope", "said"),
    [("live", "Only a run on a snapshot"), ("snapshot:inc-20260101T000000Z-000000", "There is no snapshot")],
)
def test_only_a_snapshot_that_is_there_can_be_replayed(
    recorded: Path, scope: str, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rewrite(recorded, run=read_recording(recorded).run | {"scope": scope})

    assert main(["replay", str(recorded)]) == 1
    assert said in capsys.readouterr().err


def test_offline_settings_hold_no_key() -> None:
    settings = offline_settings()

    assert settings.gemini_api_key is None
    assert not settings.allow_live_llm


def test_values_of_another_type_differ() -> None:
    assert list(differences({"a": 1, "b": [None]}, {"a": True, "b": []})) == [
        "report.a: recorded 1, now True",
        "report.b[1]: recorded None, now '(nothing)'",
    ]
