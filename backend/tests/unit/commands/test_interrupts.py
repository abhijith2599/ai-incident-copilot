"""Ctrl+C, pressed as often as an impatient person does."""

import asyncio
import signal
from typing import Any
from uuid import UUID

import pytest

from copilot import agent_cli
from copilot.agent_cli import main
from copilot.commands.interrupts import run_until_done
from copilot.engine.agent.contracts import RunReport, RunRequest, RunStatus
from copilot.engine.agent.run import run_agent
from copilot.engine.agent.store import InMemoryRunStore
from tests.unit.engine.agent.parts import INCIDENT, QuietTools, deps, run_request
from tests.unit.engine.agent.test_run_endings import NeverAnswers


class SlowStore(InMemoryRunStore):
    """Its write takes a moment, in which Ctrl+C is pressed again."""

    async def finish(self, run_id: UUID, status: RunStatus, **rest: Any) -> None:
        for _ in range(2):
            signal.raise_signal(signal.SIGINT)
            await asyncio.sleep(0.05)
        await super().finish(run_id, status, **rest)


def test_a_run_is_stored_although_ctrl_c_is_pressed_three_times(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, request = SlowStore(), run_request()

    async def run(*_: Any, **__: Any) -> tuple[RunRequest, RunReport]:
        chat = NeverAnswers()
        asyncio.get_running_loop().call_later(0.2, signal.raise_signal, signal.SIGINT)
        return request, await run_agent(request, deps(chat, QuietTools(), store))

    monkeypatch.setattr(agent_cli, "run_incident", run)

    assert main(["run", "--snapshot", INCIDENT]) == 130
    assert store.get(request.run_id).status is RunStatus.DEFERRED
    assert "its end is stored" in capsys.readouterr().err


def test_an_interrupted_replay_claims_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def replay(*_: Any) -> None:
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(5)

    monkeypatch.setattr(agent_cli, "replay_file", replay)

    assert main(["replay", "x.json"]) == 130
    assert capsys.readouterr().err.split() == ["Interrupted."]


def test_ctrl_c_works_as_before_afterwards() -> None:
    before = signal.getsignal(signal.SIGINT)

    async def nothing() -> int:
        return 7

    assert run_until_done(nothing()) == 7
    assert signal.getsignal(signal.SIGINT) is before
