import json
from pathlib import Path

import pytest

from fault_injector.errors import InjectorError
from fault_injector.faults.toxiproxy_latency import VARIATIONS, ToxiproxyLatency
from shop_control.constants import MANAGED_ADDRESSES
from shop_control.paths import find_repo_root
from tests.unit.conftest import World
from tests.unit.fakes import NOW

ROOT = find_repo_root(Path(__file__).parent)


def test_v1_adds_latency_toxic_to_payments_to_inventory(world: World) -> None:
    result = ToxiproxyLatency().inject(world.ctx, 1)
    assert world.toxiproxy.toxics == {"payments_to_inventory": (800, 100)}
    assert result.expected_action == {"type": "reset_connection", "address": "inventory-upstream:18204"}
    assert result.accepted_categories == ("network",)
    assert result.started_at == NOW
    assert world.compose.recreated == []


@pytest.mark.parametrize("variation", VARIATIONS)
def test_ground_truth_root_cause_is_downstream_service(world: World, variation: int) -> None:
    result = ToxiproxyLatency().inject(world.ctx, variation)
    hop_end = str(result.params["proxy"]).split("_to_")[1]
    assert result.root_cause_service.removeprefix("shoplite-") == hop_end


@pytest.mark.parametrize("variation", VARIATIONS)
def test_the_named_address_is_the_one_behind_the_slowed_proxy(variation: int) -> None:
    chosen = VARIATIONS[variation]
    proxies = json.loads((ROOT / "infra/toxiproxy/proxies.json").read_text("utf-8"))
    listens = {proxy["name"]: proxy["listen"].rpartition(":")[2] for proxy in proxies}
    assert chosen.address.rpartition(":")[2] == listens[chosen.proxy]
    assert chosen.address in MANAGED_ADDRESSES


@pytest.mark.parametrize("variation", VARIATIONS)
def test_every_variation_lifts_a_gateway_route_above_the_latency_threshold(variation: int) -> None:
    """Every hop lies on a route, whose median grows by the latency: the jitter is spread evenly around it."""
    rules = (ROOT / "infra/prometheus/rules/gateway.rules.yml").read_text("utf-8")
    rule = rules.split("- alert: GatewayHighLatency")[1].split("for:")[0]
    threshold_ms = float(rule.rsplit(">", 1)[1]) * 1000
    chosen = VARIATIONS[variation]
    assert chosen.latency_ms > threshold_ms


def test_another_altered_proxy_is_an_error(world: World) -> None:
    world.toxiproxy.toxics["gateway_to_orders"] = (1, 0)
    with pytest.raises(InjectorError):
        ToxiproxyLatency().inject(world.ctx, 1)
