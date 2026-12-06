import importlib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGES = [
    "copilot",
    "copilot.core",
    "copilot.common",
    "copilot.features",
    "copilot.worker",
    "copilot.engine",
    "copilot.engine.agent",
    "copilot.engine.llm_gateway",
    "copilot.engine.mcp_server",
    "copilot.engine.telemetry",
    "copilot.engine.retrieval",
    "copilot.engine.recorder",
    "copilot.engine.actions",
]


@pytest.mark.parametrize("package", PACKAGES)
def test_package_imports(package: str) -> None:
    importlib.import_module(package)


@pytest.mark.parametrize("rule", ["mcp.server.fastmcp", "evals/ground_truth", "D:\\code"])
def test_agents_md_states_hard_rule(rule: str) -> None:
    assert rule in (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
