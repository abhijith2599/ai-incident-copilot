"""Whether the running ShopLite stack works."""

import time
from collections.abc import Callable

import httpx

from fault_injector.constants import SERVICE_URLS
from fault_injector.errors import InjectorError
from fault_injector.shopper import Shopper
from shop_control.constants import Service

TIMEOUT_S = 5.0
# The pace of a Locust user, so waiting never becomes a burst of requests.
POLL_INTERVAL_S = 2.0
UNREACHABLE = "unreachable"


class Stack:
    """Readiness and end-to-end checks. Only `wait_until_healthy` sends shopper traffic."""

    def __init__(
        self,
        shopper: Shopper,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Open a client; `sleep` and `clock` are replaced in tests."""
        self._shopper = shopper
        self._client = httpx.Client(timeout=TIMEOUT_S, trust_env=False)
        self._sleep = sleep
        self._clock = clock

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

    def wait_until_ready(self, timeout_s: float) -> None:
        """Poll until every service is ready. Leaves no telemetry, so it is safe right before an injection."""
        self._wait(self.readiness_problems, timeout_s)

    def wait_until_healthy(self, timeout_s: float) -> None:
        """Poll until every service is ready and a shopper can read a product page and check out."""
        self._wait(lambda: self.readiness_problems() or self._shopper.problems(), timeout_s)

    def wait_until_failing(self, service: Service, check: str, timeout_s: float) -> None:
        """Poll until the service reports exactly this dependency as down."""

        def problems() -> list[str]:
            failing = self.failing_checks(service)
            return [] if failing == [check] else [f"{service} should report only {check}, not {failing}"]

        self._wait(problems, timeout_s)

    def _wait(self, problems: Callable[[], list[str]], timeout_s: float) -> None:
        """Poll at least once and give up at the deadline; the last round may overrun by its HTTP timeouts."""
        deadline = self._clock() + timeout_s
        while found := problems():
            if self._clock() + POLL_INTERVAL_S > deadline:
                raise InjectorError(f"ShopLite is not in the expected state: {', '.join(found)}")
            self._sleep(POLL_INTERVAL_S)
