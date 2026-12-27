from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_ci_tests_against_the_compose_postgres_image() -> None:
    compose = yaml.safe_load((REPO_ROOT / "infra" / "compose.yaml").read_text(encoding="utf-8"))
    workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))

    ci_image = workflow["jobs"]["backend"]["services"]["postgres"]["image"]

    assert ci_image == compose["services"]["postgres"]["image"]


def test_every_integration_test_is_marked_so_that_plain_pytest_leaves_it_out() -> None:
    unmarked = [
        path.name
        for path in (REPO_ROOT / "backend" / "tests" / "integration").rglob("test_*.py")
        if "mark.integration" not in path.read_text(encoding="utf-8")
    ]

    assert unmarked == []


def test_ci_starts_the_tool_server_and_tests_its_container() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    commands = "\n".join(step.get("run", "") for step in workflow["jobs"]["mcp-container"]["steps"])

    assert "scripts/mint_token.py" in commands
    assert "up --wait mcp" in commands
    assert "tests/integration/test_mcp_container.py" in commands
