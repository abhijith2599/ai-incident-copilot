"""Which address each service calls. A service wired past its proxy still works, but faults would miss it."""

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

INFRA = Path(__file__).resolve().parents[4] / "infra"
UPSTREAMS = [
    ("gateway", "ORDERS_URL", "http://orders-upstream:18102", "orders:8000"),
    ("gateway", "INVENTORY_URL", "http://inventory-upstream:18104", "inventory:8000"),
    ("orders", "PAYMENTS_URL", "http://payments-upstream:18103", "payments:8000"),
    ("payments", "INVENTORY_URL", "http://inventory-upstream:18204", "inventory:8000"),
    ("inventory", "REDIS_URL", "redis://redis-upstream:16379/0", "shoplite-redis:6379"),
]


def _services() -> dict[str, Any]:
    """The compose services as deployed with no overrides: `${NAME:-default}` becomes `default`."""
    text = (INFRA / "compose.yaml").read_text(encoding="utf-8")
    services: dict[str, Any] = yaml.safe_load(re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", text))["services"]
    return services


@pytest.mark.parametrize(("service", "variable", "url", "target"), UPSTREAMS)
def test_upstream_goes_through_its_proxy(service: str, variable: str, url: str, target: str) -> None:
    services = _services()
    assert services[service]["environment"][variable] == url
    address = urlsplit(url)
    assert address.hostname in services["toxiproxy"]["networks"]["default"]["aliases"]
    proxies = json.loads((INFRA / "toxiproxy" / "proxies.json").read_text(encoding="utf-8"))
    targets = {proxy["listen"]: proxy["upstream"] for proxy in proxies}
    assert targets[f"0.0.0.0:{address.port}"] == target


@pytest.mark.parametrize("service", ["gateway", "orders", "payments", "inventory"])
def test_service_environment_never_names_toxiproxy(service: str) -> None:
    assert "toxiproxy" not in json.dumps(_services()[service]["environment"]).lower()
