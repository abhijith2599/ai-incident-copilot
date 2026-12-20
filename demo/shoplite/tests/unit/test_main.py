import pytest

from shoplite.__main__ import app_path
from shoplite.common.settings import get_settings


@pytest.mark.parametrize("service", ["gateway", "orders", "payments", "inventory"])
def test_service_selected_from_env(service: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOPLITE_SERVICE", service)
    monkeypatch.setenv("SHOPLITE_ORDER_ID_SECRET", "test-secret")
    assert app_path(get_settings()) == f"shoplite.{service}.app:create_app"
