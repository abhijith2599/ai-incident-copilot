"""The committed recording of a real run replays, and a change of any part that it covers fails it.

CI runs the same replay in a container without a network. Here each part is broken on purpose, because a
replay that nothing can fail would prove nothing.
"""

from dataclasses import replace
from typing import Any

import pytest

from copilot.agent_cli import main
from copilot.engine.agent import call_plan
from copilot.engine.agent.compression import renderers
from copilot.engine.agent.contracts import Diagnosis
from copilot.engine.agent.prompts import diagnose as prompts
from copilot.engine.mcp_server.contracts import ToolName
from tests.unit.engine.agent.parts import INCIDENT, RECORDED

RECORDING = RECORDED.parents[1] / "recordings" / f"{INCIDENT}.json"


@pytest.fixture(autouse=True)
def committed_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SNAPSHOT_DIR", str(RECORDED))


def fails_with(said: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["replay", str(RECORDING)]) == 1
    assert said in " ".join(capsys.readouterr().err.split())


def test_the_committed_recording_replays(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["replay", str(RECORDING)]) == 0
    assert "SAME" in capsys.readouterr().err


def test_the_recording_keeps_its_line_endings() -> None:
    assert b"\r" not in RECORDING.read_bytes()


def test_a_broken_answer_parser_fails_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parse = Diagnosis.model_validate_json
    monkeypatch.setattr(Diagnosis, "model_validate_json", lambda text: parse(text[:-1]))

    fails_with("no answer for diagnose call 2", capsys)


def test_a_broken_renderer_fails_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    render = renderers._SINGLE[ToolName.RECENT_DEPLOYS]

    def other(*args: Any) -> Any:
        block = render(*args)
        return replace(block, title=f"{block.title} (changed)")

    monkeypatch.setitem(renderers._SINGLE, ToolName.RECENT_DEPLOYS, other)

    fails_with("The request of diagnose call 1 changed: message 2 (user)", capsys)


def test_a_changed_prompt_fails_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(prompts, "SYSTEM", prompts.SYSTEM + " Be brief.")

    fails_with("The request of diagnose call 1 changed: message 1 (system)", capsys)


def test_a_changed_call_plan_fails_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(call_plan, "BEFORE", call_plan.Minutes(-14, -5))

    fails_with("The request of diagnose call 1 changed: message 2 (user)", capsys)
