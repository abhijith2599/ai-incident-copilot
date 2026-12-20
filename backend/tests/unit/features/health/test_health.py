"""Health endpoints with the infrastructure checks overridden."""

from collections.abc import Callable, Iterator
from http import HTTPStatus

import pytest
from fastapi.testclient import TestClient

from copilot.core.config import Settings
from copilot.core.constants import API_PREFIX
from copilot.features.health.dependencies import get_db_check, get_redis_check
from copilot.features.health.service import HealthCheck
from copilot.main import create_app

ClientFactory = Callable[[bool, bool], TestClient]


def _fake(up: bool) -> Callable[[], HealthCheck]:
    async def check() -> bool:
        return up

    return lambda: check


@pytest.fixture
def make_client() -> Iterator[ClientFactory]:
    clients: list[TestClient] = []

    def build(db: bool, redis: bool) -> TestClient:
        app = create_app(Settings())
        app.dependency_overrides[get_db_check] = _fake(db)
        app.dependency_overrides[get_redis_check] = _fake(redis)
        clients.append(TestClient(app))
        return clients[-1]

    yield build
    for client in clients:
        client.close()


def test_healthz_is_always_ok(make_client: ClientFactory) -> None:
    response = make_client(False, False).get(f"{API_PREFIX}/healthz")
    assert response.status_code == HTTPStatus.OK
    assert response.json() == {"status": "ok"}


def test_readyz_ok_when_all_up(make_client: ClientFactory) -> None:
    response = make_client(True, True).get(f"{API_PREFIX}/readyz")
    assert response.status_code == HTTPStatus.OK
    assert response.json() == {"db": "ok", "redis": "ok"}


@pytest.mark.parametrize(
    ("db", "redis", "expected"),
    [
        (False, True, {"db": "down", "redis": "ok"}),
        (True, False, {"db": "ok", "redis": "down"}),
        (False, False, {"db": "down", "redis": "down"}),
    ],
)
def test_readyz_503_names_failing_component(
    make_client: ClientFactory, db: bool, redis: bool, expected: dict[str, str]
) -> None:
    response = make_client(db, redis).get(f"{API_PREFIX}/readyz")
    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json() == expected


def test_routes_are_unprefixed_nowhere() -> None:
    paths = list(create_app(Settings()).openapi()["paths"])
    assert f"{API_PREFIX}/healthz" in paths
    assert "/healthz" not in paths
