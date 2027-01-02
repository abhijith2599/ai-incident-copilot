"""A body is cut off at the limit, whatever the caller says about its length."""

from collections.abc import Iterator
from http import HTTPStatus

import pytest
from fastapi import Body, FastAPI
from fastapi.testclient import TestClient

from copilot.common.body_limit import MAX_BODY_BYTES, BodyLimit
from copilot.common.http import register_http_layer
from copilot.core.constants import PROBLEM_JSON_MEDIA_TYPE


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = FastAPI()
    app.add_middleware(BodyLimit)
    register_http_layer(app)

    @app.post("/length")
    async def length(text: str = Body()) -> int:
        return len(text)

    with TestClient(app) as test_client:
        yield test_client


def parts(size: int) -> Iterator[bytes]:
    """JSON text of `size` bytes, sent without a length."""
    yield b'"'
    left = size - 2
    while left:
        part = min(left, 1000)
        yield b"x" * part
        left -= part
    yield b'"'


def test_a_body_at_the_limit_is_read(client: TestClient) -> None:
    response = client.post(
        "/length", content=parts(MAX_BODY_BYTES), headers={"Content-Type": "application/json"}
    )

    assert (response.status_code, response.json()) == (HTTPStatus.OK, MAX_BODY_BYTES - 2)


def test_one_byte_more_is_refused(client: TestClient) -> None:
    response = client.post(
        "/length", content=parts(MAX_BODY_BYTES + 1), headers={"Content-Type": "application/json"}
    )

    assert response.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert response.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
