"""The health of the gateway, read from Prometheus."""

import math
from collections.abc import Callable
from datetime import datetime
from typing import Final

from copilot.engine.telemetry.health import HealthState, RouteHealth, RouteTraffic, judge
from copilot.engine.telemetry.sources.errors import TelemetrySourceError, source_error
from copilot.engine.telemetry.sources.prometheus import PrometheusSource
from copilot.engine.telemetry.sources.timestamps import utc_now

ROUTE: Final = "http_route"
# The same series and grouping as in infra/prometheus/rules/gateway.rules.yml; a test compares them.
REQUEST_RATE: Final = (
    'sum by (http_route) (rate(http_server_request_duration_seconds_count{service_name="gateway"}[%s]))'
)
ERROR_RATE: Final = (
    "sum by (http_route) (rate(http_server_request_duration_seconds_count"
    '{service_name="gateway", http_response_status_code=~"5.."}[%s]))'
)
MEDIAN: Final = (
    "histogram_quantile(0.5, sum by (http_route, le) "
    '(rate(http_server_request_duration_seconds_bucket{service_name="gateway"}[%s])))'
)


class PrometheusHealth:
    """A `Health` on the metrics that the gateway's alerts use."""

    def __init__(self, prometheus: PrometheusSource, clock: Callable[[], datetime] = utc_now) -> None:
        """Ask `prometheus`; its client sets the timeout."""
        self._prometheus = prometheus
        self._clock = clock

    async def worst_route(self, since: datetime) -> RouteHealth:
        """See `Health.worst_route`."""
        now = self._clock()
        seconds = int((now - since).total_seconds())
        if seconds < 1:
            return RouteHealth(state=HealthState.UNCLEAR, since=since, until=now)
        try:
            return judge(await self._routes(seconds, now), since, now)
        except TelemetrySourceError:  # logged where it was raised
            return RouteHealth(state=HealthState.UNAVAILABLE, since=since, until=now)

    async def _routes(self, seconds: int, now: datetime) -> list[RouteTraffic]:
        requests = await self._by_route(REQUEST_RATE, seconds, now)
        errors = await self._by_route(ERROR_RATE, seconds, now)
        medians = await self._by_route(MEDIAN, seconds, now)
        routes = []
        for route, rate in requests.items():
            if rate <= 0:
                continue
            if route not in medians:
                raise source_error("prometheus", "a route has requests but no durations")
            routes.append(
                RouteTraffic(
                    route=route,
                    requests=round(rate * seconds),
                    error_share=min(errors.get(route, 0.0) / rate, 1.0),
                    median_s=medians[route],
                )
            )
        return routes

    async def _by_route(self, query: str, seconds: int, now: datetime) -> dict[str, float]:
        samples = await self._prometheus.instant(query % f"{seconds}s", now)
        # Requests to an unknown path have no route; the shop's customers make none.
        return {
            sample.labels[ROUTE]: sample.value
            for sample in samples
            if sample.labels.get(ROUTE) and math.isfinite(sample.value)
        }
