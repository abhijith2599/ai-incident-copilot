"""In-memory payment store shared by the payments unit tests."""

from decimal import Decimal

from shoplite.payments.schemas import Payment


class FakePaymentStore:
    """In-memory `PaymentStore`; `claim` is atomic because it never awaits between check and insert."""

    def __init__(self) -> None:
        self.rows: dict[str, Payment] = {}

    async def get_by_order(self, order_id: str) -> Payment | None:
        return self.rows.get(order_id)

    async def claim(self, payment_id: str, order_id: str, sku: str, quantity: int) -> bool:
        if order_id in self.rows:
            return False
        self.rows[order_id] = Payment(
            payment_id=payment_id,
            order_id=order_id,
            amount=Decimal(0),
            status="pending",
            sku=sku,
            quantity=quantity,
        )
        return True

    async def mark_charged(self, order_id: str, amount: Decimal) -> Payment:
        self.rows[order_id] = self.rows[order_id].model_copy(update={"amount": amount, "status": "charged"})
        return self.rows[order_id]

    async def release(self, order_id: str) -> None:
        if self.rows.get(order_id) and self.rows[order_id].status == "pending":
            del self.rows[order_id]
