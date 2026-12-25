"""The whole ShopLite stack: `docker compose -f infra/compose.yaml --profile demo up -d --build --wait`."""

import statistics
import time
import uuid
from decimal import Decimal

import httpx
import pytest

from shoplite.common.constants import IDEMPOTENCY_HEADER, ServiceName
from tests.integration.conftest import AddLatency, Compose, json_lines

pytestmark = pytest.mark.integration

SERVICE_PORTS = {
    ServiceName.GATEWAY: 8101,
    ServiceName.ORDERS: 8102,
    ServiceName.PAYMENTS: 8103,
    ServiceName.INVENTORY: 8104,
}
PROXIES = {
    "gateway_to_orders",
    "gateway_to_inventory",
    "orders_to_payments",
    "payments_to_inventory",
    "inventory_to_redis",
}
# Below the services' 2 s upstream timeout, so the checkout is slow but still succeeds.
ADDED_LATENCY_MS = 1500
# Leaves room for a checkout that would have been faster than the median.
MIN_VISIBLE_LATENCY_MS = 1200


def _checkout(gateway: httpx.Client, key: str | None = None) -> httpx.Response:
    body = {"sku": "SKU-001", "quantity": 2, "customer_id": "it-customer"}
    return gateway.post("/checkout", json=body, headers={IDEMPOTENCY_HEADER: key or uuid.uuid4().hex})


def _timed_checkout_ms(gateway: httpx.Client) -> float:
    started = time.perf_counter()
    response = _checkout(gateway)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert response.status_code == 201, response.text
    return elapsed_ms


@pytest.mark.parametrize(("service", "port"), SERVICE_PORTS.items())
def test_all_services_ready(service: ServiceName, port: int) -> None:
    response = httpx.get(f"http://127.0.0.1:{port}/readyz", timeout=10)
    assert response.status_code == 200, f"{service}: {response.text}"


def test_checkout_through_full_chain_returns_201(gateway: httpx.Client) -> None:
    response = _checkout(gateway)
    assert response.status_code == 201, response.text
    order = response.json()
    assert order["order_id"]
    # 49.99 x 2 x 1.18 = 117.9764, rounded to cents.
    assert Decimal(order["total"]) == Decimal("117.98")
    stored = httpx.get(f"http://127.0.0.1:8102/orders/{order['order_id']}", timeout=10)
    assert stored.status_code == 200
    assert Decimal(stored.json()["total"]) == Decimal("117.98")


def test_repeated_idempotency_key_charges_once(gateway: httpx.Client) -> None:
    key = uuid.uuid4().hex
    first, second = _checkout(gateway, key), _checkout(gateway, key)
    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json() == second.json()


def test_product_is_the_same_from_database_and_cache(gateway: httpx.Client) -> None:
    first, second = gateway.get("/products/SKU-020"), gateway.get("/products/SKU-020")
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json()["name"] == second.json()["name"] == "Pocket Umbrella"
    assert first.json()["price"] == second.json()["price"] == "14.20"


def test_unknown_sku_is_404_at_the_edge(gateway: httpx.Client) -> None:
    assert gateway.get("/products/SKU-999").status_code == 404


def test_logs_carry_trace_id_across_services(gateway: httpx.Client, compose: Compose) -> None:
    since = f"{int(time.time()) - 30}"
    assert _checkout(gateway).status_code == 201
    trace_ids = {}
    for service in ("gateway", "payments"):
        lines = json_lines(compose("logs", "--no-log-prefix", "--since", since, service))
        trace_ids[service] = {line["trace_id"] for line in lines if line["message"] == "request"}
    assert trace_ids["gateway"] & trace_ids["payments"]


def test_toxiproxy_has_expected_proxies(toxiproxy: httpx.Client) -> None:
    assert set(toxiproxy.get("/proxies").json()) == PROXIES


def test_added_latency_shows_at_gateway(gateway: httpx.Client, add_latency: AddLatency) -> None:
    normal_ms = statistics.median(_timed_checkout_ms(gateway) for _ in range(5))
    add_latency("payments_to_inventory", ADDED_LATENCY_MS)
    assert _timed_checkout_ms(gateway) >= normal_ms + MIN_VISIBLE_LATENCY_MS
