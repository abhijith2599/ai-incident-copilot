from typing import cast

import pytest
import respx

from fault_injector.constants import SERVICE_URLS
from fault_injector.errors import InjectorError
from fault_injector.shopper import Shopper
from fault_injector.stack import POLL_INTERVAL_S, Stack
from shop_control.constants import Service

READY = {"status": "ok", "failing": []}


class FakeShopper:
    """Finds the queued problems, one list per visit."""

    def __init__(self, *visits: list[str]) -> None:
        self.visits = list(visits)

    def problems(self) -> list[str]:
        return self.visits.pop(0)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.naps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.naps.append(seconds)
        self.now += seconds


def _stack(clock: Clock, *visits: list[str]) -> Stack:
    return Stack(cast(Shopper, FakeShopper(*visits)), clock.sleep, lambda: clock.now)


def _all_ready() -> None:
    for url in SERVICE_URLS.values():
        respx.get(f"{url}/readyz").respond(200, json=READY)


@respx.mock
def test_healthy_waits_for_a_successful_visit() -> None:
    _all_ready()
    clock = Clock()
    _stack(clock, ["gateway: checkout 502"], []).wait_until_healthy(60)
    assert clock.naps == [POLL_INTERVAL_S]


@respx.mock
def test_ready_sends_no_shopper_traffic() -> None:
    _all_ready()
    _stack(Clock()).wait_until_ready(60)  # a visit would fail: none is queued


@respx.mock
def test_not_ready_service_is_named_and_nobody_visits() -> None:
    _all_ready()
    respx.get(f"{SERVICE_URLS[Service.INVENTORY]}/readyz").respond(503, json={"failing": ["redis"]})
    respx.get(f"{SERVICE_URLS[Service.ORDERS]}/readyz").respond(502, text="not json")
    with pytest.raises(InjectorError, match="orders: unreachable, inventory: redis"):
        _stack(Clock()).wait_until_healthy(0)


@respx.mock
def test_waiting_stops_at_the_deadline() -> None:
    _all_ready()
    clock = Clock()
    with pytest.raises(InjectorError, match="should report only redis"):
        _stack(clock).wait_until_failing(Service.INVENTORY, "redis", timeout_s=7)
    assert clock.now <= 7
