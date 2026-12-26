from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_ci_tests_against_the_compose_postgres_image() -> None:
    compose = yaml.safe_load((REPO_ROOT / "infra" / "compose.yaml").read_text(encoding="utf-8"))
    workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))

    ci_image = workflow["jobs"]["backend"]["services"]["postgres"]["image"]

    assert ci_image == compose["services"]["postgres"]["image"]
