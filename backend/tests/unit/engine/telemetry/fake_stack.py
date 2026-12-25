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
_SERVICE = re.compile(r'service_name="([^"]+)"')
_NO_TRACES = {"error": {"httpCode": 404, "message": "No traces found"}}

# Raw backend JSON is untyped, hence Any below.


class FakeStack:
    """Backends of an incident at `started_at`; list one in `down` to make it answer 500."""

    def __init__(self, started_at: datetime, repo_path: Path, router: respx.MockRouter) -> None:
        self.started_at = started_at
        self.settings = Settings(deploy_repo=repo_path)
        self.down: set[str] = set()
        self.failing_series: tuple[str, str] | None = None  # (service, text in the PromQL)
        self.loki = FakeLoki(
            [Entry(to_unix_ns(started_at), "checkout failed", (("severity_text", "error"),))]
        )
        self.repo = Repo(repo_path)
        self.prometheus = router.get(f"{self.settings.prometheus_url}api/v1/query_range")
        self.jaeger = router.get(f"{self.settings.jaeger_url}api/v3/traces")
        self.prometheus.side_effect = self._answer("prometheus", self._metrics)
        self.jaeger.side_effect = self._answer("jaeger", self._traces)
        logs = router.get(f"{self.settings.loki_url}loki/api/v1/query_range")
        logs.side_effect = self._answer("loki", self.loki)
        alerts = router.get(f"{self.settings.alertmanager_url}api/v2/alerts")
        alerts.side_effect = self._answer("alertmanager", self._alerts)

    def deploy_twice(self) -> tuple[str, str]:
        """A first deploy and a second one that changes a line; return both shas."""
        first = self.repo.commit("rate = 1\n", "release: baseline")
        second = self.repo.commit("rate = 2\n", "refactor rounding helper")
        self.repo.deploy("payments/1", first, None, self.started_at - timedelta(minutes=20))
        self.repo.deploy("payments/2", second, first, self.started_at - timedelta(minutes=2))
        return first, second

    def _answer(self, name: str, handler: Any) -> Any:
        def respond(request: httpx.Request) -> httpx.Response:
            answer: httpx.Response = httpx.Response(500) if name in self.down else handler(request)
            return answer

        return respond

    def _metrics(self, request: httpx.Request) -> httpx.Response:
        promql = request.url.params["query"]
        match = _SERVICE.search(promql)
        assert match is not None
        if self.failing_series and match[1] == self.failing_series[0] and self.failing_series[1] in promql:
            return httpx.Response(422, json={"status": "error", "errorType": "execution"})
        at = self.started_at.timestamp()
        values = [[at - 30 * n, "0.5"] for n in range(SAMPLES, 0, -1)]
        data = {"resultType": "matrix", "result": [{"metric": {}, "values": values}]}
        return httpx.Response(200, json={"status": "success", "data": data})

    def _traces(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        start = datetime.fromisoformat(params["query.startTimeMin"])
        end = datetime.fromisoformat(params["query.startTimeMax"])
        # Jaeger returns the whole trace for each service in it, and includes both ends of the range.
        if params["query.serviceName"] not in TRACED_SERVICES or not start <= self.started_at <= end:
            return httpx.Response(404, json=_NO_TRACES)
        groups = [self._spans("gateway", ROOT, None), self._spans("orders", CHILD, ROOT)]
        return httpx.Response(200, json={"result": {"resourceSpans": groups}})

    def _spans(self, service: str, span_id: str, parent: str | None) -> dict[str, Any]:
        start_ns = to_unix_ns(self.started_at)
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
        alert = {
            "fingerprint": "a1b2",
            "labels": {"alertname": "GatewayHighErrorRate", "service": "gateway", "severity": "page"},
            "startsAt": (self.started_at + timedelta(minutes=1)).isoformat(),
            "endsAt": (self.started_at + timedelta(days=1)).isoformat(),
        }
        return httpx.Response(200, json=[alert])
