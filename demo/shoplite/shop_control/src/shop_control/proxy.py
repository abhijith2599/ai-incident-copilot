"""Looking at and clearing the network faults of one address, over the Toxiproxy 2.13 HTTP API."""

from collections.abc import Callable
from http import HTTPStatus
from typing import Any

import httpx

from shop_control.constants import MANAGED_ADDRESSES, TOXIPROXY_URL
from shop_control.errors import RefusedError, ShopError

TIMEOUT_S = 5.0


class ProxyClient:
    """Addresses go in; the names of the proxies behind them never come out."""

    def __init__(
        self,
        token: Callable[[], str | None] = lambda: None,
        base_url: str = TOXIPROXY_URL,
        timeout_s: float = TIMEOUT_S,
    ) -> None:
        """Open a client; `token` is asked before each call, and a corporate HTTP proxy is ignored."""
        self._token = token
        self._client = httpx.Client(base_url=base_url, timeout=timeout_s, trust_env=False)

    def is_altered(self, address: str) -> bool:
        """True when the connections to this address are slowed, broken or switched off."""
        _, proxy = self._find(address)
        return bool(proxy["toxics"]) or not proxy["enabled"]

    def clear(self, address: str) -> None:
        """Make the connections to this address normal again; every other address stays as it is.

        Raises:
            RefusedError: the address is not one of the managed ones.
            ShopError: it could not be done, or only partly.
        """
        name, proxy = self._find(address)
        for toxic in proxy["toxics"]:
            self._request("DELETE", f"/proxies/{name}/toxics/{toxic['name']}")
        if not proxy["enabled"]:
            self._request("PATCH", f"/proxies/{name}", json={"enabled": True})

    def _find(self, address: str) -> tuple[str, dict[str, Any]]:
        if address not in MANAGED_ADDRESSES:
            raise RefusedError("that address is not managed")
        port = address.rpartition(":")[2]
        found = [
            (name, proxy)
            for name, proxy in self._proxies().items()
            if str(proxy["listen"]).rpartition(":")[2] == port
        ]
        if len(found) != 1:
            raise ShopError(f"nothing can be said about the connections to {address}")
        return found[0]

    def _proxies(self) -> dict[str, dict[str, Any]]:
        # `Any`: Toxiproxy's JSON.
        proxies: dict[str, dict[str, Any]] = self._request("GET", "/proxies").json()
        return proxies

    def _request(self, method: str, path: str, json: dict[str, Any] | None = None) -> httpx.Response:
        token = self._token()
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            response = self._client.request(method, path, json=json, headers=headers)
        # ValueError: a token that is not ASCII, which the message of the error would repeat.
        except (httpx.HTTPError, ValueError) as exc:
            raise self._unanswered(type(exc).__name__) from None
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            raise self._rejected(response.status_code, method, path)
        return response

    # Without the request: its path names the proxy.
    def _unanswered(self, reason: str) -> ShopError:
        return ShopError(f"the connection control did not answer ({reason})")

    def _rejected(self, status: int, method: str, path: str) -> ShopError:
        return ShopError(f"the connection control answered {status}")
