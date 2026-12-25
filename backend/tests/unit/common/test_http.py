"""Request-id middleware and problem+json handlers."""

from collections.abc import Iterator
from http import HTTPStatus

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from copilot.common.http import register_http_layer, resolve_request_id
from copilot.core.constants import MAX_REQUEST_ID_LENGTH, PROBLEM_JSON_MEDIA_TYPE, REQUEST_ID_HEADER
from copilot.core.errors import NotFoundError


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = FastAPI()
    register_http_layer(app)

    @app.get("/ok")
    async def ok() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/missing")
    async def missing() -> None:
        raise NotFoundError("incident 7 does not exist")

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret detail postgresql://user:pw@db/x")

    @app.get("/items/{item_id}")
    async def item(item_id: int) -> dict[str, int]:
        return {"id": item_id}

    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def test_generates_request_id_when_absent(client: TestClient) -> None:
    assert len(client.get("/ok").headers[REQUEST_ID_HEADER]) == 32


def test_honours_incoming_request_id(client: TestClient) -> None:
    response = client.get("/ok", headers={REQUEST_ID_HEADER: "abc-123"})
    assert response.headers[REQUEST_ID_HEADER] == "abc-123"


@pytest.mark.parametrize("bad", ["has space", "x" * (MAX_REQUEST_ID_LENGTH + 1), "line\nbreak", "<script>"])
def test_replaces_malformed_request_id(bad: str) -> None:
    assert resolve_request_id(bad) != bad


def test_app_error_is_problem_json(client: TestClient) -> None:
    response = client.get("/missing")
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    body = response.json()
    assert body["code"] == "not_found"
    assert body["detail"] == "incident 7 does not exist"
    assert body["instance"] == "/missing"
    assert REQUEST_ID_HEADER in response.headers


def test_unexpected_error_is_generic_problem_json(client: TestClient) -> None:
    response = client.get("/boom")
    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert response.json()["code"] == "internal_error"
    assert "secret" not in response.text
    assert REQUEST_ID_HEADER in response.headers


def test_unknown_route_is_problem_json(client: TestClient) -> None:
    response = client.get("/nope")
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert response.json()["code"] == "not_found"


def test_wrong_method_is_problem_json_and_keeps_allow_header(client: TestClient) -> None:
    response = client.post("/ok")
    assert response.status_code == HTTPStatus.METHOD_NOT_ALLOWED
    assert response.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert response.json()["code"] == "request_rejected"
    assert response.headers["allow"] == "GET"


def test_validation_error_names_the_field_without_echoing_its_value(client: TestClient) -> None:
    response = client.get("/items/hunter2")
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert response.json()["code"] == "validation_error"
    assert "item_id" in response.json()["detail"]
    assert "hunter2" not in response.json()["detail"]
