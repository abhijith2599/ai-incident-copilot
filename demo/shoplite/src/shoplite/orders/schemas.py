"""Orders request and response models."""

from decimal import Decimal

from pydantic import BaseModel, Field


class OrderRequest(BaseModel):
    """Place an order."""

    sku: str
    quantity: int = Field(gt=0)
    customer_id: str


class Order(BaseModel):
    """A stored order."""

    order_id: str
    status: str
    sku: str
    quantity: int
    customer_id: str
    total: Decimal
