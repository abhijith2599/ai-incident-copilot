"""Nothing in the running telemetry backends may name the fault proxy or the fault injector.

Needs the `demo` and `observability` profiles, with some traffic in the last hour.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import HttpUrl

from copilot.core.config import get_settings
from copilot.engine.telemetry.sources.timestamps import to_rfc3339, to_unix_ns

pytestmark = pytest.mark.integration

FORBIDDEN = ("toxi", "inject", "ground_truth")
APP_SERVICES = ("gateway", "orders", "payments", "inventory")
LOOKBACK = timedelta(hours=1)
SEARCH_DEPTH = 1000


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    with httpx.Client(timeout=60) as http_client:
        yield http_client


def base(url: HttpUrl) -> str:
    return str(url).rstrip("/")


def found_in(text: str) -> list[str]:
    return [word for word in FORBIDDEN if word in text.lower()]


def test_prometheus_series_are_clean(client: httpx.Client) -> None:
    params: dict[str, str | float] = {
        "match[]": '{service_name=~".+"}',
        "start": (datetime.now(UTC) - LOOKBACK).timestamp(),
    }
    response = client.get(
        f"{base(get_settings().prometheus_url)}/api/v1/series", params=params
    ).raise_for_status()
    assert response.json()["data"]
    assert found_in(response.text) == []


def test_loki_lines_and_labels_are_clean(client: httpx.Client) -> None:
    now = datetime.now(UTC)
    window = {"start": to_unix_ns(now - LOOKBACK), "end": to_unix_ns(now)}
    url = f"{base(get_settings().loki_url)}/loki/api/v1"
    names = client.get(f"{url}/label/service_name/values", params=window).raise_for_status().json()["data"]
    assert set(APP_SERVICES) <= set(names)
    query = f'{{service_name=~".+"}} |~ "(?i){"|".join(FORBIDDEN)}"'
    lines = client.get(f"{url}/query_range", params={"query": query, **window}).raise_for_status()
    assert lines.json()["data"]["result"] == []
    assert found_in(" ".join(names)) == []


@pytest.mark.parametrize("service", APP_SERVICES)
def test_jaeger_traces_are_clean(service: str, client: httpx.Client) -> None:
    now = datetime.now(UTC)
    params: dict[str, str | int] = {
        "query.serviceName": service,
        "query.startTimeMin": to_rfc3339(now - LOOKBACK),
        "query.startTimeMax": to_rfc3339(now),
        "query.searchDepth": SEARCH_DEPTH,
    }
    response = client.get(
        f"{base(get_settings().jaeger_url)}/api/v3/traces", params=params
    ).raise_for_status()
    assert found_in(response.text) == []
