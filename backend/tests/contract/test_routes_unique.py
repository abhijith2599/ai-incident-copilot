"""No two operations may share a method and path (one endpoint per operation)."""

from copilot.core.config import Settings
from copilot.main import create_app


def test_every_method_and_path_is_unique() -> None:
    app = create_app(Settings())
    # OpenAPI warns on duplicate operation ids, so a repeated method and path surfaces as a repeated pair.
    declared = [
        (method, path) for path, operations in app.openapi()["paths"].items() for method in operations
    ]
    assert len(declared) == len(set(declared))
    assert declared  # the app exposes at least the health routes


def test_every_operation_id_is_unique() -> None:
    paths = create_app(Settings()).openapi()["paths"]
    ids = [operation["operationId"] for operations in paths.values() for operation in operations.values()]
    assert len(ids) == len(set(ids))
