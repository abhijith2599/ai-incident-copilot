"""Baseline traffic for ShopLite: 7 product reads for every 3 checkouts, through the gateway."""

import random
import uuid

from locust import HttpUser, between, stats, task

SKUS = [f"SKU-{index:03d}" for index in range(1, 21)]
RNG = random.Random(20261221)
USER_AGENT = "shoplite-web/1.0"

# The default of 2 s would fill the container log during a long run.
stats.CONSOLE_STATS_INTERVAL_SEC = 30


class ShopUser(HttpUser):
    """One shopper browsing and buying."""

    wait_time = between(1, 3)

    def on_start(self) -> None:
        """Send the shop frontend's User-Agent instead of the HTTP library's."""
        self.client.headers["User-Agent"] = USER_AGENT

    @task(7)
    def view_product(self) -> None:
        """Read a product page."""
        sku = RNG.choice(SKUS)
        self.client.get(f"/products/{sku}", name="/products/[sku]")

    @task(3)
    def checkout(self) -> None:
        """Buy one product with a fresh idempotency key."""
        self.client.post(
            "/checkout",
            json={"sku": RNG.choice(SKUS), "quantity": 1, "customer_id": f"cust-{RNG.randint(1, 500)}"},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
