import base64
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from copilot.engine.telemetry.models import TimeWindow
from copilot.engine.telemetry.sources import Fetched, JaegerSource, TelemetrySourceError

BASE = "http://jaeger.test"
URL = f"{BASE}/api/v3/traces"
# Two real traces, one product read and one checkout, recorded from the running stack.
RECORDED = Path(__file__).resolve().parents[6] / "infra" / "jaeger" / "sample-v3-traces.json"
START_NS = 1_796_119_200 * 10**9
TRACE = "0af7651916cd43dd8448eb211c80319c"
ROOT, CHILD = "b7ad6b7169203331", "00f067aa0ba902b7"

# Raw OTLP JSON is untyped, hence Any below.


def otlp_span(trace_id: str = TRACE, span_id: str = ROOT, **extra: Any) -> dict[str, Any]:
    return {
        "traceId": trace_id,
        "spanId": span_id,
        "name": "POST /checkout",
        "kind": 2,
        "startTimeUnixNano": str(START_NS + 1_500),
        "endTimeUnixNano": str(START_NS + 12_346_500),
        **extra,
    }


def body(**spans_by_service: list[dict[str, Any]]) -> dict[str, Any]:
    groups = [
        {
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
            "scopeSpans": [{"scope": {}, "spans": spans}],
        }
        for service, spans in spans_by_service.items()
    ]
    return {"result": {"resourceSpans": groups}}


@pytest.fixture
def source(client: httpx.AsyncClient) -> JaegerSource:
    return JaegerSource(client, BASE)


async def test_jaeger_flattens_spans_with_service_and_parent(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    child = otlp_span(span_id=CHILD, parentSpanId=ROOT)
    respx_mock.get(URL).respond(json=body(gateway=[otlp_span()], orders=[child]))
    fetched = await source.spans("gateway", window, 10)
    assert [(s.service, s.span_id, s.parent_span_id) for s in fetched.items] == [
        ("gateway", ROOT, None),
        ("orders", CHILD, ROOT),
    ]
    assert not fetched.truncated


async def test_jaeger_parses_a_recorded_response(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(content=RECORDED.read_bytes())
    spans = (await source.spans("gateway", window, 10)).items
    assert len(spans) == 51
    roots = {(span.service, span.operation) for span in spans if span.parent_span_id is None}
    assert roots == {("gateway", "GET /products/{sku}"), ("gateway", "POST /checkout")}
    assert {span.service for span in spans} == {"gateway", "orders", "payments", "inventory"}
    assert {span.parent_span_id for span in spans} - {None} <= {span.span_id for span in spans}


async def test_jaeger_converts_ns_times_exactly(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json=body(gateway=[otlp_span()]))
    span = (await source.spans("gateway", window, 10)).items[0]
    assert span.start == window.start + timedelta(microseconds=1)
    assert span.duration_ms == 12.345


async def test_jaeger_sends_window_and_one_extra_trace(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.get(URL).respond(json=body())
    await source.spans("gateway", window, 10)
    assert dict(route.calls.last.request.url.params) == {
        "query.serviceName": "gateway",
        "query.startTimeMin": "2026-12-01T10:00:00.000000Z",
        "query.startTimeMax": "2026-12-01T11:00:00.000000Z",
        "query.searchDepth": "11",
    }


@pytest.mark.parametrize(
    ("status", "error"),
    [
        ({"code": 2}, True),
        ({"code": "STATUS_CODE_ERROR", "message": "boom"}, True),
        ({"code": 1}, False),
        ({}, False),
    ],
)
async def test_jaeger_marks_error_spans(
    status: dict[str, Any],
    error: bool,
    source: JaegerSource,
    window: TimeWindow,
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.get(URL).respond(json=body(gateway=[otlp_span(status=status)]))
    assert (await source.spans("gateway", window, 10)).items[0].error is error


async def test_jaeger_decodes_attribute_types(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    attributes = [
        {"key": "http.response.status_code", "value": {"intValue": "502"}},
        {"key": "retried", "value": {"boolValue": False}},
        {"key": "ratio", "value": {"doubleValue": 0.5}},
        {"key": "tags", "value": {"arrayValue": {"values": [{"stringValue": "a"}, {"intValue": 1}]}}},
        {"key": "nested", "value": {"kvlistValue": {"values": [{"key": "k", "value": {"intValue": "1"}}]}}},
        {"key": "unset", "value": {}},
    ]
    respx_mock.get(URL).respond(json=body(gateway=[otlp_span(attributes=attributes)]))
    assert (await source.spans("gateway", window, 10)).items[0].attributes == {
        "http.response.status_code": 502,
        "retried": False,
        "ratio": 0.5,
        "tags": ["a", 1],
        "nested": {"k": 1},
        "unset": None,
    }


async def test_jaeger_accepts_base64_ids(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    encoded = [base64.b64encode(bytes.fromhex(value)).decode() for value in (TRACE, CHILD, ROOT)]
    span = otlp_span(encoded[0], encoded[1], parentSpanId=encoded[2])
    respx_mock.get(URL).respond(json=body(gateway=[span]))
    found = (await source.spans("gateway", window, 10)).items[0]
    assert (found.trace_id, found.span_id, found.parent_span_id) == (TRACE, CHILD, ROOT)


@pytest.mark.parametrize("parent", ["", "0" * 16])
async def test_jaeger_blank_parent_means_root(
    parent: str, source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json=body(gateway=[otlp_span(parentSpanId=parent)]))
    assert (await source.spans("gateway", window, 10)).items[0].parent_span_id is None


@pytest.mark.parametrize(("limit", "truncated"), [(3, False), (2, True)])
async def test_jaeger_caps_whole_traces(
    limit: int,
    truncated: bool,
    source: JaegerSource,
    window: TimeWindow,
    respx_mock: respx.MockRouter,
) -> None:
    traces = [str(i) * 32 for i in range(1, 4)]
    spans = {service: [otlp_span(trace) for trace in traces] for service in ("gateway", "orders")}
    respx_mock.get(URL).respond(json=body(**spans))
    fetched = await source.spans("gateway", window, limit)
    assert {span.trace_id for span in fetched.items} == set(traces[:limit])
    assert len(fetched.items) == limit * 2
    assert fetched.truncated is truncated


async def test_jaeger_no_traces_404_is_an_empty_result(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(404, json={"error": {"httpCode": 404, "message": "No traces found"}})
    assert await source.spans("gateway", window, 10) == Fetched([])


async def test_jaeger_malformed_id_raises(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(json=body(gateway=[otlp_span("not-an-id")]))
    with pytest.raises(TelemetrySourceError, match="unexpected response body"):
        await source.spans("gateway", window, 10)


async def test_jaeger_rejects_bad_arguments(source: JaegerSource, window: TimeWindow) -> None:
    with pytest.raises(ValueError, match="invalid service name"):
        await source.spans("a&query.searchDepth=1", window, 10)
    with pytest.raises(ValueError, match="limit"):
        await source.spans("gateway", window, 0)
