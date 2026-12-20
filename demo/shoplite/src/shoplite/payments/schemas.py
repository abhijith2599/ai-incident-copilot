"""Payments request and response models."""

from decimal import Decimal

from pydantic import BaseModel, Field


class PaymentRequest(BaseModel):
    """Charge an order; the amount is derived from the reserved stock's price."""

    order_id: str
    sku: str
    quantity: int = Field(gt=0)


class Payment(BaseModel):
    """A recorded charge."""

    payment_id: str
    order_id: str
    amount: Decimal
    status: str
    sku: str = ""
    quantity: int = 0
