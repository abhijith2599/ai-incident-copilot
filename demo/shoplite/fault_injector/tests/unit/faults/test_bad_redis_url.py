import pytest

from fault_injector.faults.bad_redis_url import VARIATIONS, BadRedisUrl
from shop_control.constants import RESTORABLE_SETTINGS, Service
from tests.unit.conftest import World
from tests.unit.fakes import CONTAINER_START

BAD_URL = "redis://redis-upstream:16380/0"


def test_v1_sets_inventory_redis_url_and_recreates_inventory(world: World) -> None:
    result = BadRedisUrl().inject(world.ctx, 1)
    assert world.ctx.runtime_env.values() == {"SHOPLITE_INVENTORY_REDIS_URL": BAD_URL}
    assert world.compose.recreated == [Service.INVENTORY]
    assert result.root_cause_service == "inventory"


def test_started_at_is_the_start_of_the_replacement_container(world: World) -> None:
    assert BadRedisUrl().inject(world.ctx, 1).started_at == CONTAINER_START


@pytest.mark.parametrize("variation", VARIATIONS)
def test_expected_action_restores_the_setting(world: World, variation: int) -> None:
    result = BadRedisUrl().inject(world.ctx, variation)
    chosen = VARIATIONS[variation]
    assert result.expected_action == {
        "type": "restore_setting",
        "service": chosen.service.value,
        "setting": "REDIS_URL",
    }
    assert chosen.service in RESTORABLE_SETTINGS
    assert result.accepted_categories == ("configuration",)


def test_clear_restores_default_url_and_recreates(world: World) -> None:
    BadRedisUrl().inject(world.ctx, 1)
    BadRedisUrl().clear(world.ctx)
    assert world.ctx.runtime_env.values() == {}
    assert world.compose.recreated == [Service.INVENTORY, Service.INVENTORY]
    BadRedisUrl().clear(world.ctx)
    assert len(world.compose.recreated) == 2


def test_clear_finds_a_fault_injected_from_another_checkout(world: World) -> None:
    world.compose.live[Service.ORDERS] = {
        **world.compose.live[Service.ORDERS],
        "REDIS_URL": "redis://shoplite-redis-old:6379/0",
    }
    BadRedisUrl().clear(world.ctx)
    assert world.compose.recreated == [Service.ORDERS]
