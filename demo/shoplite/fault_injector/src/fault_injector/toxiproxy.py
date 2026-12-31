"""What only the injector does with Toxiproxy: add a toxic, and undo every one of them."""

from typing import Any

from shop_control.errors import ShopError
from shop_control.proxy import ProxyClient

TOXIC_NAME = "latency"


class ToxiproxyClient(ProxyClient):
    """Knows the proxies by name, and names them in its errors."""

    def add_latency(self, proxy: str, latency_ms: int, jitter_ms: int) -> None:
        """Delay everything the proxy's upstream sends back."""
        toxic: dict[str, Any] = {  # `Any`: a JSON request body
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
        proxies = self._proxies().items()
        return sorted(name for name, proxy in proxies if proxy["toxics"] or not proxy["enabled"])

    def _unanswered(self, reason: str) -> ShopError:
        return ShopError(f"Toxiproxy did not answer ({reason}); is the demo profile up?")

    def _rejected(self, status: int, method: str, path: str) -> ShopError:
        return ShopError(f"Toxiproxy answered {status} to {method} {path}")
