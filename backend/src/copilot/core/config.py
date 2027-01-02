"""Application settings, loaded once from the environment and `.env`.

This is the only module that reads configuration. Everything else calls `get_settings()`.
"""

import tempfile
from datetime import timedelta
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import (
    BeforeValidator,
    Field,
    HttpUrl,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    PostgresDsn,
    RedisDsn,
    SecretStr,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from copilot.core.constants import DEFAULT_LOG_RETENTION_DAYS, DEFAULT_NOISY_LOGGERS, LogLevelName
from copilot.core.database_logins import INITIAL_OWNER_PASSWORD, OWNER, database_url, read_password
from copilot.core.durations import parse_retention
from copilot.core.paths import (
    ANSWER_DIRS,
    DATABASE_LOGIN_DIR,
    DEPLOY_REPO_DIR,
    FAULT_STATE_DIR,
    MCP_KEY_DIR,
    MCP_PUBLIC_KEY_DIR,
    SHOP_CONTROL_DIR,
    WEBHOOK_TOKEN_DIR,
    is_same_branch,
    main_checkout,
    protected_paths,
)

BACKEND_ROOT = Path(__file__).resolve().parents[3]
# 127.0.0.1, not localhost: Windows tries ::1 first, and Docker publishes on IPv4 only (5 s stall).
LOCAL_DATABASE = "127.0.0.1:5433"
LOCAL_DATABASE_URL = database_url(OWNER, INITIAL_OWNER_PASSWORD, LOCAL_DATABASE)
LOCAL_REDIS_URL = "redis://127.0.0.1:6379/0"
LogLevel = Annotated[
    LogLevelName,
    BeforeValidator(lambda value: value.upper() if isinstance(value, str) else value),
]
Retention = Annotated[timedelta, BeforeValidator(parse_retention)]
OFFLINE_MODE_ERROR = "{mode} mode cannot call live LLMs; set ALLOW_LIVE_LLM=false"
SNAPSHOT_DIR_ERROR = "SNAPSHOT_DIR must not be, contain or lie inside {protected}"


class RunMode(StrEnum):
    """How the copilot gets its data and model answers."""

    LIVE = "live"
    SNAPSHOT = "snapshot"
    REPLAY = "replay"
    DEMO = "demo"


def _split(value: object) -> object:
    return tuple(part.strip() for part in value.split(",")) if isinstance(value, str) else value


# In the environment a comma separated list.
CommaList = Annotated[tuple[str, ...], NoDecode, BeforeValidator(_split)]


def _local_hosts(data: dict[str, Any]) -> tuple[str, ...]:
    return tuple(f"{name}:{data['api_port']}" for name in ("127.0.0.1", "localhost"))


def _local_origins(data: dict[str, Any]) -> tuple[str, ...]:
    return tuple(f"http://{host}" for host in data["api_allowed_hosts"])


def _owner_url(data: dict[str, Any]) -> PostgresDsn:
    password = read_password(data["database_login_dir"], OWNER) or INITIAL_OWNER_PASSWORD
    return PostgresDsn(database_url(OWNER, password, LOCAL_DATABASE))


OFFLINE_MODES = frozenset({RunMode.REPLAY, RunMode.DEMO})


class Settings(BaseSettings):
    """Typed configuration. API keys are `SecretStr`, so they never show up in logs or reprs."""

    # Anchored to backend/, so the working directory doesn't matter; backend/.env wins over the root one.
    model_config = SettingsConfigDict(
        env_file=(BACKEND_ROOT.parent / ".env", BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,  # an error about the whole object would quote the API keys
    )

    mode: RunMode = RunMode.SNAPSHOT
    allow_live_llm: bool = True
    # Defaults match the local Docker services, so tools that need only API keys run on a fresh .env.
    # Made by scripts/setup_database_logins.py; in a linked worktree this is the main checkout's folder.
    database_login_dir: Path = Field(
        default_factory=lambda: main_checkout(BACKEND_ROOT.parent) / DATABASE_LOGIN_DIR
    )
    # The owner's. A process with a login of its own is given another URL.
    database_url: PostgresDsn = Field(default_factory=_owner_url)
    # Development only: lets api, worker and executor start as the owner, before the logins were set up.
    dev_allow_database_owner: bool = False
    redis_url: RedisDsn = RedisDsn(LOCAL_REDIS_URL)
    api_host: str = "127.0.0.1"
    api_port: PositiveInt = 8000
    # The exact `Host` and `Origin` headers that the api accepts; compose adds `api:8000`, which
    # Alertmanager calls.
    api_allowed_hosts: CommaList = Field(default_factory=_local_hosts)
    api_allowed_origins: CommaList = Field(default_factory=_local_origins)
    models_file: Path = BACKEND_ROOT / "config" / "models.yaml"
    snapshot_dir: Path = BACKEND_ROOT / "snapshots"
    rcaeval_cache_dir: Path = BACKEND_ROOT / "data" / "rcaeval"
    duckdb_memory_limit: str = "1GB"

    # The app runs natively against published ports; compose services override these with service names.
    # 127.0.0.1, not localhost: on Windows localhost tries ::1 first, which costs seconds per connection.
    prometheus_url: HttpUrl = HttpUrl("http://127.0.0.1:9090")
    loki_url: HttpUrl = HttpUrl("http://127.0.0.1:3100")
    jaeger_url: HttpUrl = HttpUrl("http://127.0.0.1:16686")
    alertmanager_url: HttpUrl = HttpUrl("http://127.0.0.1:9093")
    # How far back the stack remembers. The names and the notation (2h, 7d) are those of infra/compose.yaml.
    prom_retention: Retention = timedelta(hours=24)
    loki_retention: Retention = timedelta(hours=24)
    telemetry_timeout_s: PositiveFloat = 10.0
    metric_queries_file: Path = BACKEND_ROOT / "config" / "telemetry" / "metrics.yaml"
    # In a linked worktree this is the main checkout's copy, where the stack writes it.
    deploy_repo: Path = Field(default_factory=lambda: main_checkout(BACKEND_ROOT.parent) / DEPLOY_REPO_DIR)

    # Compose sets 0.0.0.0; the port is fixed, because the server accepts only the hosts it was built for.
    mcp_host: str = "127.0.0.1"
    mcp_policy_file: Path = BACKEND_ROOT / "config" / "mcp" / "policy.yaml"
    # The server reads the public key. The private one is read by whoever mints: `copilot run`, and
    # scripts/mint_token.py, which also creates the pair.
    mcp_public_key_file: Path = Field(
        default_factory=lambda: main_checkout(BACKEND_ROOT.parent) / MCP_PUBLIC_KEY_DIR / "public.pem"
    )
    mcp_private_key_file: Path = Field(
        default_factory=lambda: main_checkout(BACKEND_ROOT.parent) / MCP_KEY_DIR / "private.pem"
    )

    # Where the agent finds the tool server; the compose name of the host is `mcp`.
    mcp_url: HttpUrl = HttpUrl("http://127.0.0.1:8100/mcp")

    # False while incidents are recorded, or every fault would start the agent. Read by the api, which then
    # queues nothing, and by the worker, which then starts nothing.
    runs_enabled: bool = True
    # Alertmanager sends it. Made by scripts/create_webhook_token.py; without it the webhook refuses all.
    webhook_token_file: Path = Field(
        default_factory=lambda: main_checkout(BACKEND_ROOT.parent) / WEBHOOK_TOKEN_DIR / "token"
    )
    # Limits of the worker. The cooldown counts from the last run about an alert with the same name.
    run_cooldown_minutes: NonNegativeInt = 10
    max_runs_per_day: NonNegativeInt = 20  # in any 24 hours, requested ones included
    worker_alive_file: Path = Path(tempfile.gettempdir()) / "copilot-worker.alive"

    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    nvidia_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None

    # Traces of live runs go to Langfuse when both keys are there. Only the worker gets them.
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: HttpUrl = HttpUrl("https://cloud.langfuse.com")

    log_level: LogLevel = "INFO"
    log_json: bool = False
    log_dir: Path | None = None
    log_retention_days: PositiveInt = DEFAULT_LOG_RETENTION_DAYS
    noisy_loggers: dict[str, LogLevel] = Field(default_factory=lambda: dict(DEFAULT_NOISY_LOGGERS))

    @model_validator(mode="after")
    def _traces_are_sent_encrypted(self) -> Self:
        if self.langfuse_host.scheme != "https":
            raise ValueError("LANGFUSE_HOST must start with https://, because the key is sent to it")
        return self

    @model_validator(mode="after")
    def _offline_modes_stay_offline(self) -> Self:
        if self.mode in OFFLINE_MODES and self.allow_live_llm:
            raise ValueError(OFFLINE_MODE_ERROR.format(mode=self.mode.value))
        return self

    @model_validator(mode="after")
    def _snapshots_stay_clear_of_answers(self) -> Self:
        hidden = (*ANSWER_DIRS, FAULT_STATE_DIR, SHOP_CONTROL_DIR)
        for protected, path in protected_paths(BACKEND_ROOT.parent, *hidden):
            if is_same_branch(self.snapshot_dir.resolve(), path):
                raise ValueError(SNAPSHOT_DIR_ERROR.format(protected=protected))
        return self

    def api_key(self, env_name: str) -> SecretStr | None:
        """Return the API key stored under an environment variable name such as `GROQ_API_KEY`."""
        field = env_name.lower()
        if not field.endswith("_api_key") or field not in type(self).model_fields:
            raise KeyError(f"no API key setting named {env_name}")
        key: SecretStr | None = getattr(self, field)
        return key


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings, read from the environment on first use."""
    return Settings()


def offline_settings() -> Settings:
    """Settings of a replay: no `.env` and no password is read, and no provider key is taken over."""
    keys = [name for name in Settings.model_fields if name.endswith("_api_key")]
    offline: dict[str, Any] = {"mode": RunMode.REPLAY, "allow_live_llm": False, **dict.fromkeys(keys)}
    offline["database_url"] = LOCAL_DATABASE_URL  # a replay opens no database
    return Settings(_env_file=None, **offline)
