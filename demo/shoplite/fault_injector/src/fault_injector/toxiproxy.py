"""Client for the Toxiproxy 2.13 HTTP API."""

from http import HTTPStatus
from typing import Any

import httpx

from fault_injector.constants import TOXIPROXY_URL
from fault_injector.errors import InjectorError

TIMEOUT_S = 5.0
TOXIC_NAME = "latency"


class ToxiproxyClient:
    """The few calls the injector needs."""

    def __init__(self, base_url: str = TOXIPROXY_URL, timeout_s: float = TIMEOUT_S) -> None:
        """Open a client; a corporate HTTP proxy in the environment is ignored."""
        self._client = httpx.Client(base_url=base_url, timeout=timeout_s, trust_env=False)

    def add_latency(self, proxy: str, latency_ms: int, jitter_ms: int) -> None:
        """Delay everything the proxy's upstream sends back."""
        toxic = {
            "name": TOXIC_NAME,
            "type": "latency",
            "stream": "downstream",
            "toxicity": 1.0,
            "attributes": {"latency": latency_ms, "jitter": jitter_ms},
        }
        self._request("POST", f"/proxies/{proxy}/toxics", json=toxic)

    def reset(self) -> None:
        """Remove every toxic and enable every proxy."""
        self._request("POST", "/reset")

    def altered_proxies(self) -> list[str]:
        """Return the proxies that are disabled or carry a toxic."""
        proxies = self._request("GET", "/proxies").json()
        return sorted(name for name, proxy in proxies.items() if proxy["toxics"] or not proxy["enabled"])

    def _request(self, method: str, path: str, json: dict[str, Any] | None = None) -> httpx.Response:
        # `Any`: a JSON request body.
        try:
            response = self._client.request(method, path, json=json)
        except httpx.HTTPError as exc:
            raise InjectorError(
                f"Toxiproxy did not answer ({type(exc).__name__}); is the demo profile up?"
            ) from exc
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            raise InjectorError(f"Toxiproxy answered {response.status_code} to {method} {path}")
        return response
