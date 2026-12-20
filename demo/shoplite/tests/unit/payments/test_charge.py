import asyncio

import httpx
import pytest
import respx

from shoplite.common.errors import ConflictError, UpstreamError
from shoplite.payments import service
from shoplite.payments.schemas import Payment, PaymentRequest
from tests.unit.payments.fakes import FakePaymentStore

INVENTORY = "http://inventory-upstream:18102"
REQUEST = PaymentRequest(order_id="o1", sku="SKU-001", quantity=2)


@respx.mock
async def test_concurrent_charges_for_one_order_reserve_once() -> None:
    async def slow(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.05)
        return httpx.Response(201, json={"unit_price": "50.00"})

    route = respx.post(f"{INVENTORY}/reservations").mock(side_effect=slow)
    store = FakePaymentStore()
    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(
            *(service.charge_payment(store, client, INVENTORY, REQUEST) for _ in range(5)),
            return_exceptions=True,
        )
    assert route.call_count == 1
    assert [r for r in results if isinstance(r, Payment)] == [store.rows["o1"]]
    assert all(isinstance(r, ConflictError) for r in results if not isinstance(r, Payment))


@respx.mock
async def test_repeat_of_a_charged_order_returns_it_without_reserving() -> None:
    route = respx.post(f"{INVENTORY}/reservations").respond(201, json={"unit_price": "50.00"})
    store = FakePaymentStore()
    async with httpx.AsyncClient() as client:
        first = await service.charge_payment(store, client, INVENTORY, REQUEST)
        second = await service.charge_payment(store, client, INVENTORY, REQUEST)
    assert first == second
    assert route.call_count == 1


@respx.mock
async def test_replay_with_a_different_body_is_409() -> None:
    respx.post(f"{INVENTORY}/reservations").respond(201, json={"unit_price": "50.00"})
    store = FakePaymentStore()
    async with httpx.AsyncClient() as client:
        await service.charge_payment(store, client, INVENTORY, REQUEST)
        with pytest.raises(ConflictError) as raised:
            await service.charge_payment(store, client, INVENTORY, REQUEST.model_copy(update={"quantity": 9}))
    assert "SKU-001" not in raised.value.detail


@respx.mock
async def test_reservation_failure_releases_the_claim_and_a_retry_succeeds() -> None:
    respx.post(f"{INVENTORY}/reservations").mock(
        side_effect=[httpx.Response(500), httpx.Response(201, json={"unit_price": "50.00"})]
    )
    store = FakePaymentStore()
    async with httpx.AsyncClient() as client:
        with pytest.raises(UpstreamError):
            await service.charge_payment(store, client, INVENTORY, REQUEST)
        assert "o1" not in store.rows
        payment = await service.charge_payment(store, client, INVENTORY, REQUEST)
    assert payment.status == "charged"
