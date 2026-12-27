"""Serve a scenario from faked HTTP backends and a faked deploy repository."""

import json
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

import httpx
import respx

from copilot.core.config import Settings
from copilot.engine.telemetry import Alert, DeployMarker, MetricPoint, Span
from copilot.engine.telemetry.live.coverage import COLLECTING
from copilot.engine.telemetry.live.provider import DEADLINE_S, LiveProvider
from copilot.engine.telemetry.metric_queries import load_metric_queries, render
from copilot.engine.telemetry.sources import GitTagDeploySource, TelemetrySources
from copilot.engine.telemetry.sources.errors import source_error
from copilot.engine.telemetry.sources.prometheus import FIRING
from copilot.engine.telemetry.sources.timestamps import EPOCH, to_unix_ns
from tests.unit.engine.telemetry.contract.fake_logql import loki_answer
from tests.unit.engine.telemetry.contract.scenario import END, SERVICES, Scenario

NO_TRACES: Final = {"error": {"httpCode": 404, "message": "No traces found"}}
Handler = Callable[[httpx.Request], httpx.Response]


def live_provider(
    scenario: Scenario,
    router: respx.MockRouter,
    client: httpx.AsyncClient,
    down: frozenset[str] = frozenset(),
    deadline_s: float = DEADLINE_S,
) -> LiveProvider:
    """A provider whose clock stands at the end of the scenario; `down` names the sources that fail."""
    settings = Settings()
    router.reset()
    backends: dict[str, tuple[Any, Handler]] = {
        "metrics": (settings.prometheus_url, lambda request: _metrics(scenario, settings, request)),
        "logs": (settings.loki_url, lambda request: loki_answer(scenario, request)),
        "spans": (settings.jaeger_url, lambda request: _traces(scenario.spans, request)),
        "alerts": (
            settings.alertmanager_url,
            lambda _: httpx.Response(200, json=[_alert(a) for a in scenario.alerts if a.ends_at is None]),
        ),
    }
    for name, (url, answer) in backends.items():
        route = router.get(url__startswith=str(url), name=name)
        route.side_effect = httpx.ConnectError(f"refused by {url}") if name in down else answer
    real = TelemetrySources.from_settings(settings, client)
    sources = replace(real, deploys=FakeDeployRepo(scenario, "deploys" in down))
    return LiveProvider(sources, SERVICES, clock=lambda: END, deadline_s=deadline_s)


def intercept(router: respx.MockRouter, source: str, wrap: Callable[[Handler, httpx.Request], Any]) -> None:
    """Put `wrap` between the provider and the fake backend of `source`; it may answer itself or pass on."""
    route = router.routes[source]
    inner: Any = route.side_effect
    route.side_effect = lambda request: wrap(inner, request)


class FakeDeployRepo(GitTagDeploySource):
    """Answers the two git commands from the scenario; `test_deploys.py` runs them on a real repository."""

    def __init__(self, scenario: Scenario, is_down: bool) -> None:
        super().__init__(Path("unused"))
        self._scenario = scenario
        self._is_down = is_down

    async def _git(self, command: str, *args: str) -> bytes:
        if self._is_down:
            raise source_error("deploys", "git exited with 128")
        if command == "for-each-ref":
            return "\n".join(map(_tag, self._scenario.deploys)).encode()
        change = tuple(args[args.index("--end-of-options") + 1 : -1])
        assert change in {(d.previous_sha, d.commit_sha) for d in self._scenario.deploys}
        return self._scenario.diff.encode()


def _tag(marker: DeployMarker) -> str:
    fields = marker.model_dump(mode="json", exclude={"commit_sha", "message"}) | {"sha": marker.commit_sha}
    return "\0".join(["refs/tags/deploy/x", marker.commit_sha, marker.message, json.dumps(fields)]) + "\0"


