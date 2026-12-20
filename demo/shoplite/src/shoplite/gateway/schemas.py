"""Gateway request and response models."""

from decimal import Decimal

from pydantic import BaseModel, Field


class CheckoutRequest(BaseModel):
    """What a shopper submits."""

    sku: str
    quantity: int = Field(default=1, gt=0)
    customer_id: str


class CheckoutResult(BaseModel):
    """The confirmed order."""

    order_id: str
    status: str
    total: Decimal
