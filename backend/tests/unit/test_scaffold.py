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


@pytest.mark.parametrize("rule", ["mcp.server.fastmcp", "evals/ground_truth"])
def test_agents_md_states_hard_rule(rule: str) -> None:
    agents_md = REPO_ROOT / "AGENTS.md"
    if not agents_md.exists():
        pytest.skip("AGENTS.md is not part of backend-only builds")
    assert rule in agents_md.read_text(encoding="utf-8")
