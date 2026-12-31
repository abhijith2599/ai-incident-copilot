"""One visit to the shop, shaped like the baseline load so that it does not stand out in the telemetry."""

import json
import random
import uuid
from collections.abc import Callable, Sequence
from http import HTTPStatus

import httpx

from fault_injector.constants import SERVICE_URLS
from fault_injector.errors import InjectorError
from shop_control.constants import Service

TIMEOUT_S = 5.0
# These mirror demo/shoplite/load/locustfile.py; a unit test compares them.
USER_AGENT = "shoplite-web/1.0"
SKU_COUNT = 20
CUSTOMER_COUNT = 500
IN_NETWORK_GATEWAY = "http://gateway:8000"

# Spans record the caller's address and the host it asked for, so while Locust runs, its container sends the
# visit.
VISIT_SCRIPT = """
import json, sys, requests
visit = json.loads(sys.argv[1])
gateway, headers, timeout = visit["gateway"], visit["headers"], visit["timeout"]
product = requests.get(gateway + visit["product"], headers=headers, timeout=timeout)
headers["Idempotency-Key"] = visit["key"]
checkout = requests.post(gateway + "/checkout", json=visit["order"], headers=headers, timeout=timeout)
print(json.dumps([product.status_code, checkout.status_code]))
"""


class Shopper:
    """Reads one product page and buys one product."""

    def __init__(
        self, load_container: Callable[[], str | None], docker: Callable[[Sequence[str]], str]
    ) -> None:
        """`load_container` returns the id of the running Locust container, if there is one."""
        self._load_container = load_container
        self._docker = docker

    def problems(self) -> list[str]:
        """Visit once and return what went wrong."""
        sku = f"SKU-{random.randint(1, SKU_COUNT):03d}"  # noqa: S311 - traffic, not security
        customer = f"cust-{random.randint(1, CUSTOMER_COUNT)}"  # noqa: S311 - traffic, not security
        order: dict[str, str | int] = {"sku": sku, "quantity": 1, "customer_id": customer}
        try:
            container = self._load_container()
            statuses = self._from_container(container, order) if container else self._from_host(order)
        except (httpx.HTTPError, InjectorError) as exc:
            return [f"gateway: no answer ({type(exc).__name__})"]
        expected = {"product": HTTPStatus.OK, "checkout": HTTPStatus.CREATED}
        return [
            f"gateway: {name} {status}"
            for (name, wanted), status in zip(expected.items(), statuses, strict=True)
            if status != wanted
        ]

    def _from_container(self, container: str, order: dict[str, str | int]) -> list[int]:
        visit = {
            "gateway": IN_NETWORK_GATEWAY,
            "product": f"/products/{order['sku']}",
            "order": order,
            "key": uuid.uuid4().hex,
            "headers": {"User-Agent": USER_AGENT},
            "timeout": TIMEOUT_S,
        }
        output = self._docker(["exec", container, "python", "-c", VISIT_SCRIPT, json.dumps(visit)])
        return [int(status) for status in json.loads(output)]

    def _from_host(self, order: dict[str, str | int]) -> list[int]:
        gateway = SERVICE_URLS[Service.GATEWAY]
        headers = {"User-Agent": USER_AGENT}
        with httpx.Client(base_url=gateway, headers=headers, timeout=TIMEOUT_S, trust_env=False) as client:
            product = client.get(f"/products/{order['sku']}")
            key = {"Idempotency-Key": uuid.uuid4().hex}
            checkout = client.post("/checkout", json=order, headers=key)
        return [product.status_code, checkout.status_code]
