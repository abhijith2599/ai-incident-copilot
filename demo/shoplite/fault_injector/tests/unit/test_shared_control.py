"""The injector beside the action executor, which acts on the same shop through `shop_control`."""

from typing import cast

from fault_injector.cli import main
from shop_control.compose import ComposeRunner
from shop_control.constants import TOKEN_VARIABLE, Service
from shop_control.proxy import ProxyClient
from shop_control.shop import Shop
from tests.unit.conftest import World

LATENCY = ["inject", "toxiproxy_latency", "--variation", "1"]


def _executor(world: World) -> Shop:
    control = world.workspace.control
    compose = cast(ComposeRunner, world.compose)
    return Shop(control, compose, world.ctx.deployer.repo, ProxyClient(), world.ctx.now)


def test_one_of_injector_and_executor_waits_for_the_other(shop: World) -> None:
    with _executor(shop).lock():
        assert main(LATENCY) == 2
    assert shop.toxiproxy.toxics == {}


def test_clear_and_restore_work_after_the_executor_rolled_back(shop: World) -> None:
    before = shop.ctx.deployer.current(Service.PAYMENTS).sha
    assert main(["inject", "bad_deploy", "--variation", "1"]) == 0
    with _executor(shop).lock():
        _executor(shop).rollback(Service.PAYMENTS, before)
    assert shop.compose.live[Service.PAYMENTS]["SHOPLITE_RELEASE_SHA"] == before
    assert main(["clear"]) == 0
    assert shop.ctx.breaking.active() == {}
    assert shop.ctx.deployer.current(Service.PAYMENTS).sha == before
    assert shop.compose.live[Service.PAYMENTS]["SHOPLITE_RELEASE_SHA"] == before
    assert main(LATENCY) == 0


def test_no_release_ships_the_breaking_change_again_after_a_rollback(shop: World) -> None:
    before = shop.ctx.deployer.current(Service.PAYMENTS).sha
    assert main(["inject", "bad_deploy", "--variation", "1"]) == 0
    with _executor(shop).lock():
        _executor(shop).rollback(Service.PAYMENTS, before)
    assert main(["release", "payments"]) == 1
    assert shop.ctx.deployer.current(Service.PAYMENTS).sha == before
    assert main(["release", "orders"]) == 0
    assert main(["clear"]) == 0
    assert main(["release", "payments"]) == 0


def test_an_incident_injected_before_the_control_folder_existed_can_be_cleared(shop: World) -> None:
    assert main(["inject", "bad_redis_url", "--variation", "1"]) == 0
    control = shop.workspace.control
    control.runtime_env.path.replace(control.legacy / "demo.env")
    control.lock_file.unlink()
    assert main(["clear"]) == 0
    assert shop.stack.readiness_problems() == []
    assert not (control.legacy / "demo.env").exists()
    assert "REDIS_URL" not in control.runtime_env.path.read_text("utf-8")


def test_setup_makes_a_token_and_hands_it_to_the_running_toxiproxy(shop: World) -> None:
    shop.workspace.control.runtime_env.unset(TOKEN_VARIABLE)
    shop.compose.events.clear()
    assert main(["setup"]) == 0
    assert shop.compose.events == ["apply proxy token"]
    assert TOKEN_VARIABLE in shop.workspace.control.runtime_env.values()
