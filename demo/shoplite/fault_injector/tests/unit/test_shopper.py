"""The injector's own requests must look like the baseline load in the telemetry."""

import json
import re
from collections.abc import Sequence
from pathlib import Path

import httpx
import respx

from fault_injector import shopper
from fault_injector.constants import SERVICE_URLS
from fault_injector.errors import InjectorError
from fault_injector.shopper import Shopper
from shop_control.constants import Service
from shop_control.paths import find_repo_root

GATEWAY = SERVICE_URLS[Service.GATEWAY]
LOCUSTFILE = find_repo_root(Path(__file__).parent) / "demo/shoplite/load/locustfile.py"


def _no_docker(_args: Sequence[str]) -> str:
    raise AssertionError("docker must not be used")


def _visit_from_host(count: int) -> list[httpx.Request]:
    with respx.mock:
        respx.get(url__startswith=f"{GATEWAY}/products/").respond(200, json={})
        respx.post(f"{GATEWAY}/checkout").respond(201, json={})
        for _ in range(count):
            assert Shopper(lambda: None, _no_docker).problems() == []
        return [call.request for call in respx.calls]


def test_visit_has_the_shape_of_a_locust_request() -> None:
    product, checkout = _visit_from_host(1)
    assert product.headers["User-Agent"] == checkout.headers["User-Agent"] == shopper.USER_AGENT
    assert re.fullmatch(r"/products/SKU-\d{3}", product.url.path)
    assert re.fullmatch(r"[0-9a-f]{32}", checkout.headers["Idempotency-Key"])
    order = json.loads(checkout.content)
    assert list(order) == ["sku", "quantity", "customer_id"]
    assert re.fullmatch(r"cust-\d{1,3}", order["customer_id"])


def test_visits_do_not_repeat_the_same_product_and_customer() -> None:
    orders = [r.content for r in _visit_from_host(20) if r.method == "POST"]
    assert len(set(orders)) > 10


def test_constants_match_the_locustfile() -> None:
    text = LOCUSTFILE.read_text("utf-8")
    assert f'USER_AGENT = "{shopper.USER_AGENT}"' in text
    assert f'f"SKU-{{index:03d}}" for index in range(1, {shopper.SKU_COUNT + 1})' in text
    assert f'f"cust-{{RNG.randint(1, {shopper.CUSTOMER_COUNT})}}"' in text
    assert "uuid.uuid4().hex" in text


def test_locust_container_sends_the_visit_while_it_runs() -> None:
    calls: list[list[str]] = []

    def docker(args: Sequence[str]) -> str:
        calls.append(list(args))
        return "[200, 502]\n"

    with respx.mock:  # any request from this host would fail
        assert Shopper(lambda: "abc", docker).problems() == ["gateway: checkout 502"]
    (call,) = calls
    assert call[:4] == ["exec", "abc", "python", "-c"]
    visit = json.loads(call[-1])
    assert visit["gateway"] == "http://gateway:8000"
    assert visit["headers"] == {"User-Agent": shopper.USER_AGENT}


def test_no_answer_is_a_problem_not_a_crash() -> None:
    def docker(_args: Sequence[str]) -> str:
        raise InjectorError("exec failed")

    assert Shopper(lambda: "abc", docker).problems() == ["gateway: no answer (ShopError)"]
