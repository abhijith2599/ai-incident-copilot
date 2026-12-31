"""How actions become calls of the shop library, and what is said when it fails."""

import io
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
import respx
from shop_control.constants import TOXIPROXY_URL, Service
from shop_control.errors import RefusedError, ShopError, UnknownStateError
from shop_control.proxy import ProxyClient
from shop_control.shop import ServiceState, Shop
from shop_control.workspace import ControlDir
from structlog.testing import capture_logs

from copilot.core.logging import configure_logging
from copilot.engine.actions import ActionFailedError, ActionImpossibleError, ActionType, ShopState
from copilot.executor.errors import AlreadyRunningError, ShopBusyError, ShopNotReadyError
from copilot.executor.settings import ExecutorSettings
from copilot.executor.shop import DockerShop
from tests.unit.engine.actions.parts import AS_OF, BAD, GOOD, action
from tests.unit.executor.fakes import IMAGE

DEFAULT = "redis://good:6379/0"
ADDRESS = "payments-upstream:18103"
KINDS = [kind for kind in ActionType if kind is not ActionType.NO_ACTION]
INSIDE = "toxiproxy said: orders_to_payments"


class Library:
    """A `Shop` that writes down what it is asked to change."""

    def __init__(self, folder: Path) -> None:
        self.control = ControlDir(folder / "control", folder / "runtime")
        self.lock = self.control.lock
        self.commits, self.images = {GOOD}, {f"shoplite-payments:{GOOD[:12]}"}
        self.log = SimpleNamespace(exists=lambda: True, has_commit=lambda sha: sha in self.commits)
        self.compose = SimpleNamespace(has_image=lambda image: image in self.images)
        self.running: ServiceState | None = ServiceState(
            commit=BAD,
            deployed_commit=BAD,
            started_at=AS_OF,
            is_running=True,
            image="",
            image_id=IMAGE,
            changed_settings=frozenset({"REDIS_URL"}),
        )
        self.fails: Exception | None = None
        self.changes: list[tuple[Any, ...]] = []

    def state(self, _: Service) -> ServiceState | None:
        return self.running

    def known_good(self, _: Service, setting: str) -> str:
        if setting != "REDIS_URL":
            raise RefusedError(INSIDE)
        return DEFAULT

    def connection_altered(self, address: str) -> bool:
        if self.fails:
            raise self.fails
        return address == ADDRESS

    def _change(self, *what: Any) -> None:
        self.changes.append(what)
        if self.fails:
            raise self.fails

    def rollback(self, *what: Any) -> None:
        self._change("rollback", *what)

    def restore_setting(self, *what: Any) -> None:
        self._change("restore", *what)

    def restart(self, *what: Any) -> None:
        self._change("restart", *what)

    def reset_connection(self, *what: Any) -> None:
        self._change("reset", *what)


@pytest.fixture
def library(tmp_path: Path) -> Library:
    return Library(tmp_path)


@pytest.fixture
def shop(library: Library) -> DockerShop:
    return DockerShop(cast(Shop, library))


@pytest.mark.parametrize(
    ("kind", "call"),
    [
        (ActionType.ROLLBACK_SERVICE, ("rollback", Service.PAYMENTS, GOOD)),
        (ActionType.RESTORE_SETTING, ("restore", Service.ORDERS, "REDIS_URL")),
        (ActionType.RESTART_SERVICE, ("restart", Service.INVENTORY)),
        (ActionType.RESET_CONNECTION, ("reset", ADDRESS)),
    ],
)
async def test_every_action_is_one_call(
    shop: DockerShop, library: Library, kind: ActionType, call: tuple[Any, ...]
) -> None:
    await shop.apply(action(kind))

    assert library.changes == [call]


async def test_no_action_is_never_applied(shop: DockerShop, library: Library) -> None:
    with pytest.raises(ActionImpossibleError):
        await shop.apply(action(ActionType.NO_ACTION))
    assert not library.changes


async def test_the_state_says_all_that_the_checks_need(shop: DockerShop) -> None:
    state = await shop.observe(action(ActionType.RESTORE_SETTING))

    assert state == ShopState(
        commit=BAD,
        container_started_at=AS_OF,
        image_id=IMAGE,
        is_running=True,
        is_altered=True,
        restored_value=DEFAULT,
    )
    assert await shop.observe(action(ActionType.RESET_CONNECTION)) == ShopState(is_altered=True)


