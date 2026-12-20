import pytest
from pydantic import ValidationError

from shoplite.common.constants import ServiceName
from shoplite.common.settings import ShopLiteSettings, get_settings, require


def test_unknown_service_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOPLITE_SERVICE", "billing")
    with pytest.raises(ValidationError):
        ShopLiteSettings()


def test_settings_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOPLITE_SERVICE", "payments")
    monkeypatch.setenv("INVENTORY_URL", "http://inventory-upstream:18204")
    monkeypatch.setenv("SHOPLITE_RELEASE_SHA", "abc123")
    settings = get_settings()
    assert settings.service is ServiceName.PAYMENTS
    assert settings.inventory_url == "http://inventory-upstream:18204"
    assert settings.release_sha == "abc123"
    assert settings.http_timeout_s == 2.0
    assert settings.db_pool_max == 5


def test_require_names_the_missing_variable() -> None:
    with pytest.raises(RuntimeError, match="ORDERS_URL"):
        require(None, "ORDERS_URL")


def test_orders_service_requires_the_order_id_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOPLITE_SERVICE", "orders")
    monkeypatch.delenv("SHOPLITE_ORDER_ID_SECRET", raising=False)
    with pytest.raises(ValidationError, match="SHOPLITE_ORDER_ID_SECRET"):
        ShopLiteSettings()
    monkeypatch.setenv("SHOPLITE_ORDER_ID_SECRET", "s3cret")
    settings = ShopLiteSettings()
    assert settings.order_id_secret is not None
    assert settings.order_id_secret.get_secret_value() == "s3cret"
    assert "s3cret" not in repr(settings)
