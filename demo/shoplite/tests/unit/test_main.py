from typing import Any

import pytest
import uvicorn

from shoplite import __main__ as entrypoint
from shoplite.__main__ import app_path
from shoplite.common.settings import get_settings


@pytest.mark.parametrize("service", ["gateway", "orders", "payments", "inventory"])
def test_service_selected_from_env(service: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOPLITE_SERVICE", service)
    monkeypatch.setenv("SHOPLITE_ORDER_ID_SECRET", "test-secret")
    assert app_path(get_settings()) == f"shoplite.{service}.app:create_app"


def test_uvicorn_access_log_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app logs each request itself; uvicorn's log would repeat them and record every health probe."""
    options: dict[str, Any] = {}
    monkeypatch.setenv("SHOPLITE_SERVICE", "gateway")
    monkeypatch.setattr(entrypoint, "init_telemetry", lambda: None)
    monkeypatch.setattr(uvicorn, "run", lambda _app, **kwargs: options.update(kwargs))
    entrypoint.main()
    assert options["access_log"] is False
