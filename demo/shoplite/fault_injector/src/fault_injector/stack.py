"""What a shopper and an operator can see of the running ShopLite stack."""

import time
import uuid
from collections.abc import Callable
from http import HTTPStatus

import httpx

from fault_injector.constants import SERVICE_URLS, Service
from fault_injector.errors import InjectorError

TIMEOUT_S = 10.0
POLL_INTERVAL_S = 1.0
UNREACHABLE = "unreachable"
# The same shape as the baseline traffic, so these requests do not stand out in the telemetry.
CHECKOUT = {"sku": "SKU-001", "quantity": 1, "customer_id": "cust-1"}
PRODUCT_PATH = "/products/SKU-001"


class Stack:
    """Readiness and end-to-end checks through the published ports."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        """Open a client; `sleep` is replaced in tests."""
        self._client = httpx.Client(timeout=TIMEOUT_S, trust_env=False)
        self._sleep = sleep

    def failing_checks(self, service: Service) -> list[str]:
        """Return the dependencies the service reports as down."""
        try:
            response = self._client.get(f"{SERVICE_URLS[service]}/readyz")
            return [str(name) for name in response.json()["failing"]]
        except (httpx.HTTPError, ValueError, KeyError):
            return [UNREACHABLE]

    def readiness_problems(self) -> list[str]:
        """Return `service: dependency` for everything that is not ready."""
        return [f"{service}: {name}" for service in Service for name in self.failing_checks(service)]

    def problems(self) -> list[str]:
        """Return readiness problems, or else whatever a shopper would notice."""
        return self.readiness_problems() or self._shopper_problems()

    def _shopper_problems(self) -> list[str]:
        gateway = SERVICE_URLS[Service.GATEWAY]
        try:
            product = self._client.get(f"{gateway}{PRODUCT_PATH}")
            headers = {"Idempotency-Key": uuid.uuid4().hex}
            checkout = self._client.post(f"{gateway}/checkout", json=CHECKOUT, headers=headers)
        except httpx.HTTPError as exc:
            return [f"gateway: {type(exc).__name__}"]
        results = (("product", product, HTTPStatus.OK), ("checkout", checkout, HTTPStatus.CREATED))
        return [
            f"gateway: {name} {response.status_code}"
            for name, response, expected in results
            if response.status_code != expected
        ]

    def wait_until_healthy(self, attempts: int) -> None:
        """Poll until the stack is ready and serves a product page and a checkout."""
        problems: list[str] = []
        for _ in range(attempts):
            problems = self.problems()
            if not problems:
                return
            self._sleep(POLL_INTERVAL_S)
        raise InjectorError(f"ShopLite is not healthy: {', '.join(problems)}")

    def wait_until_failing(self, service: Service, check: str, attempts: int) -> None:
        """Poll until the service reports exactly this dependency as down."""
        failing: list[str] = []
        for _ in range(attempts):
            failing = self.failing_checks(service)
            if failing == [check]:
                return
            self._sleep(POLL_INTERVAL_S)
        raise InjectorError(f"{service} should report only {check} as down, but reports {failing}")
