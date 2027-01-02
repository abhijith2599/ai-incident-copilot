"""Health endpoints with the infrastructure checks overridden."""

from collections.abc import Callable, Iterator
from http import HTTPStatus

import pytest
from fastapi.testclient import TestClient

from copilot.core.config import Settings
from copilot.core.constants import API_PREFIX
from copilot.features.health.dependencies import get_db_check
from copilot.features.health.service import HealthCheck
from copilot.main import create_app

ClientFactory = Callable[[bool], TestClient]
# The api answers only to its own host names, not to the "testserver" of the test client.
BASE_URL = "http://127.0.0.1:8000"


def _fake(up: bool) -> Callable[[], HealthCheck]:
    async def check() -> bool:
        return up

    return lambda: check


@pytest.fixture
def make_client() -> Iterator[ClientFactory]:
    clients: list[TestClient] = []

    def build(db: bool) -> TestClient:
        app = create_app(Settings())
        app.dependency_overrides[get_db_check] = _fake(db)
        clients.append(TestClient(app, base_url=BASE_URL))
        return clients[-1]

    yield build
    for client in clients:
        client.close()


def test_healthz_is_always_ok(make_client: ClientFactory) -> None:
    response = make_client(False).get(f"{API_PREFIX}/healthz")
    assert response.status_code == HTTPStatus.OK
    assert response.json() == {"status": "ok"}


def test_readyz_ok_when_all_up(make_client: ClientFactory) -> None:
    response = make_client(True).get(f"{API_PREFIX}/readyz")
    assert response.status_code == HTTPStatus.OK
    assert response.json() == {"db": "ok"}


def test_readyz_503_names_the_failing_component(make_client: ClientFactory) -> None:
    response = make_client(False).get(f"{API_PREFIX}/readyz")
    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json() == {"db": "down"}


def test_routes_are_unprefixed_nowhere() -> None:
    paths = list(create_app(Settings()).openapi()["paths"])
    assert f"{API_PREFIX}/healthz" in paths
    assert "/healthz" not in paths
