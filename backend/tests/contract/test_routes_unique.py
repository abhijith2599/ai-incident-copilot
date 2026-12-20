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