def _metrics(scenario: Scenario, settings: Settings, request: httpx.Request) -> httpx.Response:
    params = request.url.params
    templates = load_metric_queries(settings.metric_queries_file)
    series = {render(templates[metric], service): p for (service, metric), p in scenario.metrics.items()}
    lookback = re.fullmatch(r"present_over_time\(\((.*)\)\[\d+m:1m\]\)", params["query"], re.DOTALL)
    start, end = (datetime.fromisoformat(params[name]) for name in ("start", "end"))
    grid = _grid((start, end), int(params["step"]))
    if params["query"] == FIRING:
        return _matrix(
            [(a.labels, [[t.timestamp(), "1"] for t in grid if _fires(a, t)]) for a in scenario.alerts]
        )
    if params["query"] == COLLECTING:
        values = [[t.timestamp(), "1"] for t in grid if _is_up(scenario, t)]
    elif lookback is not None:
        values = [[start.timestamp(), "1"]] if lookback[1] in series else []
    else:
        values = _samples(series.get(params["query"], []), grid)
    return _matrix([({}, values)])


def _matrix(series: list[tuple[dict[str, str], list[list[Any]]]]) -> httpx.Response:
    result = [{"metric": labels, "values": values} for labels, values in series if values]
    return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": result}})


def _fires(alert: Alert, moment: datetime) -> bool:
    return alert.starts_at <= moment <= END and (alert.ends_at is None or moment < alert.ends_at)


def _is_up(scenario: Scenario, moment: datetime) -> bool:
    return scenario.outage is None or not scenario.outage.start <= moment < scenario.outage.end


def _grid(span: tuple[datetime, datetime], step_s: int) -> list[datetime]:
    """Like Prometheus, evaluate at `start + n * step` with `end` included."""
    count = (span[1] - span[0]) // timedelta(seconds=step_s)
    return [span[0] + timedelta(seconds=step_s * n) for n in range(count + 1)]


def _samples(points: list[MetricPoint], times: list[datetime]) -> list[list[Any]]:
    known = {point.ts: point.value for point in points}
    return [[at.timestamp(), str(known[at])] for at in times if at in known]


def _traces(spans: list[Span], request: httpx.Request) -> httpx.Response:
    params = request.url.params
    by_trace: dict[str, list[Span]] = defaultdict(list)
    for span in spans:
        by_trace[span.trace_id].append(span)
    trace_id = request.url.path.rpartition("/")[2]
    if trace_id != "traces":
        found = [by_trace[trace_id]] if trace_id in by_trace else []
    else:
        matching = [trace for trace in by_trace.values() if any(_is_hit(span, params) for span in trace)]
        newest = sorted(matching, key=lambda trace: trace[0].start, reverse=True)
        found = newest[: int(params["query.searchDepth"])]
    if not found:
        return httpx.Response(404, json=NO_TRACES)
    return httpx.Response(200, json={"result": {"resourceSpans": [_otlp(s) for t in found for s in t]}})


def _is_hit(span: Span, params: Mapping[str, str]) -> bool:
    """Jaeger compares every filter with one and the same span, and both ends of the range are included."""
    start, end = (datetime.fromisoformat(params[f"query.startTime{name}"]) for name in ("Min", "Max"))
    shortest = float(params.get("query.durationMin", "0ms").removesuffix("ms"))
    wants_error = params.get("query.attributes") == '{"error":"true"}'
    is_long = span.duration_ms >= shortest
    return start <= span.start <= end and is_long and (span.error or not wants_error)


def _otlp(span: Span) -> dict[str, Any]:
    start = to_unix_ns(span.start)
    raw = {
        "traceId": span.trace_id,
        "spanId": span.span_id,
        "parentSpanId": span.parent_span_id or "",
        "name": span.operation,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(start + round(span.duration_ms * 1e6)),
        "attributes": [_attribute(key, value) for key, value in span.attributes.items()],
        "status": {"code": 2 if span.error else 0},
    }
    resource = {"attributes": [_attribute("service.name", span.service)]}
    return {"resource": resource, "scopeSpans": [{"spans": [raw]}]}


def _attribute(key: str, value: object) -> dict[str, Any]:
    typed = {"intValue": str(value)} if isinstance(value, int) else {"stringValue": value}
    return {"key": key, "value": typed}


def _alert(alert: Alert) -> dict[str, Any]:
    ends_at = (alert.ends_at or EPOCH).isoformat()
    starts_at = alert.starts_at.isoformat()
    return {
        "fingerprint": alert.fingerprint,
        "labels": alert.labels,
        "startsAt": starts_at,
        "endsAt": ends_at,
    }
