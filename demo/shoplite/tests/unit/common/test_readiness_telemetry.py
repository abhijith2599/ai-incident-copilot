"""Readiness probes must leave no spans and no log lines, whatever they find."""

from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from redis.asyncio import Redis
from redis.exceptions import RedisError

from shoplite.common.app import ReadyCheck, create_service_app
from shoplite.common.cache import RedisCache
from shoplite.common.constants import ServiceName
from shoplite.common.logging import configure_logging
from shoplite.common.settings import ShopLiteSettings


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = RedisInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    yield exporter
    instrumentor.uninstrument()


async def test_failing_probe_leaves_no_trace(
    spans: InMemorySpanExporter, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("inventory")
    cache = RedisCache(Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2))

    @asynccontextmanager
    async def deps(_app: FastAPI, _settings: ShopLiteSettings) -> AsyncIterator[Mapping[str, ReadyCheck]]:
        yield {"redis": cache.ping}

    app = create_service_app(ShopLiteSettings(service=ServiceName.INVENTORY), APIRouter(), deps)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport) as client:
        response = await client.get("http://test/readyz")
    assert response.json()["failing"] == ["redis"]
    assert spans.get_finished_spans() == ()
    assert "readiness" not in capsys.readouterr().out

    # The same call outside a probe is recorded, so the exporter above really was listening.
    with pytest.raises(RedisError):
        await cache.ping()
    assert len(spans.get_finished_spans()) == 1
