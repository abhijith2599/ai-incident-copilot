"""One way for a service to call another: timeouts and failures become typed errors."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx

from shoplite.common.errors import ProblemError, UpstreamError
from shoplite.common.settings import ShopLiteSettings

SERVER_ERROR_FLOOR = 500
CLIENT_ERROR_FLOOR = 400


@asynccontextmanager
async def upstream_client(settings: ShopLiteSettings) -> AsyncIterator[httpx.AsyncClient]:
    """Yield the shared HTTP client for calls to other ShopLite services."""
    async with httpx.AsyncClient(timeout=settings.http_timeout_s) as client:
        yield client


def _problem_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    return str(body.get("detail", body)) if isinstance(body, dict) else str(body)


async def call_upstream(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    json: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> Any:
    """Send one request and return its JSON body.

    Raises:
        UpstreamError: on a timeout, a connection error or any 5xx answer.
        ProblemError: with the upstream status, when it rejected the request (4xx).
    """
    try:
        response = await client.request(method, url, json=json, headers=headers)
    except httpx.HTTPError as exc:
        msg = f"{method} {url} failed: {type(exc).__name__}"
        raise UpstreamError(msg) from exc
    if response.status_code >= SERVER_ERROR_FLOOR:
        raise UpstreamError(f"{method} {url} returned {response.status_code}")
    if response.status_code >= CLIENT_ERROR_FLOOR:
        raise ProblemError(response.status_code, "Upstream rejected the request", _problem_detail(response))
    return response.json()
