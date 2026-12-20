"""Model registry: which free-tier models the gateway may call, and each one's limits and call budget.

Loaded from `config/models.yaml`. Limits stay null until measured; every measured limit records when it was
checked and where the number came from.
"""

from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Literal, NamedTuple, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, PositiveInt, field_validator, model_validator

GOOGLE_RESET_TZ = "America/Los_Angeles"
Tier = Literal["fast", "strong", "classifier"]
LimitSource = Literal["console", "headers", "docs", "third-party"]


class _Endpoint(NamedTuple):
    base_url: str
    key_env: str


class Provider(StrEnum):
    """Free-tier LLM providers, each reached through its OpenAI-compatible endpoint."""

    GEMINI = "gemini"
    GROQ = "groq"
    NIM = "nim"
    OPENROUTER = "openrouter"

    @property
    def base_url(self) -> str:
        """OpenAI-compatible base URL."""
        return _ENDPOINTS[self].base_url

    @property
    def chat_completions_url(self) -> str:
        """Full URL of the chat completions endpoint."""
        return f"{self.base_url}/chat/completions"

    @property
    def key_env(self) -> str:
        """Name of the environment variable that holds this provider's API key."""
        return _ENDPOINTS[self].key_env


_ENDPOINTS = {
    Provider.GEMINI: _Endpoint("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    Provider.GROQ: _Endpoint("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    Provider.NIM: _Endpoint("https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY"),
    Provider.OPENROUTER: _Endpoint("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
}


class Limits(BaseModel):
    """Free-tier limits for one model. `None` means not measured yet, never zero."""

    # A typo such as "tmp" for "tpm" must fail loudly instead of silently disabling a check.
    model_config = ConfigDict(extra="forbid")

    rpm: PositiveInt | None = None
    rpd: PositiveInt | None = None
    tpm: PositiveInt | None = None
    tpd: PositiveInt | None = None
    reset_tz: str
    verified_on: date | None = None
    source: LimitSource | None = None

    @field_validator("reset_tz")
    @classmethod
    def _known_time_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError(f"unknown time zone {value!r}; use an IANA name") from error
        return value

    @model_validator(mode="after")
    def _measured_limits_are_dated(self) -> Self:
        has_values = any(v is not None for v in (self.rpm, self.rpd, self.tpm, self.tpd))
        if has_values and (self.verified_on is None or self.source is None):
            raise ValueError("limits with values need verified_on and source")
        return self


class ModelSpec(BaseModel):
    """One callable model under our own alias."""

    # A typo such as "tmp" for "tpm" must fail loudly instead of silently disabling a check.
    model_config = ConfigDict(extra="forbid")

    name: str
    provider: Provider
    model_id: str
    tier: Tier
    limits: Limits
    max_input_tokens_per_call: PositiveInt
    max_output_tokens: PositiveInt
    json_schema: bool
    tools: bool
    price_in_per_mtok: float | None = None
    price_out_per_mtok: float | None = None
    price_dated: date | None = None
    entitled: bool | None = None

    @model_validator(mode="after")
    def _call_fits_token_budget(self) -> Self:
        whole_call = self.max_input_tokens_per_call + self.max_output_tokens
        if self.limits.tpm is not None and whole_call > self.limits.tpm:
            raise ValueError(f"{self.name}: one call ({whole_call} tokens) exceeds tpm ({self.limits.tpm})")
        return self

    @model_validator(mode="after")
    def _google_resets_at_pacific_midnight(self) -> Self:
        if self.provider is Provider.GEMINI and self.limits.reset_tz != GOOGLE_RESET_TZ:
            raise ValueError(f"{self.name}: Google free-tier quotas reset in {GOOGLE_RESET_TZ}")
        return self


class Registry(BaseModel):
    """All models, in preference order."""

    # A typo such as "tmp" for "tpm" must fail loudly instead of silently disabling a check.
    model_config = ConfigDict(extra="forbid")

    models: list[ModelSpec]

    @field_validator("models")
    @classmethod
    def _names_are_unique(cls, models: list[ModelSpec]) -> list[ModelSpec]:
        seen: set[str] = set()
        for spec in models:
            if spec.name in seen:
                raise ValueError(f"duplicate model name {spec.name!r}")
            seen.add(spec.name)
        return models

    def for_tier(self, tier: Tier) -> list[ModelSpec]:
        """Models of a tier that are not known to be unavailable, in file order."""
        return [m for m in self.models if m.tier == tier and m.entitled is not False]


def load_registry(path: Path) -> Registry:
    """Read and validate a models.yaml file."""
    return Registry.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
