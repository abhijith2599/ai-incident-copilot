"""What the telemetry backends say about traffic and alerts, asked before and during a recording."""

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final

import httpx

from fault_injector.constants import ALERTMANAGER_URL, LOKI_URL, PROMETHEUS_URL
from fault_injector.errors import InjectorError

TIMEOUT_S: Final = 15.0
BUCKET_S: Final = 30
MAX_GAP_S: Final = 60
# Lines need some seconds to reach Loki, so the end of the range may look empty.
INGEST_DELAY_S: Final = 30
CHECKOUTS: Final = (
    'http_server_request_duration_seconds_bucket{service_name="gateway", http_route="/checkout"}'
)
REQUESTS: Final = f'sum(count_over_time({{service_name="gateway"}} |= "request" [{BUCKET_S}s]))'


class Telemetry:
    """Read-only queries against Loki, Prometheus and Alertmanager."""

    def __init__(self, timeout_s: float = TIMEOUT_S) -> None:
        """Open a client; a corporate HTTP proxy in the environment is ignored."""
        self._client = httpx.Client(timeout=timeout_s, trust_env=False)

    def longest_silence_s(self, start: datetime, end: datetime) -> float:
        """Return the longest time without a gateway request, to the resolution of one bucket."""
        first, last = int(start.timestamp()), int(end.timestamp()) - INGEST_DELAY_S
        params = {"query": REQUESTS, "start": str(first), "end": str(last), "step": f"{BUCKET_S}s"}
        series = self._get(f"{LOKI_URL}/loki/api/v1/query_range", params)["data"]["result"]
        # A point covers the bucket that ends at its time, and an empty bucket has no point.
        times = sorted(float(moment) for moment, _ in series[0]["values"]) if series else []
        silences = [later - earlier for earlier, later in zip([first, *times], [*times, last], strict=True)]
        return max(max(silences) - BUCKET_S, 0)

    def checkout_p95_ms(self, start: datetime, end: datetime) -> float:
        """Return the 95th percentile of the checkout duration at the gateway."""
        rate = f"rate({CHECKOUTS}[{max(int((end - start).total_seconds()), 1)}s])"
        query = f"histogram_quantile(0.95, sum by (le) ({rate})) * 1000"
        params = {"query": query, "time": str(end.timestamp())}
        result = self._get(f"{PROMETHEUS_URL}/api/v1/query", params)["data"]["result"]
        value = float(result[0]["value"][1]) if result else math.nan
        if math.isnan(value):
            raise InjectorError("there is no checkout latency")
        return value

    def alerts_since(self, start: datetime, end: datetime, *, pending: bool = False) -> list[str]:
        """Return the alerts that fired, or with `pending` were also about to fire, in the range."""
        seconds = max(int((end - start).total_seconds()), 1)
        states = "pending|firing" if pending else "firing"
        query = f'count by (alertname) (count_over_time(ALERTS{{alertstate=~"{states}"}}[{seconds}s]))'
        params = {"query": query, "time": str(end.timestamp())}
        result = self._get(f"{PROMETHEUS_URL}/api/v1/query", params)["data"]["result"]
        return sorted(series["metric"]["alertname"] for series in result)

    def alert_firing_since(self, moment: datetime) -> tuple[datetime, str] | None:
        """Return start and symptom of the first active gateway alert that began at `moment` or later."""
        params = {"active": "true", "filter": 'service="gateway"'}
        alerts = self._get(f"{ALERTMANAGER_URL}/api/v2/alerts", params)
        found = [
            (datetime.fromisoformat(alert["startsAt"]).astimezone(UTC), str(alert["labels"]["symptom"]))
            for alert in alerts
        ]
        return min((alert for alert in found if alert[0] >= moment), default=None)

    def _get(self, url: str, params: Mapping[str, str]) -> Any:  # untyped JSON
        try:
            response = self._client.get(url, params=dict(params))
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise InjectorError(f"{url} did not answer ({type(exc).__name__})") from exc
