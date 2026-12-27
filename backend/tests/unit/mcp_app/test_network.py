"""The observed shop shares no compose network with the tool server."""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
SHOP = ("gateway", "orders", "payments", "inventory", "shoplite-postgres", "shoplite-redis", "toxiproxy")
BACKENDS = ("prometheus", "loki", "jaeger", "alertmanager", "postgres")


def _networks() -> dict[str, set[str]]:
    compose = yaml.safe_load((REPO_ROOT / "infra" / "compose.yaml").read_text(encoding="utf-8"))
    return {
        name: set(service.get("networks") or ["default"]) for name, service in compose["services"].items()
    }


def test_27_the_shop_cannot_reach_the_tool_server() -> None:
    networks = _networks()

    for name in (*SHOP, "locust"):
        assert not networks[name] & networks["mcp"], name


def test_27_the_tool_server_reaches_its_backends_and_the_api_reaches_it() -> None:
    networks = _networks()

    for name in (*BACKENDS, "api"):
        assert networks[name] & networks["mcp"], name
    assert networks["migrate"] & networks["postgres"]
