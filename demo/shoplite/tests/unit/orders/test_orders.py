import asyncio
import json
from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest
import respx
from pydantic import SecretStr

from shoplite.common.errors import ConflictError, NotFoundError, UpstreamError
from shoplite.orders import service
from shoplite.orders.deps import OrdersDeps
from shoplite.orders.schemas import Order, OrderRequest
from tests.conftest import FakeCache

PAYMENTS = "http://payments-upstream:18103"
SECRET = SecretStr("test-secret")
REQUEST = OrderRequest(sku="SKU-001", quantity=2, customer_id="c1")


class FakeStore:
    def __init__(self) -> None:
        self.orders: dict[str, Order] = {}

    async def save(self, order: Order) -> None:
        self.orders[order.order_id] = order

    async def get(self, order_id: str) -> Order | None:
        return self.orders.get(order_id)


@pytest.fixture
async def deps() -> AsyncIterator[OrdersDeps]:
    async with httpx.AsyncClient() as client:
        yield OrdersDeps(
            store=FakeStore(), cache=FakeCache(), client=client, payments_url=PAYMENTS, order_id_secret=SECRET
        )


@respx.mock
async def test_same_idempotency_key_returns_same_order(deps: OrdersDeps) -> None:
    route = respx.post(f"{PAYMENTS}/payments").respond(201, json={"amount": "117.04"})
    first = await service.create_order(deps, REQUEST, "key-1")
    second = await service.create_order(deps, REQUEST, "key-1")
    assert first == second
    assert first.total == Decimal("117.04")
    assert route.call_count == 1


@respx.mock
async def test_different_keys_make_different_orders(deps: OrdersDeps) -> None:
    respx.post(f"{PAYMENTS}/payments").respond(201, json={"amount": "10.00"})
    first = await service.create_order(deps, REQUEST, "key-1")
    second = await service.create_order(deps, REQUEST, "key-2")
    assert first.order_id != second.order_id


@respx.mock
async def test_payment_failure_frees_the_key_for_a_retry(deps: OrdersDeps) -> None:
    respx.post(f"{PAYMENTS}/payments").respond(500)
    with pytest.raises(UpstreamError):
        await service.create_order(deps, REQUEST, "key-1")
    respx.post(f"{PAYMENTS}/payments").respond(201, json={"amount": "10.00"})
    order = await service.create_order(deps, REQUEST, "key-1")
    assert order.status == "confirmed"


async def test_key_without_stored_order_is_a_conflict_if_body_matches(deps: OrdersDeps) -> None:
    fingerprint = service._fingerprint(REQUEST)
    claim = json.dumps({"order_id": "pending", "fingerprint": fingerprint, "state": "charging"})
    await deps.cache.set("idem:c1:key-1", claim, 60)
    with pytest.raises(ConflictError, match="still being processed"):
        await service.create_order(deps, REQUEST, "key-1")


async def test_unknown_order_is_404(deps: OrdersDeps) -> None:
    with pytest.raises(NotFoundError):
        await service.get_order(deps.store, "nope")


@respx.mock
async def test_same_key_with_different_body_is_409(deps: OrdersDeps) -> None:
    respx.post(f"{PAYMENTS}/payments").respond(201, json={"amount": "10.00"})
    await service.create_order(deps, REQUEST, "key-1")
    other = REQUEST.model_copy(update={"quantity": 9})
    with pytest.raises(ConflictError) as raised:
        await service.create_order(deps, other, "key-1")
    assert "different request" in raised.value.detail
    assert "SKU-001" not in raised.value.detail


class FailingStore(FakeStore):
    async def save(self, order: Order) -> None:
        raise RuntimeError("db down")


class FlakyStore(FakeStore):
    def __init__(self) -> None:
        super().__init__()
        self.fail = True

    async def save(self, order: Order) -> None:
        if self.fail:
            raise RuntimeError("db down")
        await super().save(order)


@respx.mock
async def test_save_failure_after_charge_keeps_claim_and_retry_does_not_charge_again(
    deps: OrdersDeps,
) -> None:
    route = respx.post(f"{PAYMENTS}/payments").respond(201, json={"amount": "117.04"})
    store = FlakyStore()
    deps.store = store
    with pytest.raises(RuntimeError):
        await service.create_order(deps, REQUEST, "key-1")
    claim = json.loads(await deps.cache.get("idem:c1:key-1") or "{}")
    assert claim["state"] == "charged"
    store.fail = False
    order = await service.create_order(deps, REQUEST, "key-1")
    assert order.total == Decimal("117.04")
    assert order.order_id == claim["order_id"]
    assert route.call_count == 1
    assert await service.create_order(deps, REQUEST, "key-1") == order


class HangingPayments(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def test_cancellation_before_charge_completes_releases_the_key() -> None:
    async with httpx.AsyncClient(transport=HangingPayments()) as client:
        deps = OrdersDeps(
            store=FakeStore(), cache=FakeCache(), client=client, payments_url=PAYMENTS, order_id_secret=SECRET
        )
        task = asyncio.create_task(service.create_order(deps, REQUEST, "key-1"))
        await asyncio.sleep(0.05)
        assert await deps.cache.get("idem:c1:key-1") is not None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await deps.cache.get("idem:c1:key-1") is None


@respx.mock
async def test_retry_after_ambiguous_charge_failure_reuses_the_order_id(deps: OrdersDeps) -> None:
    route = respx.post(f"{PAYMENTS}/payments").mock(
        side_effect=[httpx.ReadTimeout("slow"), httpx.Response(201, json={"amount": "10.00"})]
    )
    with pytest.raises(UpstreamError):
        await service.create_order(deps, REQUEST, "key-1")
    order = await service.create_order(deps, REQUEST, "key-1")
    sent = [json.loads(call.request.content)["order_id"] for call in route.calls]
    assert len(sent) == 2
    assert sent[0] == sent[1] == order.order_id


@respx.mock
async def test_same_key_for_different_customers_is_independent(deps: OrdersDeps) -> None:
    route = respx.post(f"{PAYMENTS}/payments").respond(201, json={"amount": "10.00"})
    other = REQUEST.model_copy(update={"customer_id": "c2"})
    first = await service.create_order(deps, REQUEST, "key-1")
    second = await service.create_order(deps, other, "key-1")
    assert first.order_id != second.order_id
    assert route.call_count == 2
    assert await deps.cache.get("idem:c1:key-1") != await deps.cache.get("idem:c2:key-1")


@respx.mock
async def test_same_customer_and_key_give_the_same_order_id(deps: OrdersDeps) -> None:
    respx.post(f"{PAYMENTS}/payments").respond(201, json={"amount": "10.00"})
    first = await service.create_order(deps, REQUEST, "key-1")
    deps.cache.data.clear()  # type: ignore[attr-defined]
    second = await service.create_order(deps, REQUEST, "key-1")
    assert first.order_id == second.order_id
    assert len(first.order_id) == service.ORDER_ID_LENGTH


def test_order_id_depends_on_the_secret() -> None:
    assert service._order_id("secret-a", "c1", "key-1") != service._order_id("secret-b", "c1", "key-1")
