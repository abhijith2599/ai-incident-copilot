"""Application settings, loaded once from the environment and `.env`.

This is the only module that reads configuration. Everything else calls `get_settings()`.
"""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Self

from pydantic import PostgresDsn, RedisDsn, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

OFFLINE_MODE_ERROR = "{mode} mode cannot call live LLMs; set ALLOW_LIVE_LLM=false"


class RunMode(StrEnum):
    """How the copilot gets its data and model answers."""

    LIVE = "live"
    SNAPSHOT = "snapshot"
    REPLAY = "replay"
    DEMO = "demo"


OFFLINE_MODES = frozenset({RunMode.REPLAY, RunMode.DEMO})


class Settings(BaseSettings):
    """Typed configuration. API keys are `SecretStr`, so they never show up in logs or reprs."""

    # The backend runs from backend/, while .env lives at the repo root; a backend/.env wins if both exist.
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    mode: RunMode = RunMode.SNAPSHOT
    allow_live_llm: bool = True
    database_url: PostgresDsn
    redis_url: RedisDsn
    models_file: Path = Path("config/models.yaml")

    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    nvidia_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None

    @model_validator(mode="after")
    def _offline_modes_stay_offline(self) -> Self:
        if self.mode in OFFLINE_MODES and self.allow_live_llm:
            raise ValueError(OFFLINE_MODE_ERROR.format(mode=self.mode.value))
        return self


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings, read from the environment on first use."""
    return Settings()
