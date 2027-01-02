"""The mount check also keeps signing and provider keys out of the tool server."""

from pathlib import Path

import pytest

from scripts.check_no_ground_truth_mounts import find_ground_truth_mounts


def findings(tmp_path: Path, service: str, body: str) -> list[str]:
    compose = tmp_path / "infra" / "compose.yaml"
    compose.parent.mkdir(exist_ok=True)
    compose.write_text(f"services:\n  {service}:\n    {body}\n", encoding="utf-8")
    return find_ground_truth_mounts(compose, tmp_path)


@pytest.mark.parametrize(
    "source", ["../data/mcp-keys", "../data/mcp-keys/private.pem", "../data", "${X:-../data/mcp-keys}"]
)
def test_no_service_may_mount_the_private_key(tmp_path: Path, source: str) -> None:
    assert findings(tmp_path, "mcp", f'volumes: ["{source}:/keys:ro"]')


def test_the_folder_of_the_public_key_may_be_mounted(tmp_path: Path) -> None:
    body = 'volumes: ["${MCP_PUBLIC_KEY_DIR:-../data/mcp-keys/public}:/run/public:ro"]'
    assert findings(tmp_path, "mcp", body) == []


def test_only_the_worker_may_mount_the_private_key_and_nothing_beside_it(tmp_path: Path) -> None:
    def mount(source: str) -> str:
        return f"volumes: [{{type: bind, source: '{source}', target: /k}}]"

    key = "${MCP_KEY_DIR:-../data/mcp-keys}/private.pem"
    assert findings(tmp_path, "worker", mount(key)) == []
    assert findings(tmp_path, "api", mount(key))
    assert findings(tmp_path, "worker", mount("../data/mcp-keys"))
    assert findings(tmp_path, "worker", mount("../data/database-logins"))


@pytest.mark.parametrize("service", ["api", "mcp", "migrate"])
@pytest.mark.parametrize(
    "body",
    [
        "env_file: ../.env",
        "environment: {GROQ_API_KEY: x}",
        "environment: [GEMINI_API_KEY]",
        'environment: {OTHER: "${NVIDIA_API_KEY}"}',
        "environment: {MCP_PRIVATE_KEY_FILE: /k}",
        "environment: {LANGFUSE_SECRET_KEY: x}",
    ],
)
def test_only_the_worker_gets_keys(tmp_path: Path, service: str, body: str) -> None:
    assert any("may carry a key" in finding for finding in findings(tmp_path, service, body))


def test_other_services_may_have_an_env_file(tmp_path: Path) -> None:
    assert findings(tmp_path, "web", "env_file: ../.env") == []
