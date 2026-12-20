"""The collaborators the orders routes and use cases share; built in the app lifespan."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from shoplite.common.cache import KeyValue
from shoplite.orders.repository import OrderStore


@dataclass
class OrdersDeps:
    """Storage, cache and HTTP access for the orders service."""

    store: OrderStore
    cache: KeyValue
    client: httpx.AsyncClient
    payments_url: str
    order_id_secret: SecretStr
