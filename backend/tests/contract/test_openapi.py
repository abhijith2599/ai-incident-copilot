"""The document from which the web app's types are generated."""

from typing import Any

from copilot.core.config import Settings
from copilot.main import create_app

HEALTH = {"/api/v1/healthz", "/api/v1/readyz"}
OPEN_ROUTES = HEALTH | {"/api/v1/alerts"}  # Alertmanager has a token of another kind, which no person gets


def document() -> dict[str, Any]:
    return create_app(Settings()).openapi()


def operations() -> dict[tuple[str, str], Any]:
    paths = document()["paths"]
    return {(method, path): item for path, found in paths.items() for method, item in found.items()}


def test_every_route_of_the_plan_is_there() -> None:
    expected = {
        ("get", "/api/v1/incidents"),
        ("get", "/api/v1/incidents/{incident_id}"),
        ("get", "/api/v1/incidents/{incident_id}/events"),
        ("post", "/api/v1/incidents/{incident_id}/runs"),
        ("post", "/api/v1/actions/{action_id}/decision"),
        ("post", "/api/v1/runs/{run_id}/cancel"),
        ("post", "/api/v1/jobs/{job_id}/cancel"),
    }
    assert expected <= set(operations())


def test_every_route_for_people_wants_a_bearer_token() -> None:
    for (_, path), operation in operations().items():
        assert operation.get("security", []) == ([] if path in OPEN_ROUTES else [{"HTTPBearer": []}])


def test_errors_are_problems() -> None:
    for (_, path), operation in operations().items():
        for status, response in operation["responses"].items():
            if int(status) >= 400 and path not in HEALTH:
                assert list(response["content"]) == ["application/problem+json"], (path, status)
                assert response["content"]["application/problem+json"]["schema"]["$ref"].endswith(
                    "/ProblemDetail"
                )


def test_the_stream_names_the_type_of_its_events() -> None:
    stream = operations()["get", "/api/v1/incidents/{incident_id}/events"]["responses"]["200"]
    assert stream["content"]["text/event-stream"]["schema"]["$ref"].endswith("/Event")
    schemas = document()["components"]["schemas"]
    assert {"Event", "RunEnded", "RecoveryChecked", "IncidentDetail", "WrittenByCode"} <= set(schemas)


def test_no_page_with_foreign_scripts_is_served() -> None:
    paths = {getattr(route, "path", None) for route in create_app(Settings()).routes}

    assert "/openapi.json" in paths
    assert not {"/docs", "/redoc"} & paths
