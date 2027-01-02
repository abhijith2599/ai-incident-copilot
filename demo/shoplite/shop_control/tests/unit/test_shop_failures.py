"""What a change leaves behind when a step of it fails."""

from collections.abc import Sequence

import pytest

from shop_control import compose
from shop_control.constants import REDIS_URL, Service
from shop_control.deploy_log import DeployLog, DeployRecord
from shop_control.errors import RefusedError, ShopError, UnknownStateError
from shop_control.shop import Shop
from tests.unit.fakes import FakeDocker


def _image(sha: str) -> str:
    return f"shoplite-payments:{sha[:12]}"


def _change(shop: Shop, name: str, old: str) -> None:
    if name == "rollback":
        shop.rollback(Service.PAYMENTS, old)
    elif name == "restore":
        shop.restore_setting(Service.ORDERS, REDIS_URL)
    else:
        shop.restart(Service.PAYMENTS)


@pytest.fixture
def ready(shop: Shop, docker: FakeDocker, commits: tuple[str, str]) -> str:
    """A shop in which all three changes would work; returns the release to go back to."""
    docker.images.add(_image(commits[0]))
    shop.control.runtime_env.set("SHOPLITE_ORDERS_REDIS_URL", "redis://wrong:1/0")
    shop.compose.recreate(Service.ORDERS, changing={REDIS_URL})
    docker.calls.clear()
    return commits[0]


@pytest.mark.parametrize(
    ("change", "step"),
    [("rollback", "images")]
    + [
        (change, step)
        for change in ("rollback", "restore", "restart")
        for step in ("ps", "inspect", "config")
    ],
)
def test_a_failure_before_up_refuses_and_keeps_the_settings_file(
    shop: Shop, docker: FakeDocker, ready: str, change: str, step: str
) -> None:
    before = shop.control.runtime_env.values()
    docker.failing = step
    with pytest.raises(RefusedError, match=f"docker {step} failed"):
        _change(shop, change, ready)
    assert shop.control.runtime_env.values() == before
    assert not docker.ups()


def test_output_that_cannot_be_read_refuses_too(
    shop: Shop, docker: FakeDocker, ready: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = shop.control.runtime_env.values()

    def garbled(args: Sequence[str], timeout_s: float = 0) -> str:
        return "not json {" if "config" in args else docker(args)

    monkeypatch.setattr(compose, "run_docker", garbled)
    with pytest.raises(RefusedError):
        _change(shop, "restore", ready)
    assert shop.control.runtime_env.values() == before


@pytest.mark.parametrize("step", ["up", "ps", "inspect"])
@pytest.mark.parametrize("change", ["rollback", "restore", "restart"])
def test_a_failure_from_up_on_is_an_unknown_state(
    shop: Shop, docker: FakeDocker, ready: str, change: str, step: str
) -> None:
    before = shop.control.runtime_env.values()
    docker.failing, docker.fails_after_up = step, step != "up"
    with pytest.raises(UnknownStateError):
        _change(shop, change, ready)
    assert docker.ups()
    # After a failed `up` Docker still answers and shows the old container.
    assert (shop.control.runtime_env.values() == before) == (change == "restart" or step == "up")


def test_a_release_that_started_and_is_not_healthy_is_in_the_history(
    shop: Shop, docker: FakeDocker, ready: str
) -> None:
    docker.is_unhealthy = True
    with pytest.raises(UnknownStateError, match="not healthy"):
        shop.rollback(Service.PAYMENTS, ready)
    state = shop.state(Service.PAYMENTS)
    assert state is not None
    assert (state.commit, state.deployed_commit) == (ready, ready)
    assert shop.control.runtime_env.values()["SHOPLITE_PAYMENTS_RELEASE_SHA"] == ready


def test_a_release_that_was_never_started_is_not_in_the_history(
    shop: Shop, docker: FakeDocker, ready: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker.is_unhealthy = True
    monkeypatch.setattr(compose.Container, "was_started", False)
    with pytest.raises(UnknownStateError):
        shop.rollback(Service.PAYMENTS, ready)
    assert shop.log.last_deploy(Service.PAYMENTS) is None


def test_a_deploy_tag_that_cannot_be_written_is_an_unknown_state(
    shop: Shop, ready: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_log: DeployLog, _record: DeployRecord) -> None:
        raise ShopError("disk full")

    monkeypatch.setattr(DeployLog, "tag_deploy", broken)
    with pytest.raises(UnknownStateError, match="disk full"):
        shop.rollback(Service.PAYMENTS, ready)
    assert shop.control.runtime_env.values()["SHOPLITE_PAYMENTS_RELEASE_SHA"] == ready
