"""The exact text of the stored example answers. A changed answer or renderer shows here."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from copilot.engine.mcp_server.contracts import ToolName
from tests.unit.engine.agent.compression.samples import golden_answers, shown

BACKEND = Path(__file__).parents[5]
EXPECTED = Path(__file__).parent / "golden_text.txt"
PRINT_TEXT = (
    "from tests.unit.engine.agent.compression.samples import golden_answers, shown;"
    "result = shown(*golden_answers(), room=1500); print(result.text, result.dropped)"
)


def test_the_text_is_the_agreed_one() -> None:
    assert shown(*golden_answers()).text + "\n" == EXPECTED.read_text(encoding="utf-8")


def test_every_tool_has_an_example() -> None:
    assert {item.request.tool for item in golden_answers()} == set(ToolName)


def test_the_result_does_not_depend_on_the_hash_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(["src", "."]))
    results = []
    for seed in ("1", "2"):
        monkeypatch.setenv("PYTHONHASHSEED", seed)
        command = [sys.executable, "-c", PRINT_TEXT]
        done = subprocess.run(  # noqa: S603 - our own interpreter and code
            command, cwd=BACKEND, capture_output=True, text=True, check=True
        )
        results.append(done.stdout)

    assert results[0].startswith("BEGIN EVIDENCE")
    assert results[0] == results[1]


@pytest.mark.parametrize("tool", ["error_signatures", "service_graph", "recent_deploys", "diff"])
def test_a_renamed_field_does_not_go_unnoticed(tool: str) -> None:
    [item] = [item for item in golden_answers() if item.request.tool == tool]
    renamed = {
        "error_signatures": ("last_seen", "seen_last"),
        "service_graph": ("caller", "client"),
        "recent_deploys": ("deployed_at", "time"),
        "diff": ('"diff"', '"patch"'),
    }[tool]
    result = shown(item.model_copy(update={"text": item.text.replace(*renamed)}))

    assert "answer not readable" in result.text
    assert result.shown == ()
