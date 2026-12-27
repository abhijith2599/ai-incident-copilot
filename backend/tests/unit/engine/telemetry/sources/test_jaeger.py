import base64
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from copilot.engine.telemetry.models import TimeWindow, TraceQuery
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


async def test_jaeger_search_passes_filters_and_no_service(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.get(URL).respond(json=body(gateway=[otlp_span()]))
    await source.search(window, 10, TraceQuery(min_duration_ms=250, errors_only=True))
    params = route.calls.last.request.url.params
    assert params["query.durationMin"] == "250ms"
    assert params["query.attributes"] == '{"error":"true"}'
    assert (params["query.searchDepth"], "query.serviceName" in params) == ("11", False)
    await source.search(window, 10, TraceQuery())
    assert "query.durationMin" not in route.calls.last.request.url.params


async def test_jaeger_reads_one_trace(source: JaegerSource, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(f"{URL}/{TRACE}").respond(json=body(gateway=[otlp_span()]))
    assert [span.span_id for span in await source.trace(TRACE)] == [ROOT]
    missing = {"error": {"httpCode": 404, "message": "No traces found"}}
    respx_mock.get(f"{URL}/{'9' * 32}").respond(404, json=missing)
    assert await source.trace("9" * 32) == []
    with pytest.raises(ValueError, match="trace id"):
        await source.trace("../services")


async def test_jaeger_search_leaves_out_noise(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    reset = {"key": "db.statement", "value": {"stringValue": "SELECT pg_advisory_unlock_all();"}}
    noise = [
        otlp_span(span_id="1" * 16, name="GET /x http send"),
        otlp_span(span_id="2" * 16, attributes=[reset]),
    ]
    respx_mock.get(URL).respond(json=body(gateway=[*noise, otlp_span()]))
    assert [span.span_id for span in (await source.search(window, 10, TraceQuery())).items] == [ROOT]
    assert len((await source.spans("gateway", window, 10)).items) == 3


async def test_jaeger_malformed_attribute_is_an_error(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    broken = {"key": "n", "value": {"intValue": "many"}}
    respx_mock.get(URL).respond(json=body(gateway=[otlp_span(attributes=[broken])]))
    with pytest.raises(TelemetrySourceError, match="attribute"):
        await source.spans("gateway", window, 10)


async def test_jaeger_cut_search_is_truncated_even_if_only_noise_was_returned(
    source: JaegerSource, window: TimeWindow, respx_mock: respx.MockRouter
) -> None:
    noise = [otlp_span(f"{n:032x}", name="GET /x http send") for n in range(1, 4)]
    respx_mock.get(URL).respond(json=body(gateway=noise))
    assert await source.search(window, 2, TraceQuery()) == Fetched([], truncated=True)
