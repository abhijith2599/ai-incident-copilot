"""The health of the gateway: the rule, the queries and what happens without an answer."""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
import yaml

from copilot.engine.telemetry.health import (
    MAX_MEDIAN_S,
    MIN_REQUESTS,
    HealthState,
    RouteHealth,
    RouteTraffic,
    judge,
)
from copilot.engine.telemetry.sources import PrometheusHealth, PrometheusSource
from copilot.engine.telemetry.sources.health import ERROR_RATE, MEDIAN, REQUEST_RATE
from scripts.check_infra_configs import REPO_ROOT

NOW = datetime(2026, 12, 1, 10, 1, tzinfo=UTC)
SINCE = NOW - timedelta(seconds=60)
BASE = "http://prometheus.test"
URL = f"{BASE}/api/v1/query"
PROMETHEUS = REPO_ROOT / "infra" / "prometheus"
Rates = dict[str, float]


def traffic(route: str = "/checkout", **changes: Any) -> RouteTraffic:
    return RouteTraffic(**{"route": route, "requests": 40, "error_share": 0.0, "median_s": 0.1} | changes)


@pytest.mark.parametrize(
    ("routes", "state", "worst"),
    [
        ([traffic()], HealthState.HEALTHY, "/checkout"),
        ([traffic(requests=MIN_REQUESTS)], HealthState.HEALTHY, "/checkout"),
        ([traffic(error_share=0.049, median_s=0.749)], HealthState.HEALTHY, "/checkout"),
        ([traffic(error_share=0.05)], HealthState.UNHEALTHY, "/checkout"),
        ([traffic(median_s=0.75)], HealthState.UNHEALTHY, "/checkout"),
        ([traffic(), traffic("/slow", median_s=2.0)], HealthState.UNHEALTHY, "/slow"),
        ([traffic("/slow", median_s=0.9), traffic("/bad", error_share=0.5)], HealthState.UNHEALTHY, "/bad"),
        ([], HealthState.UNCLEAR, None),
        ([traffic(requests=11)], HealthState.UNCLEAR, None),
        ([traffic(requests=11, error_share=1.0)], HealthState.UNCLEAR, "/checkout"),
        # Hanging checkouts are few, and the other route is fine: that is no recovery.
        ([traffic("/products"), traffic(requests=3, median_s=5.0)], HealthState.UNCLEAR, "/checkout"),
        ([traffic("/products"), traffic(requests=3)], HealthState.HEALTHY, "/products"),
    ],
)
def test_the_worst_route_with_enough_requests_decides(
    routes: list[RouteTraffic], state: HealthState, worst: str | None
) -> None:
    health = judge(routes, SINCE, NOW)

    assert (health.state, health.worst and health.worst.route) == (state, worst)


@pytest.mark.parametrize(
    ("state", "worst"), [("healthy", None), ("unhealthy", None), ("unavailable", traffic())]
)
def test_a_judgement_and_its_route_belong_together(state: str, worst: RouteTraffic | None) -> None:
    with pytest.raises(ValueError, match=r"route|measured"):
        RouteHealth(state=HealthState(state), since=SINCE, until=NOW, worst=worst)


def vector(rates: Rates) -> dict[str, Any]:
    samples = [
        {"metric": {"http_route": route}, "value": [NOW.timestamp(), str(value)]}
        for route, value in rates.items()
    ]
    return {"status": "success", "data": {"resultType": "vector", "result": samples}}


def serve(mock: respx.MockRouter, requests: Rates, errors: Rates, medians: Rates) -> None:
    for query, rates in ((REQUEST_RATE, requests), (ERROR_RATE, errors), (MEDIAN, medians)):
        params = {"query": query % "60s", "time": "2026-12-01T10:01:00.000000Z"}
        mock.get(URL, params=params).respond(json=vector(rates))


@pytest.fixture
def health(client: httpx.AsyncClient) -> PrometheusHealth:
    return PrometheusHealth(PrometheusSource(client, BASE), clock=lambda: NOW)


