"""The exact answer of every tool on the small incident. A changed file here is a changed contract."""

import json
from pathlib import Path

import pytest

from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from tests.unit.engine.mcp_server.tools.calling import ask

GOLDEN = Path(__file__).parent / "golden"


@pytest.mark.parametrize("tool", list(ToolName))
async def test_the_answer_is_the_agreed_one(provider: SnapshotProvider, tool: ToolName) -> None:
    expected = json.loads((GOLDEN / f"{tool.value}.json").read_text(encoding="utf-8"))
    assert await ask(provider, tool) == expected
