"""The mount check also keeps signing and provider keys out of the tool server."""

from pathlib import Path

import pytest

from copilot.core.compose_files import load_compose
from scripts.check_no_ground_truth_mounts import REPO_ROOT, find_ground_truth_mounts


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
        return f"volumes: [{{type: bind, source: '{source}', target: /k, read_only: true}}]"

    key = "${MCP_KEY_DIR:-../data/mcp-keys}/private.pem"
    assert findings(tmp_path, "worker", mount(key)) == []
    assert findings(tmp_path, "api", mount(key))
    assert findings(tmp_path, "worker", mount("../data/mcp-keys"))
    assert findings(tmp_path, "worker", mount("../data/database-logins"))


@pytest.mark.parametrize(
    "volume",
    [
        "{type: bind, source: ../data/mcp-keys/private.pem, target: /k}",
        "{type: bind, source: ../data/mcp-keys/private.pem, target: /k, read_only: false}",
        "'../data/mcp-keys/private.pem:/k'",
        "'../data/mcp-keys/private.pem:/k:rw'",
    ],
)
def test_the_worker_may_not_change_the_private_key(tmp_path: Path, volume: str) -> None:
    (finding,) = findings(tmp_path, "worker", f"volumes: [{volume}]")
    assert "must be read-only" in finding


@pytest.mark.parametrize("service", ["api", "worker", "gateway", "web"])
@pytest.mark.parametrize("body", ["volumes: ['../.env:/app/.env:ro']", "env_file: ../.env"])
def test_the_file_with_the_provider_keys_goes_into_no_container(
    tmp_path: Path, service: str, body: str
) -> None:
    assert any("exposes .env" in finding for finding in findings(tmp_path, service, body))


@pytest.mark.parametrize("service", ["api", "mcp", "migrate", "gateway"])
@pytest.mark.parametrize(
    "body",
    [
        "environment: {GROQ_API_KEY: x}",
        "environment: [GEMINI_API_KEY]",
        'environment: {OTHER: "${NVIDIA_API_KEY}"}',
        "environment: {MCP_PRIVATE_KEY_FILE: /k}",
        "environment: {LANGFUSE_SECRET_KEY: x}",
        "command: ['sh', '-c', 'echo ${GEMINI_API_KEY}']",
        "build: {args: {TOKEN: '${GROQ_API_KEY}'}}",
    ],
)
def test_only_the_worker_gets_keys(tmp_path: Path, service: str, body: str) -> None:
    assert any("may carry a key" in finding for finding in findings(tmp_path, service, body))


def test_only_the_sealed_services_may_have_no_env_file_at_all(tmp_path: Path) -> None:
    assert findings(tmp_path, "web", "env_file: ./web.env") == []
    assert findings(tmp_path, "api", "env_file: ./web.env") == ["api:env_file (may carry a key)"]


def test_every_port_is_published_on_this_machine_alone() -> None:
    services = load_compose(REPO_ROOT / "infra" / "compose.yaml")["services"]
    ports = [str(port) for service in services.values() for port in service.get("ports", [])]
    assert ports
    assert [port for port in ports if not port.startswith("127.0.0.1:")] == []
