import json

import httpx
import pytest
import respx

from fault_injector.errors import InjectorError
from fault_injector.toxiproxy import ToxiproxyClient

BASE = "http://127.0.0.1:8474"


@respx.mock
def test_add_latency_posts_the_toxic() -> None:
    route = respx.post(f"{BASE}/proxies/payments_to_inventory/toxics").respond(200, json={})
    ToxiproxyClient().add_latency("payments_to_inventory", 800, 100)
    assert json.loads(route.calls.last.request.content) == {
        "name": "latency",
        "type": "latency",
        "stream": "downstream",
        "toxicity": 1.0,
        "attributes": {"latency": 800, "jitter": 100},
    }


@respx.mock
def test_altered_proxies_lists_toxic_and_disabled_ones() -> None:
    proxies = {
        "a": {"enabled": True, "toxics": []},
        "b": {"enabled": True, "toxics": [{"name": "latency"}]},
        "c": {"enabled": False, "toxics": []},
    }
    respx.get(f"{BASE}/proxies").respond(200, json=proxies)
    assert ToxiproxyClient().altered_proxies() == ["b", "c"]


@respx.mock
def test_http_errors_become_injector_errors() -> None:
    respx.post(f"{BASE}/reset").respond(500)
    with pytest.raises(InjectorError, match="500"):
        ToxiproxyClient().reset()
    respx.post(f"{BASE}/reset").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(InjectorError, match="did not answer"):
        ToxiproxyClient().reset()
