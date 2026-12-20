"""Settings for every ShopLite service, read once from the environment."""

from functools import lru_cache

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from shoplite.common.constants import DEFAULT_DB_POOL_MAX, DEFAULT_HTTP_TIMEOUT_S, ServiceName

ORDER_ID_SECRET_MISSING = "SHOPLITE_ORDER_ID_SECRET must be set for the orders service"  # noqa: S105


class ShopLiteSettings(BaseSettings):
    """Environment-driven configuration; a service only sets the URLs it uses."""

    model_config = SettingsConfigDict(populate_by_name=True, extra="ignore")

    service: ServiceName = Field(validation_alias="SHOPLITE_SERVICE")
    release_sha: str = Field(default="unknown", validation_alias="SHOPLITE_RELEASE_SHA")
    database_url: str | None = None
    redis_url: str | None = None
    orders_url: str | None = None
    payments_url: str | None = None
    inventory_url: str | None = None
    http_timeout_s: float = DEFAULT_HTTP_TIMEOUT_S
    db_pool_max: int = DEFAULT_DB_POOL_MAX
    order_id_secret: SecretStr | None = Field(default=None, validation_alias="SHOPLITE_ORDER_ID_SECRET")

    @model_validator(mode="after")
    def _orders_needs_secret(self) -> "ShopLiteSettings":
        if self.service is ServiceName.ORDERS and (
            self.order_id_secret is None or not self.order_id_secret.get_secret_value()
        ):
            raise ValueError(ORDER_ID_SECRET_MISSING)
        return self


def require(value: str | None, env_name: str) -> str:
    """Return a mandatory setting or fail at startup with the variable that is missing."""
    if not value:
        msg = f"{env_name} must be set for this service"
        raise RuntimeError(msg)
    return value


@lru_cache
def get_settings() -> ShopLiteSettings:
    """Return the process-wide settings."""
    return ShopLiteSettings()
