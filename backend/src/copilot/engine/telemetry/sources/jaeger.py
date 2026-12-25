"""Jaeger trace search through the v3 query API."""

from http import HTTPStatus
from typing import Final

import httpx
from pydantic import BaseModel, ValidationError

from copilot.engine.telemetry.models import Span, TimeWindow
from copilot.engine.telemetry.service_names import require_service_name
from copilot.engine.telemetry.sources.http import HttpBackend, QueryParams
from copilot.engine.telemetry.sources.otlp import TracesData
from copilot.engine.telemetry.sources.result import Fetched
from copilot.engine.telemetry.sources.timestamps import to_rfc3339

TRACES_PATH: Final = "/api/v3/traces"
NO_TRACES_MESSAGE: Final = "No traces found"


class _Response(BaseModel):
    result: TracesData


class _ErrorDetails(BaseModel):
    message: str = ""


class _ErrorResponse(BaseModel):
    error: _ErrorDetails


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
        if limit < 1:
            raise ValueError("limit must be at least 1")
        params: QueryParams = {
            "query.service_name": require_service_name(service),
            "query.start_time_min": to_rfc3339(window.start),
            "query.start_time_max": to_rfc3339(window.end),
            "query.search_depth": limit + 1,
        }
        response = await self._backend.fetch(TRACES_PATH, params)
        if _is_empty_search(response):
            return Fetched([])
        spans = self._backend.parse(response, _Response).result.flatten()
        trace_ids = list(dict.fromkeys(span.trace_id for span in spans))
        kept = set(trace_ids[:limit])
        return Fetched([span for span in spans if span.trace_id in kept], truncated=len(trace_ids) > limit)


def _is_empty_search(response: httpx.Response) -> bool:
    """Jaeger answers 404 when nothing matched; any other 404 means the URL or the version is wrong."""
    if response.status_code != HTTPStatus.NOT_FOUND:
        return False
    try:
        return _ErrorResponse.model_validate_json(response.content).error.message == NO_TRACES_MESSAGE
    except ValidationError:
        return False
