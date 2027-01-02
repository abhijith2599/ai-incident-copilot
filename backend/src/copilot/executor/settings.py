"""The settings of the executor, from the environment only.

They are not `core.config.Settings`: that one reads `.env`, which holds the keys of the model providers.
"""

from collections.abc import Mapping
from pathlib import Path

from pydantic import Field, HttpUrl, PositiveInt, PostgresDsn
from pydantic_settings import BaseSettings, SettingsConfigDict

from copilot.core.config import BACKEND_ROOT, LOCAL_DATABASE, LogLevel
from copilot.core.constants import DEFAULT_LOG_RETENTION_DAYS, DEFAULT_NOISY_LOGGERS
from copilot.core.database_logins import DatabaseLogin, database_url, read_password
from copilot.core.paths import DATABASE_LOGIN_DIR, main_checkout
from copilot.executor.errors import LoginMissingError


class ExecutorSettings(BaseSettings):
    """Where the executor finds what it needs. The token of the connection control is the shop's own."""

    model_config = SettingsConfigDict(
        env_file=None, env_ignore_empty=True, extra="ignore", hide_input_in_errors=True
    )

    database_login_dir: Path = Field(
        default_factory=lambda: main_checkout(BACKEND_ROOT.parent) / DATABASE_LOGIN_DIR
    )
    prometheus_url: HttpUrl = HttpUrl("http://127.0.0.1:9090")
    log_level: LogLevel = "INFO"
    log_json: bool = False
    log_dir: Path | None = None
    log_retention_days: PositiveInt = DEFAULT_LOG_RETENTION_DAYS

    @property
    def database_url(self) -> PostgresDsn:
        """The local database with the login of the executor. No setting can choose another login.

        Raises:
            LoginMissingError: The login has no password yet.
        """
        password = read_password(self.database_login_dir, DatabaseLogin.EXECUTOR)
        if not password:
            raise LoginMissingError
        return PostgresDsn(database_url(DatabaseLogin.EXECUTOR, password, LOCAL_DATABASE))

    @property
    def noisy_loggers(self) -> Mapping[str, str]:
        """Not a setting: below WARNING, httpx writes every address it calls, and some name a proxy."""
        return DEFAULT_NOISY_LOGGERS
