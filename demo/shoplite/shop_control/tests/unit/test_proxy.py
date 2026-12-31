import logging

import httpx
import pytest
import respx

from shop_control.errors import RefusedError, ShopError
from shop_control.proxy import ProxyClient

BASE = "http://127.0.0.1:8474"
TOKEN = "5ec2e70123456789"  # noqa: S105 - made up
ADDRESS = "inventory-upstream:18204"
SLOW = {"listen": "[::]:18204", "enabled": True, "toxics": [{"name": "latency"}]}
ALSO_SLOW = {"listen": "[::]:18102", "enabled": False, "toxics": [{"name": "latency"}]}


def _serve(**overrides: object) -> None:
    proxies = {"payments_to_inventory": {**SLOW, **overrides}, "gateway_to_orders": ALSO_SLOW}
    respx.get(f"{BASE}/proxies").respond(200, json=proxies)


@respx.mock
def test_only_the_proxy_behind_the_address_is_cleared() -> None:
    _serve(enabled=False)
    respx.route(method__in=["DELETE", "PATCH", "POST"]).respond(200, json={})
    ProxyClient().clear(ADDRESS)
    changes = [(c.request.method, c.request.url.path) for c in respx.calls if c.request.method != "GET"]
    assert changes == [
        ("DELETE", "/proxies/payments_to_inventory/toxics/latency"),
        ("PATCH", "/proxies/payments_to_inventory"),
    ]


@respx.mock
def test_altered_says_so_for_toxics_and_for_a_disabled_proxy() -> None:
    _serve()
    client = ProxyClient()
    assert client.is_altered(ADDRESS)
    assert client.is_altered("orders-upstream:18102")
    _serve(toxics=[])
    assert not client.is_altered(ADDRESS)
    _serve(toxics=[], enabled=False)
    assert client.is_altered(ADDRESS)


@pytest.mark.parametrize("address", ["inventory-upstream:9999", "evil-host:18204", "payments_to_inventory"])
@respx.mock
def test_an_unmanaged_address_is_refused_before_anything_is_asked(address: str) -> None:
    with pytest.raises(RefusedError):
        ProxyClient().clear(address)
    assert not respx.calls


@pytest.mark.parametrize(
    "failure", [httpx.Response(500), httpx.Response(401), httpx.ConnectError("refused by toxiproxy")]
)
@respx.mock
def test_no_error_names_a_proxy_the_server_or_the_token(
    failure: httpx.Response | Exception, caplog: pytest.LogCaptureFixture
) -> None:
    _serve()
    route = respx.delete(url__startswith=f"{BASE}/proxies/")
    if isinstance(failure, Exception):
        route.mock(side_effect=failure)
    else:
        route.mock(return_value=failure)
    with caplog.at_level(logging.DEBUG, logger="shop_control"), pytest.raises(ShopError) as caught:
        ProxyClient(lambda: TOKEN).clear(ADDRESS)
    error = caught.value
    said = f"{error} {error!r} {error.__cause__} {caplog.text}".lower()
    assert not [word for word in ("toxi", "proxy", "payments_to", TOKEN, "latency") if word in said]
    assert error.__context__ is None or error.__suppress_context__


@respx.mock
def test_the_token_is_sent_when_there_is_one_and_read_before_each_call() -> None:
    _serve()
    tokens = [None, TOKEN]
    client = ProxyClient(lambda: tokens.pop(0))
    client.is_altered(ADDRESS)
    client.is_altered(ADDRESS)
    first, second = (call.request.headers.get("Authorization") for call in respx.calls)
    assert (first, second) == (None, f"Bearer {TOKEN}")


@respx.mock
def test_a_token_that_cannot_be_sent_is_not_repeated() -> None:
    with pytest.raises(ShopError) as caught:
        ProxyClient(lambda: "sécret-token").is_altered(ADDRESS)
    assert "cret" not in str(caught.value)
