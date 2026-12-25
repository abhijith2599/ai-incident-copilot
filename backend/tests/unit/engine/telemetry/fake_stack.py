"""All telemetry backends of a small incident, served by respx, plus a real deploy repo."""

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import respx

from copilot.core.config import Settings
from copilot.engine.telemetry.sources.timestamps import to_unix_ns
from tests.unit.engine.telemetry.sources.deploy_repo import Repo
from tests.unit.engine.telemetry.sources.fake_loki import Entry, FakeLoki

TRACE = "0af7651916cd43dd8448eb211c80319c"
ROOT, CHILD = "b7ad6b7169203331", "00f067aa0ba902b7"
TRACED_SERVICES = ("gateway", "orders")
SAMPLES = 2
STILL_FIRING = "0001-01-01T00:00:00Z"  # Go's zero time
_SERVICE = re.compile(r'service_name="([^"]+)"')
_NO_TRACES = {"error": {"httpCode": 404, "message": "No traces found"}}

# Raw backend JSON is untyped, hence Any below.


class FakeStack:
    """Backends of an incident whose fault starts at `injected_at` and whose alert fires a minute later.

    A backend listed in `down` answers 500; one in `flaky` does so the first time it sees each request.
    """

    def __init__(self, injected_at: datetime, repo_path: Path, router: respx.MockRouter) -> None:
        self.injected_at = injected_at
        self.alert_at = injected_at + timedelta(minutes=1)
        self.alerts = [raw_alert(self.alert_at)]
        self.settings = Settings(deploy_repo=repo_path)
        self.down: set[str] = set()
        self.flaky: set[str] = set()
        self.empty: set[str] = set()  # of "prometheus" and "jaeger"; clear `loki.entries` for Loki
        self._seen: set[str] = set()
        self.failing_series: tuple[str, str] | None = None  # (service, text in the PromQL)
        self.loki = FakeLoki(
            [Entry(to_unix_ns(injected_at), "checkout failed", (("severity_text", "error"),))]
        )
        self.repo = Repo(repo_path)
        self.prometheus = router.get(f"{self.settings.prometheus_url}api/v1/query_range")
        self.jaeger = router.get(f"{self.settings.jaeger_url}api/v3/traces")
        self.prometheus.side_effect = self._answer("prometheus", self._metrics)
        self.jaeger.side_effect = self._answer("jaeger", self._traces)
        logs = router.get(f"{self.settings.loki_url}loki/api/v1/query_range")
        logs.side_effect = self._answer("loki", self.loki)
        self.alertmanager = router.get(f"{self.settings.alertmanager_url}api/v2/alerts")
        self.alertmanager.side_effect = self._answer("alertmanager", self._alerts)

    def deploy_twice(self) -> tuple[str, str]:
        """A first deploy and a second one that changes a line; return both shas."""
        first = self.repo.commit("rate = 1\n", "release: baseline")
        second = self.repo.commit("rate = 2\n", "refactor rounding helper")
        self.repo.deploy("payments/1", first, None, self.injected_at - timedelta(minutes=20))
        self.repo.deploy("payments/2", second, first, self.injected_at - timedelta(minutes=2))
        return first, second

    def _answer(self, name: str, handler: Any) -> Any:
        def respond(request: httpx.Request) -> httpx.Response:
            first_time = str(request.url) not in self._seen
            self._seen.add(str(request.url))
            if name in self.down or (name in self.flaky and first_time):
                return httpx.Response(500)
            answer: httpx.Response = handler(request)
            return answer

        return respond

    def _metrics(self, request: httpx.Request) -> httpx.Response:
        promql = request.url.params["query"]
        match = _SERVICE.search(promql)
        assert match is not None
        if self.failing_series and match[1] == self.failing_series[0] and self.failing_series[1] in promql:
            return httpx.Response(422, json={"status": "error", "errorType": "execution"})
        at = self.injected_at.timestamp()
        values = [[at - 30 * n, "0.5"] for n in range(SAMPLES, 0, -1)]
        series = [] if "prometheus" in self.empty else [{"metric": {}, "values": values}]
        data = {"resultType": "matrix", "result": series}
        return httpx.Response(200, json={"status": "success", "data": data})

    def _traces(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        start = datetime.fromisoformat(params["query.startTimeMin"])
        end = datetime.fromisoformat(params["query.startTimeMax"])
        # Jaeger returns the whole trace for each service in it, and includes both ends of the range.
        traced = params["query.serviceName"] in TRACED_SERVICES and "jaeger" not in self.empty
        if not traced or not start <= self.injected_at <= end:
            return httpx.Response(404, json=_NO_TRACES)
        groups = [self._spans("gateway", ROOT, None), self._spans("orders", CHILD, ROOT)]
        return httpx.Response(200, json={"result": {"resourceSpans": groups}})

    def _spans(self, service: str, span_id: str, parent: str | None) -> dict[str, Any]:
        start_ns = to_unix_ns(self.injected_at)
        span = {
            "traceId": TRACE,
            "spanId": span_id,
            "parentSpanId": parent or "",
            "name": "POST",
            "startTimeUnixNano": str(start_ns),
            "endTimeUnixNano": str(start_ns + 5_000_000),
            "status": {"code": 2},
        }
        resource = {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]}
        return {"resource": resource, "scopeSpans": [{"spans": [span]}]}

    def _alerts(self, _request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=self.alerts)


def raw_alert(
    starts_at: datetime, service: str = "gateway", ends_at: str = STILL_FIRING, fingerprint: str = "a1b2"
) -> dict[str, Any]:
    return {
        "fingerprint": fingerprint,
        "labels": {"alertname": "GatewayHighErrorRate", "service": service, "severity": "page"},
        "startsAt": starts_at.isoformat(),
        "endsAt": ends_at,
    }
