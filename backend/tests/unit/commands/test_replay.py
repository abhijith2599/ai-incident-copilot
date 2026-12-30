"""`copilot replay` on a recording that a scripted model made here."""

import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from copilot.agent_cli import main
from copilot.commands.replay import differences
from copilot.core.config import offline_settings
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
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    connect: Callable[..., Any] = socket.socket.connect

    def refuse(self: socket.socket, address: Any) -> None:
        # The event loop of Windows connects a pair of sockets to itself.
        if isinstance(address, tuple) and address[1] in (1, 5433, 8100):
            raise AssertionError(f"connected to {address}")
        connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", refuse)


pytestmark = pytest.mark.usefixtures("bare_machine", "no_network")


def test_the_same_report_exits_with_zero(recorded: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["replay", str(recorded)]) == 0

    printed = capsys.readouterr()
    assert "SAME" in printed.err
    assert "used: 2 of 2" in printed.err
    assert printed.out.startswith("DIAGNOSED")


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
