import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from pydantic import SecretStr

from shoplite.common.app import ReadyCheck, create_service_app
from shoplite.common.constants import PROBLEM_JSON, ServiceName
from shoplite.common.errors import NotFoundError
from shoplite.common.logging import configure_logging
from shoplite.common.settings import ShopLiteSettings


async def _down() -> bool:
    return False


@asynccontextmanager
async def _deps_down(_app: FastAPI, _settings: ShopLiteSettings) -> AsyncIterator[Mapping[str, ReadyCheck]]:
    yield {"postgres": _down}


router = APIRouter()


@router.get("/missing")
async def missing() -> None:
    raise NotFoundError("no such thing")


@router.get("/boom")
async def boom() -> None:
    raise RuntimeError("kaput")


async def _client() -> tuple[FastAPI, httpx.AsyncClient]:
    app = create_service_app(
        ShopLiteSettings(service=ServiceName.ORDERS, order_id_secret=SecretStr("x")), router, _deps_down
    )
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return app, httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_readyz_503_when_dependency_down() -> None:
    app, client = await _client()
    async with app.router.lifespan_context(app), client:
        response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "failing": ["postgres"]}


async def test_healthz_200_even_when_dependency_down() -> None:
    app, client = await _client()
    async with app.router.lifespan_context(app), client:
        response = await client.get("/healthz")
    assert response.status_code == 200


async def test_problem_error_renders_problem_json() -> None:
    app, client = await _client()
    async with app.router.lifespan_context(app), client:
        response = await client.get("/missing")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith(PROBLEM_JSON)
    assert response.json()["detail"] == "no such thing"


@pytest.mark.parametrize("path", ["/healthz", "/readyz"])
async def test_health_probes_are_not_request_logged(path: str, capsys: pytest.CaptureFixture[str]) -> None:
    app, client = await _client()
    async with app.router.lifespan_context(app), client:
        await client.get(path)
    assert "request" not in capsys.readouterr().out


async def test_unhandled_error_is_request_logged_as_500(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("orders")
    app, client = await _client()
    async with app.router.lifespan_context(app), client:
        response = await client.get("/boom")
    assert response.status_code == 500
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    request_lines = [line for line in lines if line["message"] == "request"]
    assert [line["status"] for line in request_lines] == [500]