async def test_a_container_that_no_deploy_made_has_no_commit(shop: DockerShop, library: Library) -> None:
    library.running = ServiceState("baseline", None, datetime.now(UTC), True, "", "", frozenset())

    state = await shop.observe(action(ActionType.RESTART_SERVICE))

    assert (state.commit, state.image_id) == (None, None)


def _no_image(library: Library) -> None:
    library.images.clear()


def _no_commit(library: Library) -> None:
    library.commits.clear()


def _no_container(library: Library) -> None:
    library.running = None


@pytest.mark.parametrize("missing", [_no_image, _no_commit, _no_container])
async def test_what_does_not_exist_is_refused_and_nothing_is_built(
    shop: DockerShop, library: Library, missing: Callable[[Library], None]
) -> None:
    missing(library)

    with pytest.raises(ActionImpossibleError):
        await shop.observe(action())
    assert not library.changes


async def test_an_unknown_setting_or_address_is_refused(shop: DockerShop, library: Library) -> None:
    with pytest.raises(ActionImpossibleError):
        await shop.observe(action(ActionType.RESTORE_SETTING, setting="DATABASE_URL"))

    library.connection_altered = ProxyClient().is_altered  # type: ignore[method-assign]  # the real check
    with pytest.raises(ActionImpossibleError):
        await shop.observe(action(ActionType.RESET_CONNECTION, address="postgres:5432"))


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (RefusedError(INSIDE), ActionImpossibleError),
        (UnknownStateError(INSIDE), ActionFailedError),
        (ShopError(INSIDE), ActionFailedError),
    ],
)
async def test_failures_say_whether_anything_was_done_and_nothing_else(
    shop: DockerShop, library: Library, kind: ActionType, raised: Exception, expected: type[Exception]
) -> None:
    library.fails = raised

    with capture_logs() as logs, pytest.raises(expected) as caught:
        await shop.apply(action(kind))

    assert caught.value.__cause__ is None
    assert "prox" not in f"{caught.value}{logs}"


async def test_a_shop_that_does_not_answer_is_no_refusal(shop: DockerShop, library: Library) -> None:
    library.fails = ShopError(INSIDE)

    with pytest.raises(ShopNotReadyError):
        await shop.observe(action(ActionType.RESET_CONNECTION))


def test_one_of_two_programs_waits_for_the_lock(shop: DockerShop, library: Library) -> None:
    with library.control.lock(), pytest.raises(ShopBusyError), shop.lock():
        pass
    with shop.lock():
        pass


def test_there_is_one_executor_per_machine(shop: DockerShop) -> None:
    with shop.only_one():
        with shop.lock():  # it can work meanwhile
            pass
        with pytest.raises(AlreadyRunningError), shop.only_one():
            pass


def _toxic_proxy(name: str, port: int) -> dict[str, Any]:
    return {"name": name, "listen": f"[::]:{port}", "enabled": True, "toxics": [{"name": "slow"}]}


@respx.mock
async def test_only_the_approved_connection_is_cleared_and_no_log_names_a_proxy(
    shop: DockerShop, library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    said = io.StringIO()
    configure_logging(ExecutorSettings(), stream=said)
    proxies = ProxyClient()
    monkeypatch.setattr(library, "connection_altered", proxies.is_altered)
    monkeypatch.setattr(library, "reset_connection", proxies.clear)
    both = {"to_payments": _toxic_proxy("to_payments", 18103), "to_orders": _toxic_proxy("to_orders", 18102)}
    respx.get(f"{TOXIPROXY_URL}/proxies").mock(return_value=httpx.Response(200, json=both))
    cleared = respx.delete(f"{TOXIPROXY_URL}/proxies/to_payments/toxics/slow").mock(httpx.Response(204))

    assert (await shop.observe(action(ActionType.RESET_CONNECTION))).is_altered
    await shop.apply(action(ActionType.RESET_CONNECTION))

    assert cleared.call_count == 1  # respx refuses every other address
    await shop.observe(action(ActionType.RESTART_SERVICE))
    logging.getLogger("httpx").warning("something is logged")
    assert "something is logged" in said.getvalue()
    assert "prox" not in said.getvalue()
    assert "to_payments" not in said.getvalue()
    assert logging.getLogger("httpx").level == logging.WARNING
