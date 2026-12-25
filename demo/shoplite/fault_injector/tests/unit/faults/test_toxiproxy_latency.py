import pytest

from fault_injector.errors import InjectorError
from fault_injector.faults.toxiproxy_latency import VARIATIONS, ToxiproxyLatency
from tests.unit.conftest import World
from tests.unit.fakes import NOW


def test_v1_adds_latency_toxic_to_payments_to_inventory(world: World) -> None:
    result = ToxiproxyLatency().inject(world.ctx, 1)
    assert world.toxiproxy.toxics == {"payments_to_inventory": (800, 100)}
    assert result.expected_action == {"type": "toxiproxy_disable", "proxy": "payments_to_inventory"}
    assert result.started_at == NOW
    assert world.compose.recreated == []


@pytest.mark.parametrize("variation", VARIATIONS)
def test_ground_truth_root_cause_is_downstream_service(world: World, variation: int) -> None:
    result = ToxiproxyLatency().inject(world.ctx, variation)
    hop_end = str(result.params["proxy"]).split("_to_")[1]
    assert result.root_cause_service.removeprefix("shoplite-") == hop_end


def test_another_altered_proxy_is_an_error(world: World) -> None:
    world.toxiproxy.toxics["gateway_to_orders"] = (1, 0)
    with pytest.raises(InjectorError):
        ToxiproxyLatency().inject(world.ctx, 1)