async def test_reads_requests_errors_and_the_median(
    health: PrometheusHealth, respx_mock: respx.MockRouter
) -> None:
    serve(
        respx_mock,
        {"/checkout": 0.5, "/products/{sku}": 1.5, "/idle": 0.0},
        {"/checkout": 0.25},
        {"/checkout": 0.6, "/products/{sku}": 0.05, "/idle": float("nan")},
    )

    found = await health.worst_route(SINCE)

    worst = RouteTraffic(route="/checkout", requests=30, error_share=0.5, median_s=0.6)
    assert found == RouteHealth(state=HealthState.UNHEALTHY, since=SINCE, until=NOW, worst=worst)


async def test_no_traffic_is_unclear(health: PrometheusHealth, respx_mock: respx.MockRouter) -> None:
    serve(respx_mock, {}, {}, {})

    assert (await health.worst_route(SINCE)).state is HealthState.UNCLEAR


async def test_requests_without_a_route_are_left_out(
    health: PrometheusHealth, respx_mock: respx.MockRouter
) -> None:
    serve(respx_mock, {"": 5.0, "/checkout": 0.5}, {"": 5.0}, {"": 9.0, "/checkout": 0.1})

    assert (await health.worst_route(SINCE)).state is HealthState.HEALTHY


async def test_requests_without_a_duration_are_no_answer(
    health: PrometheusHealth, respx_mock: respx.MockRouter
) -> None:
    serve(respx_mock, {"/checkout": 0.5}, {}, {})

    assert (await health.worst_route(SINCE)).state is HealthState.UNAVAILABLE


@pytest.mark.parametrize(
    "answer",
    [
        {"side_effect": httpx.ConnectError("refused")},
        {"side_effect": httpx.ReadTimeout("slow")},
        {"return_value": httpx.Response(503)},
        {"return_value": httpx.Response(200, text="not json")},
        {"return_value": httpx.Response(200, json={"status": "error", "errorType": "timeout"})},
    ],
)
async def test_without_prometheus_the_health_is_unavailable(
    health: PrometheusHealth, respx_mock: respx.MockRouter, answer: dict[str, Any]
) -> None:
    respx_mock.get(URL).mock(**answer)

    found = await health.worst_route(SINCE)

    assert found == RouteHealth(state=HealthState.UNAVAILABLE, since=SINCE, until=NOW)


@pytest.mark.parametrize("since", [NOW, NOW + timedelta(minutes=1)])
async def test_a_time_that_is_not_in_the_past_asks_nothing(health: PrometheusHealth, since: datetime) -> None:
    assert (await health.worst_route(since)).state is HealthState.UNCLEAR


def rule(name: str) -> str:
    text = (PROMETHEUS / "rules" / "gateway.rules.yml").read_text(encoding="utf-8")
    rules = {rule["alert"]: rule["expr"] for rule in yaml.safe_load(text)["groups"][0]["rules"]}
    return str(rules[name])


def test_the_queries_are_those_of_the_alerts() -> None:
    assert REQUEST_RATE % "2m" in rule("GatewayHighErrorRate")
    assert ERROR_RATE % "2m" in rule("GatewayHighErrorRate")
    assert REQUEST_RATE % "2m" in rule("GatewayHighLatency")
    assert MEDIAN % "2m" in rule("GatewayHighLatency")


def test_the_limits_fit_the_alerts() -> None:
    assert rule("GatewayHighLatency").endswith(f"> {MAX_MEDIAN_S}")
    # Requests per second over two minutes.
    assert f"> {MIN_REQUESTS / 120}" in rule("GatewayHighLatency")


def test_promtool_checks_the_queries_of_the_code() -> None:
    text = (PROMETHEUS / "tests" / "gateway.health.test.yml").read_text(encoding="utf-8")
    checked = [item["expr"] for item in yaml.safe_load(text)["tests"][0]["promql_expr_test"]]
    assert checked == [query % "60s" for query in (REQUEST_RATE, ERROR_RATE, MEDIAN)]
