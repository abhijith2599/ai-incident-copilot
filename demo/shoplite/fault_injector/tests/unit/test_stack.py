import pytest
import respx

from fault_injector.constants import SERVICE_URLS, Service
from fault_injector.errors import InjectorError
from fault_injector.stack import Stack

GATEWAY = SERVICE_URLS[Service.GATEWAY]
READY = {"status": "ok", "failing": []}


def _all_ready() -> None:
    for url in SERVICE_URLS.values():
        respx.get(f"{url}/readyz").respond(200, json=READY)


@respx.mock
def test_healthy_needs_a_product_page_and_a_checkout() -> None:
    _all_ready()
    respx.get(f"{GATEWAY}/products/SKU-001").respond(200, json={})
    checkout = respx.post(f"{GATEWAY}/checkout")
    checkout.respond(502)
    assert Stack().problems() == ["gateway: checkout 502"]
    checkout.respond(201)
    assert Stack().problems() == []


@respx.mock
def test_not_ready_service_is_named_and_no_order_is_placed() -> None:
    _all_ready()
    respx.get(f"{SERVICE_URLS[Service.INVENTORY]}/readyz").respond(503, json={"failing": ["redis"]})
    respx.get(f"{SERVICE_URLS[Service.ORDERS]}/readyz").respond(502, text="not json")
    assert Stack().problems() == ["orders: unreachable", "inventory: redis"]


@respx.mock
def test_waiting_gives_up_after_the_given_attempts() -> None:
    _all_ready()
    naps: list[float] = []
    with pytest.raises(InjectorError, match="should report only redis"):
        Stack(naps.append).wait_until_failing(Service.INVENTORY, "redis", attempts=3)
    assert len(naps) == 3
