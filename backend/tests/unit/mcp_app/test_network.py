"""Compose networks: the observed shop shares none with the tool server or the database of the audit log.

Defence in depth, not isolation: Docker Desktop lets a container reach ports published on the host's loopback.
The tool server's defences are the token and the limits on its connections.
"""

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
SHOP = ("gateway", "orders", "payments", "inventory", "shoplite-postgres", "shoplite-redis", "toxiproxy")
BACKENDS = ("prometheus", "loki", "jaeger", "alertmanager", "postgres")


def _networks() -> dict[str, set[str]]:
    compose = yaml.safe_load((REPO_ROOT / "infra" / "compose.yaml").read_text(encoding="utf-8"))
    return {
        name: set(service.get("networks") or ["default"]) for name, service in compose["services"].items()
    }


@pytest.mark.parametrize("protected", ["mcp", "postgres", "api", "worker"])
def test_27_the_shop_shares_no_network_with(protected: str) -> None:
    networks = _networks()

    for name in (*SHOP, "locust"):
        assert not networks[name] & networks[protected], name


def test_27_the_tool_server_reaches_its_backends_and_the_others_reach_it() -> None:
    networks = _networks()

    for name in (*BACKENDS, "api", "worker"):
        assert networks[name] & networks["mcp"], name
    assert networks["migrate"] & networks["postgres"]
    assert networks["api"] & networks["postgres"]
