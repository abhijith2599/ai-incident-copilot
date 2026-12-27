"""Jaeger trace search through the v3 query API."""

import asyncio
import re
from http import HTTPStatus
from typing import Final, NamedTuple

import httpx
from pydantic import BaseModel, ValidationError

from copilot.engine.telemetry.analysis.traces import is_noise_operation
from copilot.engine.telemetry.limits import TRACE_ID_PATTERN
from copilot.engine.telemetry.models import Span, TimeWindow, TraceQuery
from copilot.engine.telemetry.service_names import require_service_name
from copilot.engine.telemetry.sources.errors import source_error
from copilot.engine.telemetry.sources.http import HttpBackend, QueryParams
from copilot.engine.telemetry.sources.otlp import SpanTest, TracesData
from copilot.engine.telemetry.sources.result import Fetched
from copilot.engine.telemetry.sources.timestamps import to_rfc3339

TRACES_PATH: Final = "/api/v3/traces"
NO_TRACES_MESSAGE: Final = "No traces found"
_FAILED: Final = '{"error":"true"}'  # Jaeger's own attribute for spans with an error status
_TRACE_ID_RE = re.compile(TRACE_ID_PATTERN)


class _Response(BaseModel):
    result: TracesData


class _ErrorDetails(BaseModel):
    message: str = ""


class _ErrorResponse(BaseModel):
    error: _ErrorDetails


class _Traces(NamedTuple):
    """What a search returned; `trace_ids` also holds the traces whose spans were all dropped."""

    trace_ids: list[str]
    spans: list[Span]


class JaegerSource:
    """Client for the Jaeger v3 HTTP API."""

    def __init__(self, client: httpx.AsyncClient, base_url: str) -> None:
        """Use `client` for every request to `base_url`."""
        self._backend = HttpBackend("jaeger", client, base_url)

    async def spans(self, service: str, window: TimeWindow, limit: int) -> Fetched[Span]:
        """All spans of up to `limit` traces in which `service` has a span that started in `window`.

        Traces come back whole, so the result also holds other services' spans. One trace more than `limit` is
        requested to detect truncation; Jaeger rejects a search depth above its configured `max_traces`.
        """
        return await self._search(window, limit, {"query.serviceName": require_service_name(service)})

    async def search(self, window: TimeWindow, limit: int, query: TraceQuery) -> Fetched[Span]:
        """Like `spans` for every service, limited to traces that can match the filters of `query`.

        Framework noise is left out, and with it traces that hold nothing else.

        Jaeger compares the time and every filter with one and the same span. So the result can hold traces
        that do not match as a whole, and it misses a trace whose slow or failing span starts outside
        `window`: `live.scan` searches past the end for those. The limit of `query` itself is not used.
        """
        filters: dict[str, str | int] = {}
        if query.min_duration_ms is not None:
            filters["query.durationMin"] = f"{query.min_duration_ms}ms"
        if query.errors_only:
            filters["query.attributes"] = _FAILED
        return await self._search(window, limit, filters, is_noise_operation)

    async def trace(self, trace_id: str) -> list[Span]:
        """Every span of one trace; empty when Jaeger does not hold it."""
        if not _TRACE_ID_RE.fullmatch(trace_id):
            raise ValueError("invalid trace id")
        return (await self._read(await self._backend.fetch(f"{TRACES_PATH}/{trace_id}", {}))).spans

    async def _search(
        self, window: TimeWindow, limit: int, filters: QueryParams, is_dropped: SpanTest | None = None
    ) -> Fetched[Span]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        params: QueryParams = {
            **filters,
            "query.startTimeMin": to_rfc3339(window.start),
            "query.startTimeMax": to_rfc3339(window.end),
            "query.searchDepth": limit + 1,
        }
        found = await self._read(await self._backend.fetch(TRACES_PATH, params), is_dropped)
        kept = set(found.trace_ids[:limit])
        spans = [span for span in found.spans if span.trace_id in kept]
        return Fetched(spans, truncated=len(found.trace_ids) > limit)

    async def _read(self, response: httpx.Response, is_dropped: SpanTest | None = None) -> _Traces:
        if _is_empty_search(response):
            return _Traces([], [])

        def parse() -> _Traces:
            traces = self._backend.parse(response, _Response).result
            try:
                return _Traces(traces.trace_ids(), traces.flatten(is_dropped=is_dropped))
            except (TypeError, ValueError, AttributeError) as exc:
                raise source_error("jaeger", "unexpected attribute value") from exc

        # Minutes of traffic are megabytes of JSON; parsing them must not stall other requests.
        return await asyncio.to_thread(parse)


def _is_empty_search(response: httpx.Response) -> bool:
    """Jaeger answers 404 when nothing matched; any other 404 means the URL or the version is wrong."""
    if response.status_code != HTTPStatus.NOT_FOUND:
        return False
    try:
        return _ErrorResponse.model_validate_json(response.content).error.message == NO_TRACES_MESSAGE
    except ValidationError:
        return False
