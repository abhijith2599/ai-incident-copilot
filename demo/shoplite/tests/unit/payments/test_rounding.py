from decimal import Decimal

import httpx
import pytest
import respx

from shoplite.common.errors import ProblemError
from shoplite.payments.schemas import Payment, PaymentRequest
from shoplite.payments.service import charge_payment, round_amount

INVENTORY = "http://inventory-upstream:18204"


class FakeStore:
    def __init__(self) -> None:
        self.saved: list[Payment] = []

    async def get_by_order(self, order_id: str) -> Payment | None:
        return next((p for p in self.saved if p.order_id == order_id), None)

    async def save(self, payment_id: str, order_id: str, amount: Decimal, status: str) -> Payment:
        payment = Payment(payment_id=payment_id, order_id=order_id, amount=amount, status=status)
        self.saved.append(payment)
        return payment


def test_round_amount_half_even_two_places() -> None:
    assert round_amount(Decimal("10.005")) == Decimal("10.00")
    assert round_amount(Decimal("10.015")) == Decimal("10.02")


@respx.mock
async def test_charge_calls_inventory_reservation() -> None:
    route = respx.post(f"{INVENTORY}/reservations").respond(
        201, json={"reservation_id": "r1", "sku": "SKU-001", "quantity": 2, "unit_price": "10.00"}
    )
    store = FakeStore()
    async with httpx.AsyncClient() as client:
        payment = await charge_payment(
            store, client, INVENTORY, PaymentRequest(order_id="o1", sku="SKU-001", quantity=2)
        )
    assert route.call_count == 1
    assert payment.amount == Decimal("23.60")
    assert store.saved == [payment]


@respx.mock
async def test_out_of_stock_is_not_charged() -> None:
    respx.post(f"{INVENTORY}/reservations").respond(409, json={"detail": "not enough stock"})
    store = FakeStore()
    async with httpx.AsyncClient() as client:
        with pytest.raises(ProblemError) as raised:
            await charge_payment(store, client, INVENTORY, PaymentRequest(order_id="o1", sku="S", quantity=1))
    assert raised.value.status == 409
    assert store.saved == []


@respx.mock
async def test_same_order_id_twice_makes_one_payment() -> None:
    route = respx.post(f"{INVENTORY}/reservations").respond(
        201, json={"reservation_id": "r1", "sku": "SKU-001", "quantity": 1, "unit_price": "10.00"}
    )
    store = FakeStore()
    request = PaymentRequest(order_id="o1", sku="SKU-001", quantity=1)
    async with httpx.AsyncClient() as client:
        first = await charge_payment(store, client, INVENTORY, request)
        second = await charge_payment(store, client, INVENTORY, request)
    assert first == second
    assert len(store.saved) == 1
    assert route.call_count == 1
