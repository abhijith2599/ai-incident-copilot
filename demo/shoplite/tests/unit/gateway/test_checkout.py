from collections.abc import AsyncIterator

import httpx
import pytest
import respx

from shoplite.gateway.app import create_app

ORDERS = "http://orders-upstream:18102"
INVENTORY = "http://inventory-upstream:18104"
BODY = {"sku": "SKU-001", "quantity": 1, "customer_id": "c1"}


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("SHOPLITE_SERVICE", "gateway")
    monkeypatch.setenv("ORDERS_URL", ORDERS)
    monkeypatch.setenv("INVENTORY_URL", INVENTORY)
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://gw") as c,
    ):
        yield c


@respx.mock
async def test_checkout_returns_201_with_order_id(client: httpx.AsyncClient) -> None:
    route = respx.post(f"{ORDERS}/orders").respond(
        201, json={"order_id": "o1", "status": "confirmed", "total": "59.00", "sku": "SKU-001"}
    )
    response = await client.post("/checkout", json=BODY, headers={"Idempotency-Key": "k1"})
    assert response.status_code == 201
    assert response.json() == {"order_id": "o1", "status": "confirmed", "total": "59.00"}
    assert route.calls.last.request.headers["Idempotency-Key"] == "k1"


@respx.mock
async def test_upstream_500_becomes_502_problem_json(client: httpx.AsyncClient) -> None:
    respx.post(f"{ORDERS}/orders").respond(500)
    response = await client.post("/checkout", json=BODY)
    assert response.status_code == 502
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["status"] == 502
    assert "orders-upstream" not in response.text
    assert "18102" not in response.text


@respx.mock
async def test_upstream_timeout_becomes_502(client: httpx.AsyncClient) -> None:
    respx.post(f"{ORDERS}/orders").mock(side_effect=httpx.ReadTimeout("slow"))
    response = await client.post("/checkout", json=BODY)
    assert response.status_code == 502
    assert ORDERS not in response.text
    assert "ReadTimeout" not in response.text


@respx.mock
async def test_upstream_409_passes_through(client: httpx.AsyncClient) -> None:
    respx.post(f"{ORDERS}/orders").respond(409, json={"detail": "not enough stock"})
    response = await client.post("/checkout", json=BODY)
    assert response.status_code == 409
    assert response.json()["detail"] == "not enough stock"


@respx.mock
async def test_product_read_goes_to_inventory(client: httpx.AsyncClient) -> None:
    respx.get(f"{INVENTORY}/stock/SKU-001").respond(
        200, json={"sku": "SKU-001", "name": "Canvas Backpack", "price": "49.99", "available": 10}
    )
    response = await client.get("/products/SKU-001")
    assert response.status_code == 200
    assert response.json()["name"] == "Canvas Backpack"
